"""Indexed storage for the watchers registered on Parameterized objects."""
from __future__ import annotations

import operator
import threading
import typing as t

from collections import deque, namedtuple
from collections.abc import Mapping, MutableSequence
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


# One re-entrant lock guards every lookup in and change to the watcher
# registries: the per-instance stores and their _WatcherLists, and the
# lists in Parameter.watchers. Each operation holds it throughout,
# including the equality comparisons that removal by fields needs, so it
# sees and changes one consistent state: main's list.remove, made atomic.
# User code that runs meanwhile on the same thread (an __eq__, a custom
# container) and calls back into the registry re-enters the lock, and with
# a single lock there is no lock order to get wrong. Watcher callbacks never
# run under it: dispatch copies the list under it and iterates the copy
# after, and per-instance Parameters, whose creation fires watchers, are
# resolved before locking. Watchers and lists an operation removes are kept
# alive until the outermost hold is released (see _locked), so finalizers
# that dropping the last reference fires never run under it either.
_LOCK = threading.RLock()

_held = threading.local()


class _Locked:
    """
    ``with _LOCKED:`` holds ``_LOCK``, and on releasing the outermost hold
    on this thread drops the references :func:`_keep` collected meanwhile,
    after unlocking.
    """

    __slots__ = ()

    def __enter__(self) -> None:
        _LOCK.acquire()
        _held.depth = getattr(_held, 'depth', 0) + 1

    def __exit__(self, *exc) -> None:
        depth = _held.depth = _held.depth - 1
        if depth:
            _LOCK.release()
            return
        kept = getattr(_held, 'kept', None)
        _held.kept = None
        _LOCK.release()
        del kept


_LOCKED = _Locked()


def _keep(obj: t.Any) -> None:
    """
    Keep ``obj`` alive until the outermost ``with _LOCKED:`` exits. Call it
    inside one.
    """
    kept = getattr(_held, 'kept', None)
    if kept is None:
        kept = _held.kept = []
    kept.append(obj)


def _key(name: t.Any) -> str:
    """``name`` as an exact str, for use as a registry key."""
    if type(name) is str:
        return name
    if isinstance(name, str):
        return str.__str__(name)
    raise TypeError(f'watcher keys must be strings, not {type(name).__name__}')


class _WatcherStore(dict):
    """
    The per-instance ``{parameter: {what: _WatcherList}}`` watcher dict.
    Only Param holds it: ``param.watchers`` is a live view of it (see
    :class:`_WatchersView`) and its setter builds a new one.
    """

    __slots__ = ()

    def __reduce_ex__(self, protocol):
        return (dict, (dict(self),))


class _WatcherList(list):
    """
    The list of an instance's watchers registered for one parameter and one
    ``what``, held only by the instance's :class:`_WatcherStore`.

    An identity index on the side maps ``id(watcher)`` to its position, so
    membership and removal of a given watcher are dict lookups that compare
    no watchers. Removing from the middle leaves a ``None`` tombstone
    instead of shifting the items after it. Dispatch and ``param.watchers``
    skip tombstones in their own copies, and they are squeezed out in one
    pass once they outnumber the live watchers, or before the list is
    changed through list's methods (which ``param.watchers`` forwards to),
    so removal is amortized O(1) in any order. Later occurrences of a
    duplicate wait in ``_more``, and appends are indexed lazily.

    Param changes the list only while holding ``_LOCK``. Copies and pickles
    are plain lists, which Param upgrades again when it restores a
    Parameterized instance.
    """

    __slots__ = ('_slots', '_more', '_dead', '_len')

    _slots: dict[int, int] | None
    _more: dict[int, deque[int]]
    _dead: int
    _len: int

    # Below this length a scan is cheaper than keeping an index.
    _INDEX_MIN = 8

    def __init__(self, iterable: Iterable[Watcher] = ()):
        super().__init__(iterable)
        self._slots = None
        self._more = {}
        self._dead = 0
        self._len = 0

    def __reduce_ex__(self, protocol):
        return (list, ([w for w in self if w is not None],))

    def _compact(self) -> None:
        """Squeeze out the tombstones. Call it holding ``_LOCK``."""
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
        with _LOCKED:
            self._compact()
            super().insert(index, watcher)

    def remove(self, watcher):
        with _LOCKED:
            for w in self:
                if w is not None and (w is watcher or w == watcher):
                    i = self._locate(w)
                    if i >= 0:
                        _keep(w)
                        self._remove_at(i, w)
                    return
        raise ValueError('list.remove(x): x not in list')

    def pop(self, index: t.SupportsIndex = -1):
        index = operator.index(index)
        with _LOCKED:
            self._compact()
            return super().pop(index)

    def clear(self):
        with _LOCKED:
            dropped = list.copy(self)
            super().clear()
            self._dead = 0
            self._slots = None
            _keep(dropped)

    def reverse(self):
        with _LOCKED:
            self._compact()
            super().reverse()

    def sort(self, *, key=None, reverse=False):
        with _LOCKED:
            self._compact()
            super().sort(key=key, reverse=reverse)

    def __setitem__(self, index, value):
        if isinstance(index, slice):
            value = list(value)
        with _LOCKED:
            self._compact()
            dropped = list.__getitem__(self, index)
            super().__setitem__(index, value)
            _keep(dropped)

    def __delitem__(self, index):
        with _LOCKED:
            self._compact()
            dropped = list.__getitem__(self, index)
            super().__delitem__(index)
            _keep(dropped)

    def __imul__(self, n: t.SupportsIndex) -> _WatcherList:
        with _LOCKED:
            self._compact()
            dropped = list.copy(self)
            super().__imul__(n)
            _keep(dropped)
        return self


