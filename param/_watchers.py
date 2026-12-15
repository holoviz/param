"""Indexed storage for the watchers registered on Parameterized objects."""
from __future__ import annotations

import operator
import threading
import typing as t

from collections import deque, namedtuple
from collections.abc import Mapping, MutableSequence
from contextlib import nullcontext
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


# Locks serialize Param's changes to watcher lists: each instance's
# registry (_WatcherStore and its _WatcherList) under the instance's
# _owner_lock, and the plain lists in Parameter.watchers, which code
# holding the Parameter can reach and which several owners may share,
# under _LOCK. They are held only for identity operations on them:
# creating, appending, locating by identity, tombstoning and copying.
# Anything that can run user code runs before or after it: resolving a
# per-instance Parameter (copying one fires its owner watchers), looking
# up an owner's _param__private or a Parameter's watchers (either may have
# a __getattribute__), __eq__, sort keys, __index__, iterators, and
# dropping the last reference to a watcher or store (finalizers); a _Slot
# holds what those lookups found. Work that compares watchers does it on a
# snapshot and retries if the list changed or was replaced meanwhile. Each
# attempt is its own call, so the references it holds are released after
# unlocking.
#
# So that dict lookups under the lock compare no user objects, registry
# keys are exact strs (see _key), and containers someone else may have put
# in Parameter.watchers are used under the lock only if they are exact
# dicts with exact str keys and exact lists. Anything else (a subclass with
# its own append, say) is used without the lock, as on a Param without one.
#
# No code holds two of these locks at once. Instance registries use a lock
# per owner (striped, so instances need no lock of their own) because
# threads watching and unwatching their own objects would otherwise all
# wait on one lock, which free-threaded builds show.
_LOCK = threading.RLock()
_LOCKS = tuple(threading.RLock() for _ in range(64))


def _owner_lock(owner: object) -> threading.RLock:
    """Return the lock guarding ``owner``'s watcher registry, chosen by identity."""
    return _LOCKS[(id(owner) >> 4) & 63]


def _registry_lock(inst: object, what: str) -> threading.RLock:
    """
    Return the lock for the lists :func:`_resolve_parameters` resolves for
    ``inst`` and ``what``: the instance's registry or ``Parameter.watchers``.
    """
    return _LOCK if inst is None or what != 'value' else _owner_lock(inst)

# Give up retrying a removal after this many attempts, each of which saw
# the list change while comparing (an __eq__ that changes it every time).
_MAX_ATTEMPTS = 100


def _key(name: t.Any) -> str:
    """
    ``name`` as an exact str, for use as a registry key: looking an exact
    str up in a dict of exact strs runs no ``__eq__`` or ``__hash__`` of a
    str subclass. Raises TypeError for anything else.
    """
    if type(name) is str:
        return name
    if isinstance(name, str):
        return str.__str__(name)
    raise TypeError(f'watcher keys must be strings, not {type(name).__name__}')


def _builtin(lst: t.Any) -> bool:
    """Whether Param may change ``lst`` holding a lock: it runs no user code."""
    return type(lst) is list or type(lst) is _WatcherList


def _plain_dict(d: t.Any) -> bool:
    """
    Whether ``d`` is a dict whose lookups by exact str run no user code.
    The keys are scanned on a copy taken in one step, since another thread
    may add one meanwhile and the caller may hold no lock.
    """
    return type(d) is dict and all(type(k) is str for k in list(d))


def _lock_for(lst: t.Any) -> t.ContextManager:
    if type(lst) is _WatcherList:
        return lst._lock
    return _LOCK if type(lst) is list else nullcontext()


def _same_items(lst: list, snapshot: list) -> bool:
    """
    Whether ``lst`` still holds exactly the items of ``snapshot`` (taken
    with :func:`_items`), compared by identity. Call it within
    ``_lock_for(lst)``.
    """
    items = _items(lst)
    return len(items) == len(snapshot) and all(a is b for a, b in zip(items, snapshot))


def _items(lst: list) -> list:
    """Return the watchers in ``lst``, without tombstones."""
    if type(lst) is _WatcherList:
        return [w for w in lst if w is not None]
    return list(lst)


class _WatcherStore(dict):
    """
    The per-instance ``{parameter: {what: _WatcherList}}`` watcher dict.
    Only Param holds it: ``param.watchers`` is a live view of it (see
    :class:`_WatchersView`) and its setter builds a new one. It is changed
    only while holding the instance's :func:`_owner_lock`.
    """

    __slots__ = ()

    def __reduce_ex__(self, protocol):
        return (dict, (dict(self),))


