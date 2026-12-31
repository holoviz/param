"""Thread-local watcher state and notification queues for batch transactions."""
from __future__ import annotations

import contextvars
import heapq
import threading
import typing as t

from collections import OrderedDict
from contextlib import contextmanager, ExitStack
from itertools import count

from . import parameterized as _pm

if t.TYPE_CHECKING:
    from collections.abc import Callable

    from .parameterized import Event, Watcher


@contextmanager
def _batch_call_watchers(parameterized, enable=True, run=True):
    """Manage batching of watcher calls with optional queueing and execution.

    This internal version of `batch_call_watchers` allows control over whether
    events are queued and whether accumulated watchers are executed upon exit.

    Parameters
    ----------
    parameterized : object
        The object whose watchers are being managed.
    enable : bool, optional
        If `True`, enable batching of events. Defaults to `True`.
    run : bool, optional
        If `True`, execute accumulated watchers on exit.
        If `False`, they remain queued. Defaults to `True`.

    Yields
    ------
    None:
        This is a context manager that temporarily modifies watcher behavior.
    """
    state = _get_watch_state(parameterized) if enable else None
    batch_watch = state.set_batch_watch(True) if state is not None else False
    try:
        yield
    finally:
        if state is not None:
            state.set_batch_watch(batch_watch)
        if run and _batch_queue(parameterized) is None:
            parameterized.param._batch_call_watchers()


class _WatchState:
    """One object's notification queue and thread-local flags.

    A `batch()` transaction owns a separate queue for each object it
    touches. Only the thread-local states contribute to `_WatchStates.active`.
    """

    __slots__ = ('batch_watch', 'trigger', 'event_modes', 'events', 'watchers', 'states', 'deferred')

    def __init__(self, states: _WatchStates | None = None):
        self.batch_watch = False
        self.trigger = False
        self.event_modes: dict[str, str] | None = None
        self.events: list[Event] = []
        self.watchers: list[Watcher] = []
        self.deferred: list[tuple[Watcher, list[Event]]] | None = None
        self.states = states

    def set_batch_watch(self, value: bool) -> bool:
        old = self.batch_watch
        if old is not value:
            self.batch_watch = value
            if self.states is not None:
                self.states.active += 1 if value else -1
        return old

    def set_trigger(self, value: bool) -> bool:
        old = self.trigger
        if old is not value:
            self.trigger = value
            if self.states is not None:
                self.states.active += 1 if value else -1
        return old

    def clear_queue(self) -> None:
        self.events, self.watchers = [], []

    @property
    def idle(self) -> bool:
        return not (self.batch_watch or self.trigger or self.event_modes or self.events or self.watchers)


class _WatchStates(dict):
    """Index states by object id. Count active flags to skip lookups on ordinary writes."""

    __slots__ = ('owner', 'active')

    def __init__(self, owner: int | None):
        super().__init__()
        self.owner = owner
        self.active = 0


# Reuse the mapping to avoid a ContextVar.set on every update. Threads
# can inherit a context on free-threaded builds, so check the owner before
# using its states. Tasks on the same thread can share this mapping.
_watch_states: contextvars.ContextVar[_WatchStates] = contextvars.ContextVar(
    'param_watch_states', default=_WatchStates(None)
)

_MAX_WATCH_STATES = 64


def _local_watch_state(obj) -> _WatchState | None:
    states = _watch_states.get()
    if states and states.owner == threading.get_ident():
        return states.get(id(obj))
    return None


def _get_watch_state(obj) -> _WatchState:
    """Return ``obj``'s state in this thread, creating it if needed."""
    states = _watch_states.get()
    ident = threading.get_ident()
    if states.owner != ident:
        states = _WatchStates(ident)
        _watch_states.set(states)
    key = id(obj)
    state = states.get(key)
    if state is None:
        # Idle states hold no object references and can be reused even
        # if a new object gets the same id. Prune them in batches.
        if len(states) >= _MAX_WATCH_STATES:
            for k in [k for k, v in states.items() if v.idle]:
                del states[k]
        state = states[key] = _WatchState(states)
    return state


