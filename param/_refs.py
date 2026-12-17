"""Dependency views, binding and change notifications for Param references."""
from __future__ import annotations

import contextvars
import inspect
import threading
import types
import typing as t
import warnings
import weakref

from collections import defaultdict
from collections.abc import Mapping
from contextlib import contextmanager
from functools import partial
from itertools import count

# parameterized imports these helpers. Only look up its attributes at call time.
from . import parameterized as _pm
from ._utils import (
    ParamFutureWarning as _ParamFutureWarning,
    Skip, _find_stack_level, iscoroutinefunction,
)

if t.TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from ._watcher import _WatchState
    from .parameterized import Parameter, Parameterized, Parameters, Watcher

# Hook to apply to depends and bind arguments to turn them into valid parameters
_reference_transforms: list[t.Callable[[t.Any], t.Any]] = []

# Bumped whenever an object's references change, so `rx` can memoise walks
# over the graph those references are part of. `next()` on a count does not
# lose concurrent bumps the way `+= 1` can; this relies on the GIL or on
# CPython's per-object locking.
_ref_counter = count(1)
_ref_epoch = [0]

# PyPy aliases some of these to the Python function and method types.
_BUILTIN_CALLABLE_TYPES = frozenset({
    types.BuiltinFunctionType, types.MethodWrapperType,
    types.WrapperDescriptorType, types.MethodDescriptorType,
}) - {types.FunctionType, types.MethodType}

# Rewiring also removes and installs watchers on other objects. Serialize
# by target, using stripes to keep locks out of instance and pickle state.
_rewire_locks = tuple(threading.RLock() for _ in range(64))

# Syncing names by _InstancePrivate id.
_syncing_params: contextvars.ContextVar[tuple[int, dict[int, dict[str, object]]] | None] = contextvars.ContextVar(
    'param_syncing', default=None
)
_NOT_SYNCING: frozenset[str] = frozenset()


def register_reference_transform(transform):
    return _pm.register_reference_transform(transform)


def _bump_ref_epoch() -> None:
    _ref_epoch[0] = next(_ref_counter)


def _has_dynamic_spec(ref) -> bool:
    """Whether a subobject replacement can change the resolved Parameters."""
    ref = _pm.transform_reference(ref)
    if isinstance(ref, _pm.Parameter):
        return False
    info = getattr(ref, '_dinfo', None)
    if info is None:
        return False
    if isinstance(info, _LiveDependencyInfo):
        if info.refs._dynamic():
            return True
        nested = info.args
    else:
        nested = (*info.get('dependencies', ()), *info.get('kw', {}).values())
    for dep in nested:
        if isinstance(dep, str):
            # A method name can hide a dotted spec on the referenced method.
            owner = _pm.get_method_owner(ref)
            if owner is None or dep not in owner.param:
                return True
        elif _has_dynamic_spec(dep):
            return True
    return False


def _resolve_dep(reference, arg) -> list[Parameter]:
    if isinstance(arg, _pm.Parameter):
        return [arg]
    if isinstance(arg, str):
        owner = _pm.get_method_owner(reference)
        if owner is None:
            msg = f'Cannot resolve reference {arg!r} on {reference!r} since it is not a method.'
            raise ValueError(msg)
        if arg in owner.param:
            arg = owner.param[arg]
        elif '.' in arg:
            path = arg.split('.')
            arg = owner
            for attr in path[:-1]:
                arg = getattr(arg, attr)
            arg = arg.param[path[-1]]
        else:
            arg = getattr(owner, arg)
    return _pm.resolve_ref(arg)


def _is_async_fn(value: t.Any) -> bool:
    """Whether value is a coroutine or generator function."""
    # The inspect checks are comparatively slow and every function, method
    # or partial they could match is callable. Builtins (e.g. the operator
    # functions rx applies) have neither code flags nor a __dict__ to carry
    # a coroutine marker.
    if not callable(value) or type(value) in _BUILTIN_CALLABLE_TYPES:
        return False
    return iscoroutinefunction(value) or inspect.isgeneratorfunction(value)


def _is_bare_async_ref(value: t.Any) -> bool:
    """
    Whether value is a coroutine or generator function that has not been
    declared a reference with ``bind`` or ``depends``.
    """
    return not hasattr(value, '_dinfo') and _is_async_fn(value)