class _WatcherList(list):
    """
    The list of an instance's watchers registered for one parameter and one
    ``what``, held only by the instance's :class:`_WatcherStore`.

    An identity index on the side maps ``id(watcher)`` to its position, so
    membership and removal are dict lookups that compare no watchers.
    Removing from the middle leaves a ``None`` tombstone instead of shifting
    the items after it. Dispatch and ``param.watchers`` skip tombstones in
    their own copies, and they are squeezed out in one pass once they
    outnumber the live watchers, or before the list is changed through
    list's methods (which ``param.watchers`` forwards to), so removal is
    amortized O(1) in any order. Later occurrences of a duplicate wait in
    ``_more``, and appends are indexed lazily.

    Param changes the list only while holding ``_lock``, the
    :func:`_owner_lock` of the instance holding it. Copies and pickles
    are plain lists, which Param upgrades again when it restores a
    Parameterized instance.
    """

    __slots__ = ('_slots', '_more', '_dead', '_len', '_lock')

    _slots: dict[int, int] | None
    _more: dict[int, deque[int]]
    _dead: int
    _len: int
    _lock: threading.RLock

    # Below this length a scan is cheaper than keeping an index.
    _INDEX_MIN = 8

    def __init__(self, iterable: Iterable[Watcher] = (), *, owner: object = None):
        super().__init__(iterable)
        self._lock = _LOCK if owner is None else _owner_lock(owner)
        self._slots = None
        self._more = {}
        self._dead = 0
        self._len = 0

    def __reduce_ex__(self, protocol):
        return (list, ([w for w in self if w is not None],))

    def _compact(self) -> None:
        """Squeeze out the tombstones. Call it holding ``_lock``."""
        if self._dead:
            list.__setitem__(self, slice(None), [w for w in self if w is not None])
            self._dead = 0
        self._slots = None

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
        if self._slots is None and len(self) <= self._INDEX_MIN:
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
        """
        Remove the item at ``i``, the first occurrence of ``watcher``. The
        caller holds a reference to ``watcher``, so this drops no last one.
        """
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

    def insert(self, index, watcher):
        index = operator.index(index)
        with self._lock:
            self._compact()
            super().insert(index, watcher)

    def remove(self, watcher):
        for _ in range(_MAX_ATTEMPTS):
            if self._remove_equal(watcher):
                return
        raise RuntimeError('watchers changed during every attempt to remove one')

    def _remove_equal(self, watcher, slot: _Slot | None = None) -> bool:
        """
        One attempt at ``list.remove(watcher)``: compare on a snapshot
        outside the lock, then remove the match by identity, or report the
        miss, only if the list did not change meanwhile and, given the
        ``slot`` it came from, is still registered there. Returns False
        otherwise.
        """
        with self._lock:
            snapshot = _items(self)
        for match in snapshot:
            if match is watcher or match == watcher:
                break
        else:
            match = None
        with self._lock:
            if (slot is not None and not slot.holds(self)) or not _same_items(self, snapshot):
                return False
            if match is None:
                raise ValueError('list.remove(x): x not in list')
            self._remove_at(self._locate(match), match)
            return True

    def pop(self, index: t.SupportsIndex = -1):
        index = operator.index(index)
        with self._lock:
            self._compact()
            return super().pop(index)

    def clear(self):
        with self._lock:
            dropped = list.copy(self)
            super().clear()
            self._dead = 0
            self._slots = None
        del dropped

    def reverse(self):
        with self._lock:
            self._compact()
            super().reverse()

    def sort(self, *, key=None, reverse=False):
        # Keys and comparisons run user code: sort a copy outside the lock
        # and commit it only if the list did not change meanwhile.
        with self._lock:
            self._compact()
            snapshot = list.copy(self)
        ordered = sorted(snapshot, key=key, reverse=reverse)
        with self._lock:
            if len(self) != len(snapshot) or any(a is not b for a, b in zip(self, snapshot)):
                raise ValueError('list modified during sort')
            list.__setitem__(self, slice(None), ordered)
            self._slots = None

    def __setitem__(self, index, value):
        index = _plain_index(index)
        if isinstance(index, slice):
            items = list(value)
            with self._lock:
                self._compact()
                dropped = list.__getitem__(self, index)
                super().__setitem__(index, items)
        else:
            with self._lock:
                self._compact()
                dropped = list.__getitem__(self, index)
                super().__setitem__(index, value)
        del dropped

    def __delitem__(self, index):
        index = _plain_index(index)
        with self._lock:
            self._compact()
            dropped = list.__getitem__(self, index)
            super().__delitem__(index)
        del dropped

    def __imul__(self, n: t.SupportsIndex) -> _WatcherList:
        n = operator.index(n)
        with self._lock:
            self._compact()
            dropped = list.copy(self)
            super().__imul__(n)
        del dropped
        return self


