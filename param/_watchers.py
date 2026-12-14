"""Indexed storage for the watchers registered on Parameterized objects."""
from __future__ import annotations

import threading
import typing as t

from collections import deque, namedtuple
from functools import cached_property

from ._utils import _add_doc, iscoroutinefunction

if t.TYPE_CHECKING:
    from collections.abc import Iterable

    from .parameterized import Parameterized


Event = namedtuple("Event", "what name obj cls old new type")
_add_doc(Event,
    """
    Object representing an event that triggers a Watcher.

    `what`: What is being watched on the Parameter (either value or a slot name)

    `name`: Name of the Parameter that was set or triggered

    `obj`: Parameterized instance owning the watched Parameter, or None

    `cls`: Parameterized class owning the watched Parameter

    `old`: Previous value of the item being watched

    `new`: New value of the item being watched

    `type`: `triggered` if this event was triggered explicitly), `changed` if
    the item was set and watching for `onlychanged`, `set` if the item was set,
    or  None if type not yet known
    """)

_Watcher = namedtuple("_Watcher", "inst cls fn mode onlychanged parameter_names what queued precedence")

Event.__module__ = 'param.parameterized'
_Watcher.__module__ = 'param.parameterized'


class Watcher(_Watcher):
    """
    Object declaring a callback function to invoke when an Event is
    triggered on a watched item.

    `inst`: Parameterized instance owning the watched Parameter, or
    None

    `cls`: Parameterized class owning the watched Parameter

    `fn`: Callback function to invoke when triggered by a watched
    Parameter

    `mode`: 'args' for param.watch (call `fn` with PInfo object
    positional args), or 'kwargs' for param.watch_values (call `fn`
    with <param_name>:<new_value> keywords)

    `onlychanged`: If True, only trigger for actual changes, not
    setting to the current value

    `parameter_names`: List of Parameters to watch, by name

    `what`: What to watch on the Parameters (either 'value' or a slot
    name)

    `queued` : Immediately invoke callbacks triggered during processing
    of an Event (if False), or queue them up for processing
    later, after this event has been handled (if True)

    `precedence` : A numeric value which determines the precedence of
    the watcher.  Lower precedence values are executed
    with higher priority.

    Call `.remove()` on the returned `Watcher` to stop it from being
    triggered.
    """

    def __new__(cls_, *args, **kwargs):
        """Create a new instance of the class, setting a default precedence value.

        This method allows creating a `Watcher` instance without explicitly
        specifying a `precedence` value. If `precedence` is not provided, it
        defaults to `0`.

        Parameters
        ----------
        *args : Any
            Positional arguments to initialize the instance.
        **kwargs : Any
            Keyword arguments to initialize the instance.

        Returns
        -------
        An instance of the Watcher with the specified or default values.
        """
        values = dict(zip(cls_._fields, args))
        values.update(kwargs)
        if 'precedence' not in values:
            values['precedence'] = 0
        return super().__new__(cls_, **values)

    def __str__(self):
        cls = type(self)
        attrs = ', '.join([f'{f}={getattr(self, f)!r}' for f in cls._fields])
        return f"{cls.__name__}({attrs})"

    def remove(self) -> None:
        """
        Remove this watcher, stopping it from being triggered by
        subsequent events on the parameters it is watching.

        Examples
        --------
        >>> import param
        >>> class MyClass(param.Parameterized):
        ...     a = param.Number(default=1)
        ...
        ...     def callback(self, event):
        ...         print(f"Triggered by {event.name}")
        ...
        >>> instance = MyClass()
        >>> watcher = instance.param.watch(instance.callback, 'a')
        >>> watcher.remove()
        """
        (self.cls if self.inst is None else self.inst).param.unwatch(self)

    @cached_property
    def _is_coroutine(self) -> bool:
        return iscoroutinefunction(self.fn)


Watcher.__module__ = 'param.parameterized'