def _warn_bare_async_ref(value: t.Any, operand: bool = False) -> None:
    """
    Warn that rx will stop calling the bare coroutine or generator function
    ``value``. ``operand`` marks an input to an rx operation, which is called
    but whose result is never awaited or iterated.
    """
    if inspect.isasyncgenfunction(value):
        kind = 'async generator'
    elif inspect.isgeneratorfunction(value):
        kind = 'generator'
    else:
        kind = 'coroutine'
    func = value
    while isinstance(func, partial):
        func = func.func
    name = getattr(func, '__name__', repr(func))
    if operand:
        result = 'coroutine' if kind == 'coroutine' else 'async generator'
        message = (
            f"Passing the {kind} function {name!r} as an input to a reactive "
            f"operation is deprecated. It is currently called and the resulting "
            f"{result} is passed on without being awaited or iterated; in a "
            "future version the function itself will be passed on."
        )
    else:
        bound = f"param.bind({name}, ...)" if func is not value else f"param.bind({name})"
        message = (
            f"Passing the {kind} function {name!r} to a reactive expression is "
            "deprecated. In a future version rx will treat it like any other "
            "function, i.e. keep it as a value instead of calling and resolving "
            f"it. Wrap it with {bound} to keep resolving it."
        )
    warnings.warn(message, category=_ParamFutureWarning, stacklevel=_find_stack_level())


def _rewire_lock(obj) -> threading.RLock:
    return _rewire_locks[(id(obj) >> 4) % len(_rewire_locks)]


def _register_weak_listener(store: set, callback: Callable[..., t.Any]) -> None:
    ref_type = weakref.WeakMethod if inspect.ismethod(callback) else weakref.ref
    store.add(ref_type(callback, store.discard))


def _notify_weak_listeners(store: set | None, *args: t.Any) -> None:
    if not store:
        return
    for ref in tuple(store):
        callback = ref()
        if callback is not None:
            callback(*args)

def _watch_ref_change(owner: 'Parameterized', name: str, callback: Callable[[], t.Any]) -> None:
    """Notify ``callback`` when a reference is replaced without a value change."""
    private = owner._param__private
    if private.ref_change_watchers is None:
        private.ref_change_watchers = {}
    _register_weak_listener(private.ref_change_watchers.setdefault(name, set()), callback)


def _notify_ref_change(owner, name):
    watchers = owner._param__private.ref_change_watchers
    _notify_weak_listeners(watchers.get(name) if watchers else None)


def _watch_async_ref_settle_change(owner: 'Parameterized', name: str, callback: Callable[[], t.Any]) -> None:
    """Notify ``callback`` when an async reference schedules or settles."""
    private = owner._param__private
    if private.async_ref_settle_watchers is None:
        private.async_ref_settle_watchers = {}
    _register_weak_listener(private.async_ref_settle_watchers.setdefault(name, set()), callback)


def _notify_async_ref_settle_change(owner, name):
    watchers = owner._param__private.async_ref_settle_watchers
    _notify_weak_listeners(watchers.get(name) if watchers else None)


def _notify_ref_changes(owner, name):
    _notify_ref_change(owner, name)
    _notify_async_ref_settle_change(owner, name)


@contextmanager
def _syncing(parameterized, parameters):
    # Reuse the mapping to avoid a ContextVar.set on every reference update.
    states = _pm._context_value(_syncing_params)
    if states is None:
        states = {}
        _syncing_params.set((threading.get_ident(), states))
    key = id(parameterized._param__private)
    old = states.get(key)
    names: dict[str, object] = parameters if isinstance(parameters, dict) else {name: None for name in parameters}
    states[key] = names if old is None else {**old, **names}
    try:
        yield
    finally:
        if old is None:
            del states[key]
        else:
            states[key] = old


def _affected_refs(watchers, events):
    for names, watcher in watchers:
        owner = watcher.cls if watcher.inst is None else watcher.inst
        for event in events:
            if event.obj is owner and event.name in watcher.parameter_names:
                yield from names
                break