class _Batch:
    """State for one `batch()` transaction: objects touched so far, in
    touch order, and whether it has already been flushed (so a task
    that outlives the block falls back to ordinary behavior instead of
    queuing into a transaction that will never drain again), and the
    thread that opened it: a thread started inside the block inherits
    the context on builds where `sys.flags.thread_inherit_context` is
    set (the default on free-threaded builds), but must not join the
    transaction, which only the opening thread drains. While a
    pass is flushing, ``recent`` also records each touch, so the pass can
    fold what a watcher sets into watchers that have not run yet.
    """

    __slots__ = ('touched', 'closed', 'owner', 'recent', 'rx_values', 'redefinitions', 'structure')

    def __init__(self):
        # Each touched object's queued events and watchers.
        self.touched: dict[t.Any, _WatchState] = {}
        self.closed = False
        self.owner = threading.get_ident()
        self.recent: list[t.Any] | None = None
        # Compare redefined nodes with their pre-batch values before grouping
        # their subscribers with ordinary writes. Structure listeners run last.
        self.rx_values: dict[t.Any, t.Any] = {}
        self.redefinitions: dict[int, Callable[[], None]] = {}
        self.structure: OrderedDict[t.Any, Callable[[], None]] = OrderedDict()

    @property
    def active(self) -> bool:
        return not self.closed and self.owner == threading.get_ident()


# The transaction active in this context, or None. A ContextVar rather
# than a module attribute so concurrent transactions on different
# threads/tasks never share one; nested `batch()` calls reuse it.
_param_batch: contextvars.ContextVar[_Batch | None] = contextvars.ContextVar(
    'param_batch', default=None
)


def _batch_queue(obj) -> _WatchState | None:
    """Return the queue for this write, or None for immediate dispatch.

    Register the object with an open transaction even if it is also
    individually batched. During a flush, record each touch so the
    current pass can fold it into watchers that have not yet run.
    """
    current = _param_batch.get()
    if current is not None and current.active:
        queue = current.touched.get(obj)
        if queue is None:
            queue = current.touched[obj] = _WatchState()
            # Move pending writes before queuing the first new one so ordinary
            # watchers and rx subscriptions coalesce across both batches.
            local = _local_watch_state(obj)
            if local is not None and local.events:
                queue.events, queue.watchers = local.events, local.watchers
                local.clear_queue()
        if current.recent is not None:
            current.recent.append(obj)
        return queue
    states = _watch_states.get()
    if states.active and states.owner == threading.get_ident():
        state = states.get(id(obj))
        if state is not None and state.batch_watch:
            return state
    return None


def _is_triggering(obj) -> bool:
    """Return whether `Parameters.trigger` is active for this object."""
    states = _watch_states.get()
    if states.active and states.owner == threading.get_ident():
        state = states.get(id(obj))
        return state is not None and state.trigger
    return False


def _watcher_group_key(watcher: Watcher):
    """Return a watcher's identity for coalescing across owners:
    everything but `inst`/`cls`/`parameter_names`, which are expected
    to differ per owner for what is otherwise one shared registration.
    """
    if watcher._is_ref_relay:
        # Parameter and rx inputs of the same target share one update.
        return ('relay', id(watcher.fn.__self__.self))
    try:
        hash(watcher.fn)
    except TypeError:
        fn_key = id(watcher.fn)
    else:
        fn_key = watcher.fn
    # _sync_refs accepts both kinds of events in one call. A bind can
    # depend on both a Parameter and an rx expression.
    what = 'value' if watcher.what == 'rx' and watcher._is_ref_relay else watcher.what
    return (fn_key, watcher.mode, watcher.onlychanged, what,
            watcher.queued, watcher.precedence)


class _WatcherGroup:
    """One coalesced group inside `_flush_batch`: a watcher, the owners
    merged into it, their combined events, and (outside 'args' mode)
    the names contributed so far, to catch a keyword collision.
    """

    __slots__ = ('watcher', 'owners', 'events', 'names', 'index', 'merged')

    def __init__(self, watcher: Watcher):
        self.watcher = watcher
        self.owners: dict[t.Any, None] = {}
        self.events: list[Event] = []
        # Event name -> the owner that contributed it.
        self.names: dict[t.Any, t.Any] = {}
        # (owner or rx node id, name, what) -> position in `events`.
        self.index: dict[tuple[int, str, str], int] = {}
        # Positions in `events` that combine more than one set.
        self.merged: set[int] = set()