def _plain_index(index: t.Any) -> int | slice:
    """``index`` with its ``__index__`` methods already called."""
    if isinstance(index, slice):
        return slice(*(
            None if v is None else operator.index(v)
            for v in (index.start, index.stop, index.step)
        ))
    return operator.index(index)


def _locate_watcher(watchers: list[Watcher], watcher: Watcher) -> int:
    """
    Position of the first occurrence of ``watcher`` itself, or -1. Call it
    within ``_lock_for(watchers)``.
    """
    if type(watchers) is _WatcherList:
        return watchers._locate(watcher)
    for i, w in enumerate(watchers):
        if w is watcher:
            return i
    return -1


def _remove_watcher_at(watchers: list[Watcher], i: int, watcher: Watcher) -> None:
    """
    Remove ``watcher`` at ``i``. Call it within ``_lock_for(watchers)``,
    holding a reference to ``watcher``.
    """
    if type(watchers) is _WatcherList:
        watchers._remove_at(i, watcher)
    else:
        del watchers[i]


class _Slot:
    """
    Where one list of watchers is registered, for one parameter ``name`` and
    one ``what``: the registry of the instance ``owner`` (whose private
    state is ``private``), or the ``watchers`` mapping of the Parameter
    ``pobj``. Build it holding no lock: looking up ``_param__private`` or
    ``Parameter.watchers`` may run user code, so the locked methods only
    read the ``private`` and ``by_what`` it holds.
    """

    __slots__ = ('name', 'what', 'owner', 'private', 'pobj', 'by_what', 'lock')

    by_what: t.Any

    def __init__(self, name: str, what: str, owner: t.Any = None, private: t.Any = None, pobj: t.Any = None):
        self.name = name
        self.what = what
        self.owner = owner
        self.private = private
        self.pobj = pobj
        self.by_what = None if pobj is None else pobj.watchers
        self.lock = _LOCK if private is None else _owner_lock(owner)

    @property
    def plain(self) -> bool:
        """Whether the container can be read holding the lock."""
        return self.private is not None or _plain_dict(self.by_what)

    def lookup(self) -> list[Watcher] | None:
        """Return the registered list, or None. Call it holding ``lock`` if ``plain``."""
        if self.private is not None:
            return self.private.watchers.get(self.name, _EMPTY_DICT).get(self.what)
        return self.by_what.get(self.what)

    def create(self) -> list[Watcher]:
        """:meth:`lookup`, creating the list if missing. Call it holding ``lock``, if ``plain``."""
        if self.private is not None:
            store = self.private.watchers
            by_what = store.get(self.name)
            if by_what is None:
                by_what = store[self.name] = {}
            watchers = by_what.get(self.what)
            if watchers is None:
                watchers = by_what[self.what] = _WatcherList(owner=self.owner)
            return watchers
        by_what = self.by_what
        if not self.plain:
            if self.what not in by_what:
                by_what.setdefault(self.what, [])
            return by_what.get(self.what)
        watchers = by_what.get(self.what)
        if watchers is None:
            watchers = by_what[self.what] = []
        return watchers

    def current(self) -> list[Watcher] | None:
        """Read the registered list again. Call it holding no lock."""
        if self.pobj is not None:
            self.by_what = self.pobj.watchers
        with self.lock:
            if self.plain:
                return self.lookup()
        return self.by_what.get(self.what)

    def holds(self, watchers: list[Watcher]) -> bool:
        """
        Whether ``watchers`` is still the registered list. Call it within
        ``_lock_for(watchers)``. A container that may run user code cannot
        be asked there, so it is trusted.
        """
        return not self.plain or self.lookup() is watchers