def _queue_reference(queue: _WatchState, groups, watcher, event):
    # Only the writing owner knows which source names reached this subscription.
    # Accumulate them on a batch-local copy, not the live registration.
    if groups is None:
        groups = {w._ref_group: i for i, w in enumerate(queue.watchers) if w._ref_group is not None}
    group = watcher._ref_group
    index = groups.get(group)
    names = queue.watchers[index].parameter_names if index is not None else ()
    if event.name not in names:
        entry = watcher._replace(parameter_names=(*names, event.name))
        entry._ref_group = group
        if index is None:
            groups[group] = len(queue.watchers)
            queue.watchers.append(entry)
        else:
            queue.watchers[index] = entry
    queue.events.append(event)
    return groups


def _combine_relays(calls):
    """Update all affected parameters of one follower in a single param.update."""
    relays = {}
    combined = []
    for watcher, events in calls:
        if watcher._is_ref_relay:
            target = id(watcher.fn.__self__.self)
            if target in relays:
                relays[target].extend(events)
                continue
            relays[target] = events
        combined.append((watcher, events))
    return combined


def _setup_refs(self_: Parameters, refs: Mapping[str, Iterable[t.Any]], watchers):
    for name, deps in refs.items():
        groups: defaultdict[t.Any, dict[str, None]] = defaultdict(dict)
        nodes = {}
        for dep in deps:
            if isinstance(dep, _pm.Parameter):
                if dep.name is not None:
                    groups[dep.owner][dep.name] = None
            else:
                nodes[id(dep)] = dep
        for node in nodes.values():
            watchers.append(((name,), node._subscribe(self_._sync_refs, precedence=-1)))
        for owner, names in groups.items():
            watchers.append(((name,), owner.param._watch(self_._sync_refs, list(names), precedence=-1)))


def _rewatch_refs(self_: Parameters, name, deps, pending):
    obj = t.cast("Parameterized", self_.self)
    private = obj._param__private
    self_._setup_refs({name: deps}, pending.watchers)
    with _rewire_lock(obj):
        if private.pending_refs is None:
            private.pending_refs = {}
        private.pending_refs[name] = pending


def _bind_ref(self_: Parameters, pobj, name, ref, deps, is_async):
    obj = t.cast("Parameterized", self_.self)
    private = obj._param__private
    if pobj.readonly:
        raise TypeError("Read-only parameter '%s' cannot be modified" % name)
    if pobj.constant and not _pm._can_edit_constant(obj):
        raise TypeError("Constant parameter '%s' cannot be modified" % name)

    pending = _PendingRef()
    lock = _rewire_lock(obj)
    committed = False
    val = _pm.Undefined
    try:
        self_._rewatch_refs(name, deps, pending)
        # A bound function may write to its own inputs on every call.
        for _ in range(3):
            pending.dirty = False
            try:
                val = _pm.resolve_value(ref, pobj.nested_refs)
            except Skip:
                val = _pm.Undefined
            write = not is_async and val is not _pm.Undefined
            if write:
                pobj._validate(val)
            with lock:
                if not private.pending_refs or private.pending_refs.get(name) is not pending:
                    return
                if not pending.dirty:
                    del private.pending_refs[name]
                    private.replace_ref(name, ref, pending)
                    committed = True
                    if write:
                        old = private.values.get(name, pobj.default)
                        private.values[name] = val
                        return old, val, True
                    generation = private.ref_generations[name]
                    break
            if inspect.iscoroutine(val):
                val.close()
                val = _pm.Undefined
        else:
            raise RuntimeError(f"Cannot bind parameter {name!r}: its dependencies kept changing")
    finally:
        if not committed:
            with lock:
                if private.pending_refs and private.pending_refs.get(name) is pending:
                    del private.pending_refs[name]
            for _, watcher in pending.watchers:
                watcher.remove()
            if inspect.iscoroutine(val):
                val.close()
    if is_async:
        _pm.async_executor(partial(self_._async_ref, name, t.cast("t.Awaitable[t.Any]", val), generation))
    _notify_ref_changes(obj, name)