# Serialize Param's changes to watcher lists (registration, removal and the
# _WatcherList index). The lock is picked by the identity of the object
# owning the lists (an instance for its _WatcherStore and its own
# Parameters, a class for its Parameters), so threads working on unrelated
# objects rarely contend; a plain list a user put in place is guarded by the
# lock picked by its own identity, since several owners may share it. Every
# operation holds at most one of these locks at a time and never runs user
# code (callbacks, __eq__) while holding one, so they cannot deadlock each
# other. Reentrant because param.watchers exposes lists under the owner lock.
_LOCKS = tuple(threading.RLock() for _ in range(64))
_LOCK_MASK = len(_LOCKS) - 1


def _owner_lock(owner: object) -> threading.RLock:
    """Return the lock guarding the watcher lists owned by ``owner``."""
    # Objects are 16-byte aligned, so the low bits of id() carry nothing.
    return _LOCKS[(id(owner) >> 4) & _LOCK_MASK]


class _WatcherStore(dict):
    """
    The per-instance ``{parameter: {what: list}}`` watcher dict while only
    Param holds it. ``param.watchers`` swaps it for a plain dict on first
    access, which marks its lists as exposed (see :class:`_WatcherList`).
    It is changed only while holding the instance's :func:`_owner_lock`.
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
    a ``None`` tombstone instead of shifting the items after it. Dispatch
    skips tombstones in its own copy, and they are squeezed out in one pass
    once they outnumber the live watchers, or before the list is exposed or
    changed through list's methods, so removal is amortized O(1) in any
    order. Later occurrences of a duplicate wait in ``_more``, and appends
    through ``list.append`` are indexed lazily.

    A list handed out by ``param.watchers``, created in a dict the user
    supplied, or kept on a ``Parameter`` is ``_exposed``: code holding it
    may change it through list's own methods, which the index cannot see,
    so it never holds tombstones and is searched by scanning for identity.

    ``_lock`` is the :func:`_owner_lock` of the list's owner; Param changes
    the list only while holding it. Copies and pickles are plain lists,
    which Param upgrades again when it restores a Parameterized instance.
    """

    __slots__ = ('_slots', '_more', '_dead', '_len', '_exposed', '_lock')

    _slots: dict[int, int] | None
    _more: dict[int, deque[int]]
    _dead: int
    _len: int
    _exposed: bool
    _lock: threading.RLock

    # Below this length a scan is cheaper than keeping an index.
    _INDEX_MIN = 8

    def __init__(
        self,
        iterable: Iterable[Watcher] = (),
        exposed: bool = False,
        lock: threading.RLock | None = None,
    ):
        super().__init__(iterable)
        self._slots = None
        self._more = {}
        self._dead = 0
        self._len = 0
        self._exposed = exposed
        self._lock = _owner_lock(self) if lock is None else lock

    def __reduce_ex__(self, protocol):
        return (list, ([w for w in self if w is not None],))

    def _compact(self) -> None:
        """Squeeze out the tombstones. Call it holding ``_lock``."""
        if self._dead:
            list.__setitem__(self, slice(None), [w for w in self if w is not None])
            self._dead = 0
        self._slots = None

    def _expose(self) -> None:
        with self._lock:
            self._compact()
            self._exposed = True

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

    def _discard_all(self, watchers: list[Watcher]) -> bool:
        """
        Remove every one of ``watchers`` by identity in one pass if all of
        them are present, and return whether it did. Call it holding
        ``_lock`` on an exposed list, which has no index to remove from.
        """
        wanted: dict[int, int] = {}
        for w in watchers:
            wanted[id(w)] = wanted.get(id(w), 0) + 1
        found: dict[int, int] = {}
        for w in self:
            key = id(w)
            if key in wanted:
                found[key] = found.get(key, 0) + 1
        if any(found.get(key, 0) < count for key, count in wanted.items()):
            return False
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
        return True

    def insert(self, index, watcher):
        with self._lock:
            self._compact()
            super().insert(index, watcher)

    def remove(self, watcher):
        # Comparing with == runs user code, so do it outside the lock and
        # remove the match by identity, retrying if it went meanwhile.
        while True:
            with self._lock:
                self._compact()
                snapshot = list.copy(self)
            for w in snapshot:
                if w is watcher or w == watcher:
                    break
            else:
                raise ValueError('list.remove(x): x not in list')
            with self._lock:
                self._compact()
                for i, item in enumerate(self):
                    if item is w:
                        list.pop(self, i)
                        return

    def pop(self, index: t.SupportsIndex = -1):
        with self._lock:
            self._compact()
            return super().pop(index)

    def clear(self):
        with self._lock:
            super().clear()
            self._dead = 0
            self._slots = None

    def reverse(self):
        with self._lock:
            self._compact()
            super().reverse()

    def sort(self, *args, **kwargs):
        with self._lock:
            self._compact()
            super().sort(*args, **kwargs)

    def __setitem__(self, index, value):
        with self._lock:
            self._compact()
            super().__setitem__(index, value)

    def __delitem__(self, index):
        with self._lock:
            self._compact()
            super().__delitem__(index)

    def __imul__(self, n: t.SupportsIndex) -> _WatcherList:
        with self._lock:
            self._compact()
            return super().__imul__(n)