def _discard_watcher(slot: _Slot, watcher: Watcher) -> None:
    """
    Remove ``watcher`` from the list ``slot`` holds: its first occurrence,
    or else the first watcher with the same fields (e.g. rebuilt by
    ``Parameterized.__setstate__``), with the owners compared by identity so
    an owner with a custom ``__eq__`` is never asked. Missing is a no-op.
    Each attempt reads the registered list again, so a list replaced while
    comparing is not changed after it was dropped. Call it holding no lock.
    """
    inst, cls = watcher.inst, watcher.cls
    for _ in range(_MAX_ATTEMPTS):
        watchers = slot.current()
        if watchers is None or _discard_attempt(slot, watchers, watcher, inst, cls):
            return
    raise RuntimeError('watchers changed during every attempt to remove one')


def _owned_by(w: t.Any, inst: t.Any, cls: t.Any) -> bool:
    """Whether ``w`` is a Watcher of ``inst`` and ``cls``, running no user code."""
    return (
        issubclass(type(w), Watcher)
        and tuple.__getitem__(w, 0) is inst
        and tuple.__getitem__(w, 1) is cls
    )


def _discard_attempt(
    slot: _Slot, watchers: list[Watcher], watcher: Watcher, inst: t.Any, cls: t.Any,
) -> bool:
    """
    One attempt of :func:`_discard_watcher`. Comparing fields runs user
    code, so it happens on a snapshot outside the lock, and the match is
    then removed by identity, or the miss accepted, only if ``watchers`` is
    still registered and did not change meanwhile. Returns False otherwise.
    A list that is not a built-in one is used the same way, without a lock.
    """
    with _lock_for(watchers):
        if not slot.holds(watchers):
            return False
        i = _locate_watcher(watchers, watcher)
        if i >= 0:
            _remove_watcher_at(watchers, i, watcher)
            return True
        snapshot = _items(watchers)
    fields = watcher[2:]
    for match in snapshot:
        if _owned_by(match, inst, cls) and match[2:] == fields:
            break
    else:
        match = None
    with _lock_for(watchers):
        if not slot.holds(watchers) or not _same_items(watchers, snapshot):
            return False
        if match is not None:
            _remove_watcher_at(watchers, _locate_watcher(watchers, match), match)
        return True


def _discard_all(watchers: list[Watcher], removed: list[Watcher]) -> bool:
    """
    Remove every one of ``removed`` from the plain list ``watchers`` by
    identity in one pass if all of them are present, and return whether it
    did. Call it holding ``_LOCK``, for a plain list.
    """
    wanted: dict[int, int] = {}
    for w in removed:
        wanted[id(w)] = wanted.get(id(w), 0) + 1
    found: dict[int, int] = {}
    for w in watchers:
        key = id(w)
        if key in wanted:
            found[key] = found.get(key, 0) + 1
    if any(found.get(key, 0) < count for key, count in wanted.items()):
        return False
    kept = []
    for w in watchers:
        key = id(w)
        count = wanted.get(key)
        if count:
            wanted[key] = count - 1
        else:
            kept.append(w)
    watchers[:] = kept
    return True


def _discard_watchers(slot: _Slot, watchers: list[Watcher], removed: list[Watcher]) -> None:
    """
    Remove each of ``removed`` from ``watchers``, the built-in list ``slot``
    held, like :func:`_discard_watcher`, in order. Call it holding no lock.
    """
    n = 0
    with _lock_for(watchers):
        if slot.holds(watchers):
            if (
                len(removed) > 1 and type(watchers) is list
                and _discard_all(watchers, removed)
            ):
                return
            for watcher in removed:
                i = _locate_watcher(watchers, watcher)
                if i < 0:
                    break
                _remove_watcher_at(watchers, i, watcher)
                n += 1
            else:
                return
    # The rest may need matching by fields, which depends on what the
    # earlier removals left: continue in request order.
    for watcher in removed[n:]:
        _discard_watcher(slot, watcher)


_EMPTY_DICT: dict = {}