def _locate_watcher(watchers: list[Watcher], watcher: Watcher) -> int:
    """
    Position of the first occurrence of ``watcher`` itself, or -1. Call it
    holding ``_LOCK``.
    """
    if type(watchers) is _WatcherList:
        return watchers._locate(watcher)
    for i, w in enumerate(watchers):
        if w is watcher:
            return i
    return -1


def _remove_watcher_at(watchers: list[Watcher], i: int, watcher: Watcher) -> None:
    """
    Remove ``watcher`` at ``i``. Call it holding ``_LOCK`` and a reference
    to ``watcher``.
    """
    _keep(watcher)
    if type(watchers) is _WatcherList:
        watchers._remove_at(i, watcher)
    else:
        del watchers[i]


class _Slot:
    """
    Where one list of watchers is registered, for one parameter ``name`` and
    one ``what``: the registry of an instance (whose private state is
    ``private``), or the ``watchers`` mapping of the Parameter ``pobj``.
    Call its methods holding ``_LOCK``.
    """

    __slots__ = ('name', 'what', 'private', 'pobj')

    def __init__(self, name: str, what: str, private: t.Any = None, pobj: t.Any = None):
        self.name = name
        self.what = what
        self.private = private
        self.pobj = pobj

    def lookup(self) -> list[Watcher] | None:
        """Return the registered list, or None."""
        if self.private is not None:
            return self.private.watchers.get(self.name, _EMPTY_DICT).get(self.what)
        return self.pobj.watchers.get(self.what)

    def create(self) -> list[Watcher]:
        """:meth:`lookup`, creating the list if missing."""
        if self.private is not None:
            store = self.private.watchers
            by_what = store.get(self.name)
            if by_what is None:
                by_what = store[self.name] = {}
            watchers = by_what.get(self.what)
            if watchers is None:
                watchers = by_what[self.what] = _WatcherList()
            return watchers
        by_what = self.pobj.watchers
        if self.what not in by_what:
            by_what[self.what] = []
        return by_what[self.what]


def _owned_by(w: t.Any, inst: t.Any, cls: t.Any) -> bool:
    """Whether ``w`` is a Watcher of ``inst`` and ``cls``, compared by identity."""
    return (
        issubclass(type(w), Watcher)
        and tuple.__getitem__(w, 0) is inst
        and tuple.__getitem__(w, 1) is cls
    )