def _list_lock(watchers: list[Watcher]) -> threading.RLock:
    """
    Return the lock guarding ``watchers``: its own for a ``_WatcherList``,
    else the one picked by the list's identity (a list the user put in
    place, which several owners may share).
    """
    if type(watchers) is _WatcherList:
        return watchers._lock
    return _LOCKS[(id(watchers) >> 4) & _LOCK_MASK]


def _locate_watcher(watchers: list[Watcher], watcher: Watcher) -> int:
    """
    Position of the first occurrence of ``watcher`` itself, or -1. Call it
    holding the list's lock.
    """
    if type(watchers) is _WatcherList:
        return watchers._locate(watcher)
    for i, w in enumerate(watchers):
        if w is watcher:
            return i
    return -1


def _remove_watcher_at(watchers: list[Watcher], i: int, watcher: Watcher) -> None:
    """Remove ``watcher`` at ``i``. Call it holding the list's lock."""
    if type(watchers) is _WatcherList:
        watchers._remove_at(i, watcher)
    else:
        del watchers[i]


def _discard_watcher(watchers: list[Watcher], lock: threading.RLock, watcher: Watcher) -> None:
    """
    Remove ``watcher`` from ``watchers``: its first occurrence, or else the
    first watcher with the same fields (e.g. rebuilt by
    ``Parameterized.__setstate__``), with the owners compared by identity so
    an owner with a custom ``__eq__`` is never asked. Missing is a no-op.

    Call it holding no watcher lock: comparing fields runs user code, so it
    happens on a snapshot outside ``lock`` and the match is then removed by
    identity, retrying if another thread removed it meanwhile.
    """
    inst, cls, fields = watcher.inst, watcher.cls, watcher[2:]
    while True:
        with lock:
            i = _locate_watcher(watchers, watcher)
            if i >= 0:
                _remove_watcher_at(watchers, i, watcher)
                return
            candidates = [
                w for w in watchers
                if w is not None and w.inst is inst and w.cls is cls
            ]
        for match in candidates:
            if match[2:] == fields:
                break
        else:
            return
        with lock:
            i = _locate_watcher(watchers, match)
            if i >= 0:
                _remove_watcher_at(watchers, i, match)
                return