def _resolve_parameters(
    inst: Parameterized | None,
    cls: type[Parameterized],
    parameter_names: Iterable[str],
    what: str,
    create: bool,
) -> list[_Slot]:
    """
    Resolve where the watchers on ``what`` for each of ``parameter_names``
    of ``inst`` (or ``cls`` when ``inst`` is None) live: the instance's
    registry or the ``Parameter.watchers`` of that Parameter, as a
    :class:`_Slot` whose ``name`` is an exact str. Pass the result to
    :func:`_watcher_lists`.

    With ``create``, the owner and every name are validated, as ``watch``
    and ``unwatch`` do, and per-instance Parameters are created, so callers
    that resolve all their lists before changing any of them change nothing
    when a name is invalid. Without it, unknown names are left out. Call it
    holding no lock: creating a per-instance Parameter sets its owner, which
    runs the watchers on ``owner``, and the attribute lookups may run user
    code.
    """
    private = None if inst is None else inst._param__private
    if create and private is not None and not private.initialized:
        raise RuntimeError(
            '(Un)registering a watcher on a partially initialized Parameterized instance '
            'is not allowed. Ensure you have called super().__init__(**) in the '
            'Parameterized instance constructor before trying to set up a watcher.',
        )
    cls_params = cls._param__private.params or cls.param._cls_parameters
    resolved = []
    for name in parameter_names:
        if name not in cls_params:
            if not create:
                continue
            raise ValueError(f"{name} parameter was not found in list of "
                             f"parameters of class {cls.__name__}")
        if isinstance(name, str):
            name = _key(name)
        else:
            name = next(k for k in cls_params if k == name)
        if private is not None and what == 'value':
            resolved.append(_Slot(name, what, owner=inst, private=private))
            continue
        if inst is None or private is None:
            pobj = cls_params[name]
        elif create:
            pobj = inst.param[name]
        else:
            pobj = private.params.get(name) or cls_params[name]
        resolved.append(_Slot(name, what, pobj=pobj))
    return resolved


class _Lists(t.NamedTuple):
    """The lists :func:`_watcher_lists` found, split by how to change them."""

    locked: list[tuple[_Slot, list[Watcher]]]
    """Built-in lists, to change holding the registry lock, with their slots."""

    custom: list[_Slot]
    """Slots whose container or list is to be used without the lock."""


def _watcher_lists(slots: list[_Slot], create: bool) -> _Lists:
    """
    Return the list holding watchers in each of ``slots``, creating missing
    lists with ``create`` and leaving them out without it. Slots whose
    ``Parameter.watchers`` or list is not a built-in container are returned
    in ``custom``. Call it holding the lock of the slots (all the same, the
    ``_registry_lock`` of their owner and ``what``).
    """
    lists: list[tuple[_Slot, list[Watcher]]] = []
    custom: list[_Slot] = []
    for slot in slots:
        if not slot.plain:
            custom.append(slot)
            continue
        watchers = slot.create() if create else slot.lookup()
        if watchers is None:
            continue
        if not _builtin(watchers):
            custom.append(slot)
            continue
        lists.append((slot, watchers))
    return _Lists(lists, custom)


def _change_watcher(
    inst: Parameterized | None,
    cls: type[Parameterized],
    watcher: Watcher,
    what: str,
    append: bool,
) -> None:
    """Register ``watcher`` on, or remove it from, each list it belongs in."""
    what = _key(what)
    slots = _resolve_parameters(inst, cls, watcher.parameter_names, what, True)
    missed = None
    with _registry_lock(inst, what):
        lists = _watcher_lists(slots, True)
        for slot, lst in lists.locked:
            if append:
                lst.append(watcher)
                continue
            i = _locate_watcher(lst, watcher)
            if i >= 0:
                _remove_watcher_at(lst, i, watcher)
                continue
            if missed is None:
                missed = []
            missed.append(slot)
    for slot in lists.custom:
        if append:
            slot.create().append(watcher)
        else:
            _discard_watcher(slot, watcher)
    if missed is not None:
        # Matching by fields runs user code: outside the lock.
        for slot in missed:
            _discard_watcher(slot, watcher)


def _remove_watchers(watchers: Iterable[Watcher]) -> None:
    """
    Unregister many watchers at once, equivalent to calling ``remove()`` on
    each in order but touching each affected list once. Every watcher is
    validated before any is removed, so an invalid one (an unknown name, a
    partially initialized owner) raises and removes nothing.
    """
    watchers = list(watchers)
    insts = [w.inst for w in watchers]
    whats = [_key(w.what) for w in watchers]
    resolved = [
        _resolve_parameters(inst, w.cls, w.parameter_names, what, True)
        for w, inst, what in zip(watchers, insts, whats)
    ]
    groups: dict[int, tuple[_Slot, list[Watcher], list[Watcher]]] = {}
    custom: list[tuple[Watcher, _Slot]] = []
    for watcher, inst, what, slots in zip(watchers, insts, whats, resolved):
        with _registry_lock(inst, what):
            lists = _watcher_lists(slots, True)
        for slot, lst in lists.locked:
            group = groups.get(id(lst))
            if group is None:
                groups[id(lst)] = (slot, lst, [watcher])
            else:
                group[2].append(watcher)
        custom.extend((watcher, slot) for slot in lists.custom)
    for slot, lst, grouped in groups.values():
        _discard_watchers(slot, lst, grouped)
    for watcher, slot in custom:
        _discard_watcher(slot, watcher)


