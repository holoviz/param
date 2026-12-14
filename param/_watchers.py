"""Indexed storage for the watchers registered on Parameterized objects."""
from __future__ import annotations

import threading
import typing as t

from collections import deque

if t.TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from .parameterized import Parameterized, Watcher


def _same_watcher(a: Watcher, b: Watcher) -> bool:
    """
    Whether ``a`` and ``b`` are the same registration: the same object, or
    equal fields with the owners compared by identity, so an owner with a
    custom ``__eq__`` is never asked.
    """
    return a is b or (a.inst is b.inst and a.cls is b.cls and a[2:] == b[2:])


def _find_watcher(watchers: Sequence[Watcher], watcher: Watcher) -> int:
    """
    Position of the first occurrence of ``watcher`` itself in ``watchers``,
    or else of the first watcher with the same fields (see
    :func:`_same_watcher`), or -1.
    """
    for i, w in enumerate(watchers):
        if w is watcher:
            return i
    for i, w in enumerate(watchers):
        if _same_watcher(w, watcher):
            return i
    return -1


# Serializes Param's changes to watcher lists (registration, removal and the
# _WatcherList index), never held while callbacks run. Reentrant because
# comparing watchers by their fields can run user code.
_watcher_lock = threading.RLock()


class _WatcherStore(dict):
    """
    The per-instance ``{parameter: {what: list}}`` watcher dict while only
    Param holds it. ``param.watchers`` swaps it for a plain dict on first
    access, which marks its lists as exposed (see :class:`_WatcherList`).
    """

    __slots__ = ()

    def __reduce_ex__(self, protocol):
        return (dict, (dict(self),))