def _discard_watchers(watchers: list[Watcher], lock: threading.RLock, removed: list[Watcher]) -> None:
    """
    Remove each of ``removed`` from ``watchers`` like :func:`_discard_watcher`,
    in order. Call it holding no watcher lock.
    """
    with lock:
        if (
            len(removed) > 1 and type(watchers) is _WatcherList and watchers._exposed
            and watchers._discard_all(removed)
        ):
            return
        for n, watcher in enumerate(removed):
            i = _locate_watcher(watchers, watcher)
            if i < 0:
                break
            _remove_watcher_at(watchers, i, watcher)
        else:
            return
    # The rest may need matching by fields, which depends on what the
    # earlier removals left: continue in request order.
    for watcher in removed[n:]:
        _discard_watcher(watchers, lock, watcher)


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

    With ``create``, missing lists are created and the owner and every name
    are validated, as ``watch`` and ``unwatch`` do, so callers that resolve
    all their lists before changing any of them change nothing when a name
    is invalid. Without it, parameters without a list are left out. Call
    it holding ``_owner_lock(inst or cls)`` (by identity).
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
                        exposed=type(store) is not _WatcherStore,
                        lock=_owner_lock(inst),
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
                # A class Parameter can be reached from several owners at
                # once, each holding its own lock: create atomically.
                owner = pobj.owner
                pobj.watchers.setdefault(what, _WatcherList(
                    exposed=True, lock=_owner_lock(pobj if owner is None else owner)
                ))
            watchers = pobj.watchers.get(what)
        if watchers is not None:
            lists.append(watchers)
    return lists


def _change_watcher(
    inst: Parameterized | None,
    cls: type[Parameterized],
    watcher: Watcher,
    what: str,
    append: bool,
) -> None:
    """Register ``watcher`` on, or remove it from, each list it belongs in."""
    # _owner_lock inlined: this runs on every watch and unwatch.
    lock = _LOCKS[(id(cls if inst is None else inst) >> 4) & _LOCK_MASK]
    later = None
    with lock:
        for lst in _watcher_lists(inst, cls, watcher.parameter_names, what, True):
            lst_lock = _list_lock(lst)
            if lst_lock is lock:
                if append:
                    lst.append(watcher)
                    continue
                i = _locate_watcher(lst, watcher)
                if i >= 0:
                    _remove_watcher_at(lst, i, watcher)
                    continue
            if later is None:
                later = []
            later.append((lst, lst_lock))
    if later is None:
        return
    # Lists guarded by another lock (a class Parameter's, a plain list) are
    # changed after releasing the owner's lock, so no thread holds two locks
    # at once, and so is matching by fields, which runs user code.
    for lst, lst_lock in later:
        if append:
            with lst_lock:
                lst.append(watcher)
        else:
            _discard_watcher(lst, lst_lock, watcher)


def _remove_watchers(watchers: Iterable[Watcher]) -> None:
    """
    Unregister many watchers at once, equivalent to calling ``remove()`` on
    each in order but touching each affected list once. Every watcher is
    validated before any is removed, so an invalid one (an unknown name, a
    partially initialized owner) raises and removes nothing.
    """
    groups: dict[int, tuple[list[Watcher], list[Watcher]]] = {}
    for watcher in watchers:
        inst, cls = watcher.inst, watcher.cls
        with _owner_lock(cls if inst is None else inst):
            lists = _watcher_lists(inst, cls, watcher.parameter_names, watcher.what, True)
        for lst in lists:
            group = groups.get(id(lst))
            if group is None:
                groups[id(lst)] = (lst, [watcher])
            else:
                group[1].append(watcher)
    for lst, grouped in groups.values():
        _discard_watchers(lst, _list_lock(lst), grouped)


def _watcher_registered(watcher: Watcher) -> bool:
    """Whether ``watcher`` itself is registered for every parameter it watches."""
    inst, cls = watcher.inst, watcher.cls
    with _owner_lock(cls if inst is None else inst):
        lists = _watcher_lists(inst, cls, watcher.parameter_names, watcher.what, False)
    if len(lists) != len(watcher.parameter_names):
        return False
    for lst in lists:
        with _list_lock(lst):
            if _locate_watcher(lst, watcher) < 0:
                return False
    return True