def _watcher_registered(watcher: Watcher) -> bool:
    """Whether ``watcher`` itself is registered for every parameter it watches."""
    inst, what = watcher.inst, _key(watcher.what)
    slots = _resolve_parameters(inst, watcher.cls, watcher.parameter_names, what, False)
    if len(slots) != len(watcher.parameter_names):
        return False
    with _registry_lock(inst, what):
        lists = _watcher_lists(slots, False)
        if not all(_locate_watcher(lst, watcher) >= 0 for _, lst in lists.locked):
            return False
    found = len(lists.locked)
    for slot in lists.custom:
        lst = slot.by_what.get(what)
        if lst is None or not any(w is watcher for w in lst):
            return False
        found += 1
    return found == len(slots)


def _build_store(owner: Parameterized, value: Mapping) -> _WatcherStore:
    """
    Build a fresh watcher store from the ``{parameter: {what: iterable of
    watchers}}`` mapping given to the ``param.watchers`` setter, copying
    every sequence into a new indexed list, with the keys as exact strs.
    Call it holding no lock: it iterates user objects.
    """
    store = _WatcherStore()
    for name, by_what in value.items():
        store[_key(name)] = {
            _key(what): _WatcherList([w for w in watchers if w is not None], owner=owner)
            for what, watchers in by_what.items()
        }
    return store


def _live(lst: list[Watcher] | None) -> list[Watcher]:
    """Return a copy of ``lst`` without tombstones (empty for None)."""
    if lst is None:
        return []
    items = lst[:]
    if type(lst) is _WatcherList and None in items:
        items = [w for w in items if w is not None]
    return items


class _WatcherSequence(MutableSequence):
    """
    Live view of the watchers an instance has registered for one parameter
    and one ``what``, as returned by ``obj.param.watchers[name][what]``.

    It reads like a list of the registered watchers in dispatch order.
    The list methods (``reverse``, ``append``, ``remove``, ...) change the
    instance's registry, keeping its index valid, so e.g. ``reverse()``
    changes the order watchers of equal precedence are called in.
    """

    __slots__ = ('_owner', '_name', '_what')

    def __init__(self, owner: Parameterized, name: str, what: str):
        self._owner = owner
        self._name = name
        self._what = what

    def __reduce__(self):
        return (type(self), (self._owner, self._name, self._what))

    def _list(self) -> list[Watcher] | None:
        store = self._owner._param__private.watchers
        return store.get(self._name, _EMPTY_DICT).get(self._what)

    def _slot(self) -> _Slot:
        """Where the list is registered, looked up holding no lock."""
        return _Slot(self._name, self._what, owner=self._owner, private=self._owner._param__private)

    def _created(self) -> list[Watcher]:
        """Return the list, creating it if missing."""
        slot = self._slot()
        with slot.lock:
            return slot.create()

    def __len__(self) -> int:
        lst = self._list()
        if lst is None:
            return 0
        if type(lst) is _WatcherList:
            with lst._lock:
                return len(lst) - lst._dead
        return len(lst)

    def __bool__(self) -> bool:
        return len(self) > 0

    def __iter__(self):
        return iter(_live(self._list()))

    def __reversed__(self):
        return reversed(_live(self._list()))

    def __getitem__(self, index):
        return _live(self._list())[index]

    def __contains__(self, watcher) -> bool:
        return any(w is watcher or w == watcher for w in _live(self._list()))

    def index(self, watcher, *args) -> int:
        return _live(self._list()).index(watcher, *args)

    def count(self, watcher) -> int:
        return _live(self._list()).count(watcher)

    def copy(self) -> list[Watcher]:
        return _live(self._list())

    def __eq__(self, other):
        if isinstance(other, _WatcherSequence):
            other = list(other)
        elif not isinstance(other, list):
            return NotImplemented
        return _live(self._list()) == other

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return repr(_live(self._list()))

    def append(self, watcher: Watcher) -> None:
        slot = self._slot()
        with slot.lock:
            list.append(slot.create(), watcher)

    def extend(self, watchers: Iterable[Watcher]) -> None:
        items = list(watchers)
        slot = self._slot()
        with slot.lock:
            list.extend(slot.create(), items)

    def __iadd__(self, watchers: Iterable[Watcher]) -> _WatcherSequence:
        # ``seq += items`` would extend, then fail assigning the sequence
        # back to the read-only mapping it came from: refuse up front.
        raise TypeError(
            "param.watchers is read-only; use .extend() to add watchers "
            "in place, or .param.watch() to register them."
        )

    def insert(self, index: t.SupportsIndex, watcher: Watcher) -> None:
        index = operator.index(index)
        slot = self._slot()
        with slot.lock:
            slot.create().insert(index, watcher)

    def remove(self, watcher: Watcher) -> None:
        slot = self._slot()
        for _ in range(_MAX_ATTEMPTS):
            lst = slot.current()
            if not isinstance(lst, _WatcherList):
                raise ValueError('list.remove(x): x not in list')
            if lst._remove_equal(watcher, slot):
                return
        raise RuntimeError('watchers changed during every attempt to remove one')

    def pop(self, index: t.SupportsIndex = -1) -> Watcher:
        lst = self._list()
        if lst is None:
            raise IndexError('pop from empty list')
        return lst.pop(index)

    def clear(self) -> None:
        lst = self._list()
        if lst is not None:
            lst.clear()

    def reverse(self) -> None:
        lst = self._list()
        if lst is not None:
            lst.reverse()

    def sort(self, *, key=None, reverse: bool = False) -> None:
        lst = self._list()
        if lst is not None:
            lst.sort(key=key, reverse=reverse)

    def __setitem__(self, index, value) -> None:
        index = _plain_index(index)
        if isinstance(index, slice):
            items = list(value)
            self._created()[index] = items
        else:
            self._created()[index] = value

    def __delitem__(self, index) -> None:
        lst = self._list()
        if lst is None:
            raise IndexError('list assignment index out of range')
        del lst[index]