def _flush_rank(watcher: Watcher) -> tuple[bool, t.Any]:
    """
    Order a watcher runs in within a `batch()` pass: lowest precedence
    first, except that the ``_sync_refs`` relays keeping references in
    step come before every other watcher. Outside a batch a relay runs
    at write time, before the user's watchers; inside a pass it also runs
    before internal watchers with a precedence below its own.
    """
    return (not watcher._is_ref_relay, watcher.precedence)


def _relay_sources(target):
    """Follow only inputs that can themselves be updated by a relay."""
    for _, watcher in target._param__private.ref_watchers:
        if watcher.what == 'rx':
            for dep in _pm.resolve_ref(watcher.inst):
                owner = dep.owner
                if isinstance(owner, _pm.Parameterized) and dep.name in owner._param__private.refs:
                    yield owner
        elif watcher.inst is not None:
            refs = watcher.inst._param__private.refs
            if refs and not refs.keys().isdisjoint(watcher.parameter_names):
                yield watcher.inst


class _BatchPass:
    """
    One pass of a `batch()` drain: the watcher groups of the objects it
    flushes, run lowest precedence first.

    The ``_sync_refs`` relays keeping references in step run first (see
    `_flush_rank`), repeating as needed until all inputs settle. A watcher
    running in the pass may set parameters on an object of the same pass.
    Those events are folded into that object's groups that
    have not run yet, so its watchers are dispatched once with every
    change rather than once now and again in the next pass. A change only
    a watcher that already ran (or one of lower precedence than the
    running group) listens to is left queued for the next pass.

    A folded event keeps the ``old`` value from the first write pending
    for that watcher. If the parameter ends up back at that
    value, only an explicit trigger notifies ``onlychanged`` watchers.
    """

    def __init__(self, objects):
        self.objects = dict.fromkeys(objects)
        self.groups: dict[t.Any, _WatcherGroup] = {}
        self.heap: list[tuple[t.Any, int, int, t.Any]] = []
        self.depths: dict[int, int] = {}
        self.ran: set[t.Any] = set()
        self.order = count()

    def gather(self, obj, queue: _WatchState, level=None) -> bool:
        """
        Move ``obj``'s queued events into groups that have not run yet,
        returning whether any were left queued for the next pass. ``level``
        is the rank of the running group, if any.
        """
        if level is None and queue.deferred:
            for watcher, events in queue.deferred:
                self._add(obj, watcher, events)
            queue.deferred = None
        if not queue.events:
            return bool(queue.deferred)
        self_ = obj.param
        # Keep both ends of a change, ignoring duplicate events queued
        # by several watchers for the same write.
        event_dict: dict[tuple[str, str], tuple[Event, ...]] = {}
        triggered = set()
        for event in queue.events:
            key = (event.name, event.what)
            if event.type == 'triggered':
                triggered.add(key)
            previous = event_dict.get(key)
            if previous is None:
                event_dict[key] = (event,)
            elif previous[-1] is not event:
                event_dict[key] = (previous[0], event)
        watchers = queue.watchers
        queue.clear_queue()
        for watcher in watchers:
            events = [
                self_._update_event_type(watcher, event, (name, watcher.what) in triggered)
                for name in watcher.parameter_names
                for event in event_dict.get((name, watcher.what), ())
            ]
            if not events:
                continue
            if not self._add(obj, watcher, events, level):
                # A watcher that ran already must not inherit another's
                # pending old value when the same parameter is set again.
                if queue.deferred is None:
                    queue.deferred = []
                queue.deferred.append((watcher, events))
        return bool(queue.deferred)

    def _add(self, obj, watcher: Watcher, events: list[Event], level=None) -> bool:
        key = _watcher_group_key(watcher)
        group = self.groups.get(key)
        if group is not None and watcher.mode != 'args':
            # A same-named kwarg would silently overwrite another
            # owner's; keep this owner's call separate instead.
            if any(group.names.get(event.name, obj) is not obj for event in events):
                key = (key, id(obj))
                group = self.groups.get(key)
        rank = _flush_rank(watcher)
        if key in self.ran or (level is not None and rank < level):
            return False
        if group is None:
            group = self.groups[key] = _WatcherGroup(watcher)
            heapq.heappush(self.heap, (rank, 0, next(self.order), key))
        group.owners[obj] = None
        for event in events:
            self._merge(group, obj, event)
        return True

    @staticmethod
    def _merge(group: _WatcherGroup, obj, event: Event) -> None:
        """Add ``event``, replacing an earlier event of ``obj`` on the same
        parameter while keeping its old value.
        """
        key = (id(obj if event.obj is None else event.obj), event.name, event.what)
        i = group.index.get(key)
        if i is not None:
            previous = group.events[i]
            event_type = 'triggered' if previous.type == 'triggered' else event.type
            group.events[i] = event._replace(old=previous.old, type=event_type)
            group.merged.add(i)
            return
        group.index[key] = len(group.events)
        group.events.append(event)
        if group.watcher.mode != 'args':
            group.names[event.name] = obj

    def _relay_depth(self, target) -> int:
        """Rank competing relays upstream first, without recursing on long chains."""
        stack: list[tuple[t.Any, list[t.Any] | None]] = [(target, None)]
        while stack:
            obj, sources = stack.pop()
            key = id(obj)
            if sources is not None:
                self.depths[key] = 1 + max((self.depths[id(src)] for src in sources), default=0)
            elif key not in self.depths:
                # Mark in progress so a cycle between owners terminates.
                self.depths[key] = 0
                sources = list(_relay_sources(obj))
                stack.append((obj, sources))
                stack.extend((src, None) for src in sources if id(src) not in self.depths)
        return self.depths[id(target)]

    def run(self, current: _Batch | None) -> None:
        errors = []
        if current is not None:
            current.recent = []
        try:
            while self.heap:
                level, depth, order, key = heapq.heappop(self.heap)
                group = self.groups[key]
                if group.watcher._is_ref_relay:
                    # Only walk dependencies when two relays compete. A bind
                    # over a chain should run after its deepest input settles.
                    if not depth and self.heap and self.heap[0][0] == level:
                        depth = self._relay_depth(group.watcher.fn.__self__.self)
                        heapq.heappush(self.heap, (level, depth, order, key))
                        continue
                    # Cycles or rewiring may still require a fresh group.
                    del self.groups[key]
                else:
                    self.ran.add(key)
                owners = list(group.owners)
                try:
                    events = group.events
                    if group.merged and group.watcher.onlychanged:
                        events = [
                            event for i, event in enumerate(events)
                            if i not in group.merged or event.type == 'triggered' or _pm.Parameters._changed(event)
                        ]
                    with ExitStack() as stack:
                        for owner in owners:
                            stack.enter_context(_batch_call_watchers(owner, enable=group.watcher.queued, run=False))
                        if events:
                            owners[0].param._execute_watcher(group.watcher, events)
                except Exception as e:
                    errors.append(e)
                if current is None or not current.recent:
                    continue
                touched, current.recent = current.recent, []
                if not level[0]:
                    # A relay's set reaches followers not written in the
                    # block; pull them into this pass so their watchers see it.
                    self.objects.update(dict.fromkeys(touched))
                for obj in dict.fromkeys(touched):
                    if obj in self.objects and not self.gather(obj, current.touched[obj], level):
                        current.touched.pop(obj, None)
        finally:
            if current is not None:
                current.recent = None
        if errors:
            # Clear the list on the way out: the raised exception's traceback
            # holds this frame, so a list still referencing it would form a
            # cycle keeping the frame and the event values alive until the
            # cyclic garbage collector runs.
            try:
                raise errors[0]
            finally:
                errors.clear()


def _flush_batch(objects):
    """Execute every watcher queued on ``objects``, coalescing the same
    callback registered on more than one of them into a single call.
    Every object's events are gathered before any watcher runs, so one
    raising does not stop the rest; the first exception is re-raised
    once every group has been attempted. See `_BatchPass`.
    """
    flush = _BatchPass(objects)
    for obj, queue in objects.items():
        flush.gather(obj, queue)
    flush.run(_param_batch.get())