class _WatcherList(list):
    """
    The list of watchers registered for one parameter and one ``what``.

    A plain ``list`` to everyone who can reach it. While only Param holds it
    (a list in the instance's ``_WatcherStore``), an identity index on the
    side maps ``id(watcher)`` to its position, so membership and removal are
    dict lookups that compare no watchers. Removing from the middle leaves
    a ``None`` tombstone instead of shifting the items after it, and the
    tombstones are squeezed out in one pass once they outnumber the live
    watchers or before anything else reads the list (dispatch, exposure,
    pickling), so removal is amortized O(1) in any order. Later occurrences
    of a duplicate wait in ``_more``, and appends through ``list.append``
    are indexed lazily.

    A list handed out by ``param.watchers``, created in a dict the user
    supplied, or kept on a ``Parameter`` is ``_exposed``: code holding it
    may change it through list's own methods, which the index cannot see,
    so it never holds tombstones and is searched by scanning for identity.

    Copies and pickles are plain lists, which Param upgrades again when it
    restores a Parameterized instance.
    """

    __slots__ = ('_slots', '_more', '_dead', '_len', '_exposed')

    _slots: dict[int, int] | None
    _more: dict[int, deque[int]]
    _dead: int
    _len: int
    _exposed: bool

    # Below this length a scan is cheaper than keeping an index.
    _INDEX_MIN = 8

    def __init__(self, iterable: Iterable[Watcher] = (), exposed: bool = False):
        super().__init__(iterable)
        self._slots = None
        self._more = {}
        self._dead = 0
        self._len = 0
        self._exposed = exposed

    def __reduce_ex__(self, protocol):
        return (list, ([w for w in self if w is not None],))

    def _compact(self) -> None:
        """Squeeze out the tombstones. Call it holding ``_watcher_lock``."""
        if self._dead:
            list.__setitem__(self, slice(None), [w for w in self if w is not None])
            self._dead = 0
        self._slots = None

    def _expose(self) -> None:
        with _watcher_lock:
            self._compact()
            self._exposed = True

    def _live(self) -> None:
        """Make the list readable as a plain list (no tombstones)."""
        if self._dead:
            with _watcher_lock:
                self._compact()

    def _index(self) -> dict[int, int]:
        slots = self._slots
        n = len(self)
        if slots is not None and n >= self._len:
            if n > self._len:
                more = self._more
                for i in range(self._len, n):
                    key = id(self[i])
                    if key in slots:
                        more.setdefault(key, deque()).append(i)
                    else:
                        slots[key] = i
                self._len = n
            return slots
        slots = {}
        more = {}
        dead = 0
        for i, w in enumerate(self):
            if w is None:
                dead += 1
                continue
            key = id(w)
            if key in slots:
                more.setdefault(key, deque()).append(i)
            else:
                slots[key] = i
        self._slots, self._more, self._dead = slots, more, dead
        self._len = n
        return slots

    def _locate(self, watcher: Watcher) -> int:
        """Position of the first occurrence of ``watcher`` itself, or -1."""
        if self._exposed or (self._slots is None and len(self) <= self._INDEX_MIN):
            for i, w in enumerate(self):
                if w is watcher:
                    return i
            return -1
        pos = self._index().get(id(watcher))
        if pos is None:
            return -1
        if self[pos] is watcher:
            return pos
        # Moved by a change the index did not see.
        self._slots = None
        pos = self._index().get(id(watcher))
        return -1 if pos is None else pos

    def _remove_at(self, i: int, watcher: Watcher) -> None:
        """Remove the item at ``i``, the first occurrence of ``watcher``."""
        slots = self._slots
        if slots is None:
            list.pop(self, i)
            return
        key = id(watcher)
        if slots.get(key) != i:
            self._slots = None
            list.pop(self, i)
            return
        more = self._more.get(key)
        if more:
            slots[key] = more.popleft()
            if not more:
                del self._more[key]
        else:
            del slots[key]
        if i == len(self) - 1:
            list.pop(self)
            while self and self[-1] is None:
                list.pop(self)
                self._dead -= 1
            self._len = len(self)
        else:
            list.__setitem__(self, i, None)
            self._dead += 1
            if self._dead > 32 and self._dead * 2 > len(self):
                self._compact()

    def _contains(self, watcher: Watcher) -> bool:
        """Whether ``watcher`` itself (not an equal watcher) is in the list."""
        with _watcher_lock:
            return self._locate(watcher) >= 0

    def _discard(self, watcher: Watcher) -> bool:
        """
        Remove the first occurrence of ``watcher`` itself, or else the first
        watcher with the same fields. Returns whether one was removed.
        Call it holding ``_watcher_lock``.
        """
        i = self._locate(watcher)
        if i < 0:
            for j, w in enumerate(self):
                if w is not None and _same_watcher(w, watcher):
                    watcher, i = w, j
                    break
            else:
                return False
        self._remove_at(i, watcher)
        return True

    def _discard_many(self, watchers: list[Watcher]) -> None:
        """Remove each of ``watchers`` like :meth:`_discard`, in order."""
        with _watcher_lock:
            n = len(watchers)
            if n < 2 or not self._exposed:
                for w in watchers:
                    self._discard(w)
                return
            wanted: dict[int, int] = {}
            for w in watchers:
                wanted[id(w)] = wanted.get(id(w), 0) + 1
            found: dict[int, int] = {}
            for w in self:
                key = id(w)
                if key in wanted:
                    found[key] = found.get(key, 0) + 1
            if any(found.get(key, 0) < count for key, count in wanted.items()):
                # Some must fall back to matching by fields, which depends on
                # what the earlier removals left: remove in request order.
                for w in watchers:
                    self._discard(w)
                return
            kept = []
            for w in self:
                key = id(w)
                count = wanted.get(key)
                if count:
                    wanted[key] = count - 1
                else:
                    kept.append(w)
            list.__setitem__(self, slice(None), kept)
            self._slots = None

    def insert(self, index, watcher):
        with _watcher_lock:
            self._compact()
            super().insert(index, watcher)

    def remove(self, watcher):
        with _watcher_lock:
            self._compact()
            super().remove(watcher)

    def pop(self, index: t.SupportsIndex = -1):
        with _watcher_lock:
            self._compact()
            return super().pop(index)

    def clear(self):
        with _watcher_lock:
            super().clear()
            self._dead = 0
            self._slots = None

    def reverse(self):
        with _watcher_lock:
            self._compact()
            super().reverse()

    def sort(self, *args, **kwargs):
        with _watcher_lock:
            self._compact()
            super().sort(*args, **kwargs)

    def __setitem__(self, index, value):
        with _watcher_lock:
            self._compact()
            super().__setitem__(index, value)

    def __delitem__(self, index):
        with _watcher_lock:
            self._compact()
            super().__delitem__(index)