class _WatchersByWhat(Mapping):
    """Read-only live view of ``obj.param.watchers[name]``: ``{what: watchers}``."""

    __slots__ = ('_owner', '_name')

    def __init__(self, owner: Parameterized, name: str):
        self._owner = owner
        self._name = name

    def __reduce__(self):
        return (type(self), (self._owner, self._name))

    def _by_what(self) -> dict[str, list[Watcher]]:
        return self._owner._param__private.watchers.get(self._name, _EMPTY_DICT)

    def __getitem__(self, what: str) -> _WatcherSequence:
        if not isinstance(what, str) or what not in self._by_what():
            raise KeyError(what)
        return _WatcherSequence(self._owner, self._name, _key(what))

    def __contains__(self, what) -> bool:
        return isinstance(what, str) and what in self._by_what()

    def __iter__(self):
        return iter(list(self._by_what()))

    def __len__(self) -> int:
        return len(self._by_what())

    def __repr__(self) -> str:
        return repr({what: _live(lst) for what, lst in list(self._by_what().items())})


class _WatchersView(Mapping):
    """
    Read-only live view of an instance's watchers, returned by
    ``obj.param.watchers``: ``{parameter: {what: watchers}}``. It always
    reflects the current registrations; Param keeps the indexed lists
    behind it to itself. Each sequence of watchers reads like a list and
    forwards list methods such as ``reverse()`` to the registry. To replace
    the registrations, assign a whole mapping to ``obj.param.watchers``.
    """

    __slots__ = ('_owner',)

    def __init__(self, owner: Parameterized):
        self._owner = owner

    def __reduce__(self):
        return (type(self), (self._owner,))

    def _store(self) -> dict[str, dict[str, list[Watcher]]]:
        return self._owner._param__private.watchers

    def __getitem__(self, name: str) -> _WatchersByWhat:
        if not isinstance(name, str) or name not in self._store():
            raise KeyError(name)
        return _WatchersByWhat(self._owner, _key(name))

    def __contains__(self, name) -> bool:
        return isinstance(name, str) and name in self._store()

    def __iter__(self):
        return iter(list(self._store()))

    def __len__(self) -> int:
        return len(self._store())

    def __repr__(self) -> str:
        return repr({
            name: {what: _live(lst) for what, lst in list(by_what.items())}
            for name, by_what in list(self._store().items())
        })