def _sync_refs(self_: Parameters, *events):
    if self_.self is None:
        return
    private = self_.self._param__private
    with _rewire_lock(self_.self):
        if private.pending_refs:
            for pending in private.pending_refs.values():
                if any(_affected_refs(pending.watchers, events)):
                    pending.dirty = True
        refs = private.refs
        generations = {}
        for name in _affected_refs(private.ref_watchers, events):
            if name not in generations:
                private.ref_generations[name] += 1
                generations[name] = private.ref_generations[name]
    if not generations:
        return
    scheduled = []
    updates = {}
    for pname in generations:
        ref = refs[pname]
        recursive = self_[pname].nested_refs
        try:
            new_val = _pm.resolve_value(ref, recursive)
        except Skip:
            new_val = _pm.Undefined
        if new_val is Skip or new_val is _pm.Undefined:
            continue
        elif _is_async_fn(ref):
            generation = generations[pname]
            _pm.async_executor(partial(
                self_._async_ref, pname, t.cast("t.Awaitable[t.Any]", new_val), generation
            ))
            scheduled.append(pname)
            continue

        updates[pname] = new_val

    # A watcher writing a skipped or scheduled name should unbind it.
    if len(updates) != len(generations):
        generations = {name: generations[name] for name in updates}
    try:
        with _pm.edit_constant(self_.self):
            with _syncing(self_.self, generations):
                self_._update(updates)
    finally:
        for pname in scheduled:
            _notify_async_ref_settle_change(self_.self, pname)


def _resolve_ref(self_: Parameters, pobj: Parameter, value: t.Any):
    is_async = _is_async_fn(value)
    deps = _pm.resolve_ref(value, pobj.nested_refs, flat=False)
    if not (deps or is_async):
        return None, None, value, False, False
    ref = value
    try:
        value = _pm.resolve_value(value, recursive=pobj.nested_refs)
    except Skip:
        value = _pm.Undefined
    if is_async and pobj.name:
        generation = self_._schedule_async_ref(pobj.name)
        _pm.async_executor(partial(
            self_._async_ref, pobj.name, t.cast("t.Awaitable[t.Any]", value), generation
        ))
        value = None
    return ref, deps, value, is_async, bool(is_async and pobj.name)


def _schedule_async_ref(self_: Parameters, pname: str) -> int:
    # During initialization there is no previous binding to replace. Mark
    # the reference unsettled before handing the task to the executor.
    if self_.self is None:
        return 0
    private = self_.self._param__private
    with _rewire_lock(self_.self):
        private.ref_generations[pname] += 1
        return private.ref_generations[pname]


def _settle_async_ref(self_: Parameters, pname: str, generation: int):
    """
    Record that the resolution identified by ``generation`` produced a
    value, or gave up on producing one.

    A superseded task settling late must not mark the reference settled for
    the generation that superseded it, so the generation is recorded rather
    than cleared. Generators settle on every value they yield, so a
    reference is unsettled only until its next value arrives, not until the
    generator is exhausted.
    """
    if self_.self is None or not generation:
        return
    settled = self_.self._param__private.async_ref_settled
    with _rewire_lock(self_.self):
        settled[pname] = max(settled[pname], generation)
    _notify_async_ref_settle_change(self_.self, pname)


def _awaiting_ref(self_: Parameters, pname: str) -> bool:
    """Whether an asynchronous reference has not yet produced a value."""
    if self_.self is None:
        return False
    private = self_.self._param__private
    ref = private.refs.get(pname)
    return _is_async_fn(ref) and private.ref_generations[pname] != private.async_ref_settled[pname]