def _discard_from(watchers: list[Watcher], watcher: Watcher) -> None:
    """
    Remove ``watcher`` from ``watchers``: its first occurrence, or else the
    first watcher with the same fields (e.g. rebuilt by
    ``Parameterized.__setstate__``), with the owners compared by identity so
    an owner with a custom ``__eq__`` is never asked. Missing is a no-op.
    Call it holding ``_LOCK``.
    """
    i = _locate_watcher(watchers, watcher)
    if i < 0:
        inst, cls, fields = watcher.inst, watcher.cls, watcher[2:]
        for match in watchers:
            if match is not None and _owned_by(match, inst, cls) and match[2:] == fields:
                break
        else:
            return
        watcher = match
        i = _locate_watcher(watchers, watcher)
        if i < 0:
            return
    _remove_watcher_at(watchers, i, watcher)


def _discard_all(watchers: list[Watcher], removed: list[Watcher]) -> bool:
    """
    Remove every one of ``removed`` from the plain list ``watchers`` by
    identity in one pass if all of them are present, and return whether it
    did. Call it holding ``_LOCK``.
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
    _keep(watchers[:])
    watchers[:] = kept
    return True


def _discard_watchers(watchers: list[Watcher], removed: list[Watcher]) -> None:
    """
    Remove each of ``removed`` from ``watchers`` like :func:`_discard_from`,
    in order. Call it holding ``_LOCK``.
    """
    if len(removed) > 1 and type(watchers) is list and _discard_all(watchers, removed):
        return
    for watcher in removed:
        _discard_from(watchers, watcher)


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
    :class:`_Slot` whose ``name`` is an exact str.

    With ``create``, the owner and every name are validated, as ``watch``
    and ``unwatch`` do, and per-instance Parameters are created, so callers
    that resolve all their lists before changing any of them change nothing
    when a name is invalid. Without it, unknown names are left out. Call it
    before taking ``_LOCK``: creating a per-instance Parameter sets its
    owner, which runs the watchers on ``owner``.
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
            resolved.append(_Slot(name, what, private=private))
            continue
        if inst is None or private is None:
            pobj = cls_params[name]
        elif create:
            pobj = inst.param[name]
        else:
            pobj = private.params.get(name) or cls_params[name]
        resolved.append(_Slot(name, what, pobj=pobj))
    return resolved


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
    with _LOCKED:
        for slot in slots:
            watchers = slot.create()
            if append:
                watchers.append(watcher)
            else:
                _discard_from(watchers, watcher)


def _remove_watchers(watchers: Iterable[Watcher]) -> None:
    """
    Unregister many watchers at once, equivalent to calling ``remove()`` on
    each in order but touching each affected list once. Every watcher is
    validated before any is removed, so an invalid one (an unknown name, a
    partially initialized owner) raises and removes nothing.
    """
    resolved = [
        (w, _resolve_parameters(w.inst, w.cls, w.parameter_names, _key(w.what), True))
        for w in watchers
    ]
    with _LOCKED:
        groups: dict[int, tuple[list[Watcher], list[Watcher]]] = {}
        for watcher, slots in resolved:
            for slot in slots:
                lst = slot.create()
                group = groups.get(id(lst))
                if group is None:
                    groups[id(lst)] = (lst, [watcher])
                else:
                    group[1].append(watcher)
        for lst, grouped in groups.values():
            _discard_watchers(lst, grouped)


def _watcher_registered(watcher: Watcher) -> bool:
    """Whether ``watcher`` itself is registered for every parameter it watches."""
    slots = _resolve_parameters(
        watcher.inst, watcher.cls, watcher.parameter_names, _key(watcher.what), False
    )
    if len(slots) != len(watcher.parameter_names):
        return False
    with _LOCKED:
        for slot in slots:
            lst = slot.lookup()
            if lst is None or _locate_watcher(lst, watcher) < 0:
                return False
    return True


def _build_store(value: Mapping) -> _WatcherStore:
    """
    Build a fresh watcher store from the ``{parameter: {what: iterable of
    watchers}}`` mapping given to the ``param.watchers`` setter, copying
    every sequence into a new indexed list, with the keys as exact strs.
    """
    store = _WatcherStore()
    for name, by_what in value.items():
        store[_key(name)] = {
            _key(what): _WatcherList([w for w in watchers if w is not None])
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

    def _snapshot(self) -> list[Watcher]:
        """Copy the registered watchers, looking them up under ``_LOCK``."""
        with _LOCK:
            return _live(self._list())

    def _created(self) -> list[Watcher]:
        """Return the list, creating it if missing. Call it holding ``_LOCK``."""
        return _Slot(self._name, self._what, private=self._owner._param__private).create()

    def __len__(self) -> int:
        with _LOCKED:
            lst = self._list()
            if lst is None:
                return 0
            if type(lst) is _WatcherList:
                return len(lst) - lst._dead
            return len(lst)

    def __bool__(self) -> bool:
        return len(self) > 0

    def __iter__(self):
        return iter(self._snapshot())

    def __reversed__(self):
        return reversed(self._snapshot())

    def __getitem__(self, index):
        return self._snapshot()[index]

    def __contains__(self, watcher) -> bool:
        return any(w is watcher or w == watcher for w in self._snapshot())

    def index(self, watcher, *args) -> int:
        return self._snapshot().index(watcher, *args)

    def count(self, watcher) -> int:
        return self._snapshot().count(watcher)

    def copy(self) -> list[Watcher]:
        return self._snapshot()

    def __eq__(self, other):
        if isinstance(other, _WatcherSequence):
            other = list(other)
        elif not isinstance(other, list):
            return NotImplemented
        return self._snapshot() == other

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return repr(self._snapshot())

    def append(self, watcher: Watcher) -> None:
        with _LOCKED:
            list.append(self._created(), watcher)

    def extend(self, watchers: Iterable[Watcher]) -> None:
        items = list(watchers)
        with _LOCKED:
            list.extend(self._created(), items)

    def __iadd__(self, watchers: Iterable[Watcher]) -> _WatcherSequence:
        # ``seq += items`` would extend, then fail assigning the sequence
        # back to the read-only mapping it came from: refuse up front.
        raise TypeError(
            "param.watchers is read-only; use .extend() to add watchers "
            "in place, or .param.watch() to register them."
        )

    def insert(self, index: t.SupportsIndex, watcher: Watcher) -> None:
        with _LOCKED:
            self._created().insert(index, watcher)

    def remove(self, watcher: Watcher) -> None:
        with _LOCKED:
            lst = self._list()
            if lst is None:
                raise ValueError('list.remove(x): x not in list')
            lst.remove(watcher)

    def pop(self, index: t.SupportsIndex = -1) -> Watcher:
        with _LOCKED:
            lst = self._list()
            if lst is None:
                raise IndexError('pop from empty list')
            return lst.pop(index)

    def clear(self) -> None:
        with _LOCKED:
            lst = self._list()
            if lst is not None:
                lst.clear()

    def reverse(self) -> None:
        with _LOCKED:
            lst = self._list()
            if lst is not None:
                lst.reverse()

    def sort(self, *, key=None, reverse: bool = False) -> None:
        with _LOCKED:
            lst = self._list()
            if lst is not None:
                lst.sort(key=key, reverse=reverse)

    def __setitem__(self, index, value) -> None:
        if isinstance(index, slice):
            value = list(value)
        with _LOCKED:
            self._created()[index] = value

    def __delitem__(self, index) -> None:
        with _LOCKED:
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
        with _LOCK:
            if not isinstance(what, str) or what not in self._by_what():
                raise KeyError(what)
        return _WatcherSequence(self._owner, self._name, _key(what))

    def __contains__(self, what) -> bool:
        with _LOCK:
            return isinstance(what, str) and what in self._by_what()

    def __iter__(self):
        with _LOCK:
            return iter(list(self._by_what()))

    def __len__(self) -> int:
        with _LOCK:
            return len(self._by_what())

    def __repr__(self) -> str:
        with _LOCK:
            items = {what: _live(lst) for what, lst in self._by_what().items()}
        return repr(items)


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
        with _LOCK:
            if not isinstance(name, str) or name not in self._store():
                raise KeyError(name)
        return _WatchersByWhat(self._owner, _key(name))

    def __contains__(self, name) -> bool:
        with _LOCK:
            return isinstance(name, str) and name in self._store()

    def __iter__(self):
        with _LOCK:
            return iter(list(self._store()))

    def __len__(self) -> int:
        with _LOCK:
            return len(self._store())

    def __repr__(self) -> str:
        with _LOCK:
            items = {
                name: {what: _live(lst) for what, lst in by_what.items()}
                for name, by_what in self._store().items()
            }
        return repr(items)