def _discard_watcher(watchers: list[Watcher], watcher: Watcher) -> None:
    """
    Remove ``watcher`` from ``watchers``: its first occurrence, or else the
    first watcher rebuilt with the same fields (e.g. by
    ``Parameterized.__setstate__``). Missing is a no-op. Call it holding
    ``_watcher_lock``.
    """
    if type(watchers) is _WatcherList:
        watchers._discard(watcher)
    else:
        i = _find_watcher(watchers, watcher)
        if i >= 0:
            del watchers[i]


_EMPTY_DICT: dict = {}


def _watcher_lists(
    inst: Parameterized | None,
    cls: type[Parameterized],
    parameter_names: Iterable[str],
    what: str,
    create: bool,
) -> list[list[Watcher]]:
    """
    Return the list holding watchers on ``what`` for each of
    ``parameter_names`` of ``inst`` (or ``cls`` when ``inst`` is None).

    With ``create``, missing lists are created and the owner and names are
    validated, as ``watch`` and ``unwatch`` do; otherwise parameters
    without a list are left out. Call it holding ``_watcher_lock``.
    """
    private = None if inst is None else inst._param__private
    if create and private is not None and not private.initialized:
        raise RuntimeError(
            '(Un)registering a watcher on a partially initialized Parameterized instance '
            'is not allowed. Ensure you have called super().__init__(**) in the '
            'Parameterized instance constructor before trying to set up a watcher.',
        )
    cls_params = cls._param__private.params or cls.param._cls_parameters
    lists = []
    for name in parameter_names:
        if name not in cls_params:
            if not create:
                continue
            raise ValueError(f"{name} parameter was not found in list of "
                             f"parameters of class {cls.__name__}")
        if private is not None and what == 'value':
            store = private.watchers
            if create:
                by_what = store.get(name)
                if by_what is None:
                    by_what = store[name] = {}
                watchers = by_what.get(what)
                if watchers is None:
                    watchers = by_what[what] = _WatcherList(
                        exposed=type(store) is not _WatcherStore
                    )
            else:
                watchers = store.get(name, _EMPTY_DICT).get(what)
        else:
            if inst is None:
                pobj = cls_params[name]
            elif create:
                pobj = inst.param[name]
            else:
                pobj = inst._param__private.params.get(name) or cls_params[name]
            if create and what not in pobj.watchers:
                pobj.watchers[what] = _WatcherList(exposed=True)
            watchers = pobj.watchers.get(what)
        if watchers is not None:
            lists.append(watchers)
    return lists


def _remove_watchers(watchers: Iterable[Watcher]) -> None:
    """
    Unregister many watchers at once, equivalent to calling ``remove()`` on
    each in order but touching each affected list once.
    """
    with _watcher_lock:
        groups: dict[int, tuple[list[Watcher], list[Watcher]]] = {}
        for watcher in watchers:
            for lst in _watcher_lists(
                watcher.inst, watcher.cls, watcher.parameter_names, watcher.what, True
            ):
                group = groups.get(id(lst))
                if group is None:
                    groups[id(lst)] = (lst, [watcher])
                else:
                    group[1].append(watcher)
        for lst, grouped in groups.values():
            if type(lst) is _WatcherList:
                lst._discard_many(grouped)
            else:
                for w in grouped:
                    _discard_watcher(lst, w)


def _watcher_registered(watcher: Watcher) -> bool:
    """Whether ``watcher`` itself is registered for every parameter it watches."""
    with _watcher_lock:
        lists = _watcher_lists(
            watcher.inst, watcher.cls, watcher.parameter_names, watcher.what, False
        )
        if len(lists) != len(watcher.parameter_names):
            return False
        for lst in lists:
            if type(lst) is _WatcherList:
                if not lst._contains(watcher):
                    return False
            elif not any(w is watcher for w in lst):
                return False
        return True