async def _async_ref(self_: Parameters, pname: str, awaitable: t.Awaitable[t.Any], generation: int = 0):
    if self_.self is None:
        return
    if not self_.self._param__private.initialized:
        _pm.async_executor(partial(self_._async_ref, pname, awaitable, generation))
        return

    import asyncio  # cleanup: ignore[deferred-stdlib-import] Keep synchronous imports cheap.
    current_task = asyncio.current_task()
    private = self_.self._param__private
    async_refs = private.async_refs
    with _rewire_lock(self_.self):
        running_task = async_refs.get(pname)
        # Queued runs of one binding start in order and cancel their
        # predecessor. A late start must never cancel a newer task.
        stale = private.ref_generations.get(pname) != generation and (
            running_task is not None or not _is_async_fn(private.refs.get(pname))
        )
        if not stale:
            if running_task is not None and running_task is not current_task:
                running_task.cancel()
            async_refs[pname] = current_task
    if stale:
        # reactive imports the reference helpers during initialization.
        from .reactive import _close_stale
        await _close_stale(awaitable)
        return
    try:
        # Settle in the same batch as the value is written, so readers
        # are notified once the reference counts as settled rather than
        # skipping the update that delivers its value.
        if isinstance(awaitable, types.AsyncGeneratorType):
            async for new_obj in awaitable:
                with _pm.batch():
                    with _syncing(self_.self, {pname: generation}):
                        self_._update({pname: new_obj})
                    self_._settle_async_ref(pname, generation)
        else:
            # Await outside _syncing so a cancelled run cannot restore a stale syncing set.
            try:
                value = await awaitable
            except Skip:
                self_._settle_async_ref(pname, generation)
            else:
                with _pm.batch():
                    with _syncing(self_.self, {pname: generation}):
                        self_._update({pname: value})
                    self_._settle_async_ref(pname, generation)
    finally:
        try:
            self_._settle_async_ref(pname, generation)
        finally:
            with _rewire_lock(self_.self):
                if async_refs.get(pname) is current_task:
                    del async_refs[pname]


class _FlatRefs(Mapping[str, 'Parameter']):
    """Read-only keyword dependencies, with the names used by HoloViews streams."""

    __slots__ = ('raw', '_bound', '_cache')

    def __init__(self, refs, bound=False):
        self.raw = refs
        self._bound = bound
        self._cache = None

    def parameters(self):
        return list(self._flat().values())

    def _dynamic(self):
        return any(_has_dynamic_spec(ref) for ref in self.raw.values())

    def _flatten(self):
        flat = {}
        for key, ref in self.raw.items():
            if isinstance(ref, (_pm.Parameter, str)):
                flat[key] = ref
                continue
            if not self._bound or key == '__fn':
                # A name that passed for the argument itself would make
                # HoloViews call the function with the wrong value.
                base = key if self._bound else f'__kwarg_{key}'
                for i, p in enumerate(_pm.resolve_ref(ref)):
                    name = base if not i else f'{base}_arg{i}'
                    while i and name in self.raw:
                        name += '_'
                    flat[name] = p
                continue
            info = ref._dinfo
            if isinstance(info, _LiveDependencyInfo):
                args, kw = info.args, info.refs._flat()
            else:
                args, kw = info.get('dependencies', ()), info.get('kw', {})
            for i, arg in enumerate(args):
                name = f'{key}_arg{i}'
                for j, p in enumerate(_resolve_dep(ref, arg)):
                    flat[name if not j else f'{name}_arg{j}'] = p
            prefix = f'{key}_' if key.startswith('__kwarg_') else f'{key}_arg_'
            for name, p in kw.items():
                flat[prefix + name] = p
        return flat

    def _flat(self) -> dict[str, Parameter]:
        epoch = _ref_epoch[0]
        cache = self._cache
        if cache is None or cache[0] != epoch:
            # A dotted spec follows values that no epoch bump announces, so
            # views over one are recomputed on every read.
            dynamic = self._dynamic()
            self._cache = cache = (None if dynamic else epoch, self._flatten())
        return cache[1]

    def __repr__(self):
        return repr(self._flat())

    def __getitem__(self, key):
        return self._flat()[key]

    def __iter__(self):
        return iter(self._flat())

    def __len__(self):
        return len(self._flat())


class _LiveDependencyInfo(dict):
    """A shallow dict copy shares the view, while copying ``kw`` takes a snapshot."""

    __slots__ = ('args', 'refs')

    def __init__(self, info, args, kw, watch, on_init, bound):
        self.args = args
        self.refs = _FlatRefs(kw, bound)
        if args and any(hasattr(arg, '_dinfo') for arg in args):
            args = _FlatRefs({str(i): arg for i, arg in enumerate(args)}).values()
        super().__init__(info, dependencies=args, kw=self.refs, watch=watch, on_init=on_init)


class _PendingRef:
    """Subscribe before reading, so writes during resolution can request a retry."""

    def __init__(self):
        self.watchers: list[tuple[tuple[str, ...], Watcher]] = []
        self.dirty = False
