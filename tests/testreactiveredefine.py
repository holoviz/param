import asyncio
import gc
import weakref

import param
import pytest

from param.reactive import bind, rx

from .utils import async_wait_until


class Sink(param.Parameterized):
    value = param.Parameter(allow_refs=True)


def wrapper_watchers(node):
    watchers = node._wrapper.param.watchers.get('object', {})
    return sum(len(group) for group in watchers.values())


def test_redefine_mid_graph_node():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = (mid * 2).rx.pipe(lambda v: v + 0.5)
    assert out.rx.value == 4.5

    assert mid.rx.redefine(b - 3) is mid
    assert out.rx.value == 14.5
    b.rx.value = 11
    assert out.rx.value == 16.5


def test_redefine_stops_watching_old_inputs():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    out.rx.value
    mid.rx.redefine(b)
    out.rx.value
    assert not out._dirty

    a.rx.value = 5
    assert not out._dirty
    assert not mid._dirty


def test_redefine_releases_old_watchers_and_graph():
    a, b = rx(1), rx(10)
    base = wrapper_watchers(a)
    mid = (a + 1).rx.pipe(lambda v: v)
    out = mid * 2
    out.rx.value
    assert wrapper_watchers(a) == base
    assert a._readers

    old = weakref.ref(mid._prev)
    mid.rx.redefine(b)
    gc.collect()
    assert wrapper_watchers(a) == base
    assert old() is None


def test_redefine_keeps_other_reads_of_old_input():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2 + a
    mid.rx.redefine(b)
    assert out.rx.value == 21
    a.rx.value = 2
    assert out.rx.value == 22


def test_redefine_repeatedly():
    a, b, c = rx(1), rx(2), rx(3)
    mid = a + 1
    out = mid * 10
    mid.rx.redefine(b)
    assert out.rx.value == 20
    mid.rx.redefine(c)
    assert out.rx.value == 30
    b.rx.value = 100
    assert out.rx.value == 30
    c.rx.value = 4
    assert out.rx.value == 40


def test_redefine_with_function_inserts_around_current_implementation():
    a = rx(1)
    mid = a + 1
    out = mid * 2
    mid.rx.redefine(lambda old: old.rx.pipe(lambda v: v * 100))
    assert out.rx.value == 400
    a.rx.value = 2
    assert out.rx.value == 600


def test_redefine_with_function_preserves_overrides():
    a, fx = rx(1), rx(3)
    mid = a.rx.pipe(lambda v, fx: v * fx, fx=2)
    mid.rx.overrides['fx'] = fx
    out = mid + 0
    mid.rx.redefine(lambda old: old - 1)
    assert out.rx.value == 2
    fx.rx.value = 5
    assert out.rx.value == 4


def test_redefine_drops_overrides():
    a, b = rx(1), rx(10)
    mid = a.rx.pipe(lambda v, fx: v * fx, fx=2)
    mid.rx.overrides['fx'] = 3
    mid.rx.redefine(b)
    assert mid.rx.value == 10
    with pytest.raises(AttributeError):
        mid.rx.overrides


def test_redefine_with_value_and_reference():
    p = Sink(value=1)
    mid = rx(0) + 1
    out = mid * 2
    mid.rx.redefine(7)
    assert out.rx.value == 14
    mid.rx.redefine(p.param.value)
    assert out.rx.value == 2
    p.value = 4
    assert out.rx.value == 8


def test_redefine_root_node():
    r = rx(3)
    out = r * 10
    r.rx.redefine(lambda old: old + 1)
    assert out.rx.value == 40
    with pytest.raises(AttributeError):
        r.rx.value = 5


def test_redefine_rejects_cycle():
    a = rx(1)
    mid = a + 1
    out = mid * 2
    with pytest.raises(ValueError, match='reads from it'):
        mid.rx.redefine(out)
    assert out.rx.value == 4


def test_redefine_notifies_watch_registered_before():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    seen = []
    out.rx.watch(seen.append)
    mid.rx.redefine(b)
    assert seen == [20]
    b.rx.value = 11
    assert seen == [20, 22]
    a.rx.value = 2
    assert seen == [20, 22]


def test_redefine_notifies_ref_and_bind_consumers():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    sink = Sink(value=out)
    calls = []
    bound = Sink(value=bind(lambda v: calls.append(v) or v, out))
    mid.rx.redefine(b)
    assert sink.value == 20
    assert bound.value == 20
    b.rx.value = 11
    assert sink.value == 22
    assert calls[-1] == 22


def test_redefine_twice_notifies_consumers_of_each_graph():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    seen = []
    out.rx.watch(seen.append)
    sink = Sink(value=out)
    mid.rx.redefine(b)
    mid.rx.redefine(lambda old: -old)
    b.rx.value = 12
    assert seen[-1] == -24
    assert sink.value == -24


def test_redefine_in_batch_notifies_once():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    seen = []
    out.rx.watch(seen.append)
    mid.rx.redefine(b)
    with param.parameterized.batch_call_watchers(b._wrapper):
        b.rx.value = 20
    assert seen == [20, 40]


def test_redefine_dispose_old_inputs():
    x = rx(5)
    y = x + 1
    z = y * 3
    y.rx.redefine(rx(1), dispose=True)
    gc.collect()
    assert z.rx.value == 3
    assert x._disposed


def test_redefine_disposed_node_raises():
    a = rx(1)
    mid = a + 1
    mid.rx.dispose()
    with pytest.raises(RuntimeError):
        mid.rx.redefine(rx(2))


def test_redefine_follows_branches():
    a, b = rx(1), rx(10)
    mid = a + 1
    left, right = mid * 2, mid * 3
    mid.rx.redefine(b)
    assert (left.rx.value, right.rx.value) == (20, 30)
    b.rx.value = 2
    assert (left.rx.value, right.rx.value) == (4, 6)


def test_redefine_attribute_access_on_copy():
    class Obj:
        def __init__(self, v):
            self.v = v

    a, b = rx(Obj(1)), rx(Obj(2))
    mid = a.rx.pipe(lambda o: o)
    out = mid.v + 1
    assert out.rx.value == 2
    mid.rx.redefine(b)
    assert out.rx.value == 3
    b.rx.value = Obj(5)
    assert out.rx.value == 6


async def test_redefine_with_async_expression():
    async def slow(v):
        await asyncio.sleep(0.01)
        return v * 2

    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid + 0
    seen = []
    out.rx.watch(seen.append)
    mid.rx.redefine(b.rx.pipe(slow))
    await async_wait_until(lambda: bool(seen) and seen[-1] == 20)
    b.rx.value = 11
    await async_wait_until(lambda: seen[-1] == 22)


async def test_redefine_async_node_cancels_pending_task():
    async def slow(v):
        await asyncio.sleep(0.05)
        return v * 2

    a, b = rx(1), rx(10)
    mid = a.rx.pipe(slow)
    out = mid + 0
    out.rx.value
    await async_wait_until(lambda: out.rx.value == 2)
    seen = []
    out.rx.watch(seen.append)
    a.rx.value = 3
    assert mid.rx.awaiting
    mid.rx.redefine(b)
    assert not mid.rx.awaiting
    await asyncio.sleep(0.1)
    assert seen == [10]


def _consumer_fixture():
    a, b = rx(1), rx(10)
    base = wrapper_watchers(a)
    mid = a + 1
    out = mid * 2
    out.rx.value
    return a, b, base, mid, out


def test_redefine_releases_old_watchers_of_ref_consumer_watchers():
    a, b, base, mid, out = _consumer_fixture()
    sink = Sink(value=out)
    mid.rx.redefine(b)
    gc.collect()
    assert wrapper_watchers(a) == base
    b.rx.value = 11
    assert sink.value == 22


def test_redefine_releases_old_watchers_of_watch_consumer_watchers():
    a, b, base, mid, out = _consumer_fixture()
    seen = []
    out.rx.watch(seen.append)
    mid.rx.redefine(b)
    gc.collect()
    assert wrapper_watchers(a) == base
    b.rx.value = 11
    assert seen == [20, 22]


def test_redefine_releases_old_watchers_of_bind_watch_consumer_watchers():
    a, b, base, mid, out = _consumer_fixture()
    calls = []
    bind(calls.append, out, watch=True)
    mid.rx.redefine(b)
    gc.collect()
    assert wrapper_watchers(a) == base
    assert calls == [20]
    a.rx.value = 5
    assert calls == [20]
    b.rx.value = 11
    assert calls == [20, 22]


def test_redefine_releases_old_watchers_of_nested_bind_consumer():
    a, b, base, mid, out = _consumer_fixture()
    calls = []
    inner = bind(lambda v: v + 1, out)
    sink = Sink(value=bind(lambda v: calls.append(v) or v, inner))
    mid.rx.redefine(b)
    gc.collect()
    assert wrapper_watchers(a) == base
    n = len(calls)
    a.rx.value = 5
    assert len(calls) == n
    b.rx.value = 11
    assert sink.value == 23


def test_redefine_updates_node_reading_through_bind():
    a, b, base, mid, out = _consumer_fixture()
    other = rx(100).rx.pipe(lambda x, y: x + y, bind(lambda v: v, out))
    assert other.rx.value == 104
    mid.rx.redefine(b)
    assert other.rx.value == 120
    b.rx.value = 11
    assert other.rx.value == 122


def test_redefine_updates_override_referencing_node():
    a, b, base, mid, out = _consumer_fixture()
    other = rx(1).rx.pipe(lambda x, y: x + y, y=0)
    other.rx.overrides['y'] = out
    assert other.rx.value == 5
    mid.rx.redefine(b)
    assert other.rx.value == 21
    b.rx.value = 11
    assert other.rx.value == 23


def test_redefine_unknown_consumer_rewatches_from_on_redefine():
    # Consumers outside param watch the flattened dependencies, so they
    # re-resolve them when told the structure changed.
    a, b, base, mid, out = _consumer_fixture()
    calls = []
    watchers = []

    def watch(node):
        for w in watchers:
            w.inst.param.unwatch(w)
        watchers[:] = [
            dep.owner.param.watch(lambda *events: calls.append(out.rx.value), dep.name)
            for dep in param.parameterized.resolve_ref(out)
        ]

    watch(out)
    out.rx.on_redefine(watch)
    mid.rx.redefine(b)
    calls.clear()
    b.rx.value = 11
    assert 22 in calls
    calls.clear()
    a.rx.value = 7
    assert not calls


class P(param.Parameterized):
    a = param.Integer(1)
    b = param.Integer(10)


def watcher_ids(obj):
    return [
        id(w) for group in obj._param__private.watchers.values()
        for ws in group.values() for w in ws
    ]


def test_redefine_function_rooted_node():
    p = P()
    node = rx(param.depends(p.param.a)(lambda a: a * 2))
    out = node + 1
    seen = []
    out.rx.watch(seen.append)
    node.rx.redefine(rx(param.depends(p.param.b)(lambda b: b * 3)))
    assert out.rx.value == 31
    p.a = 5
    assert out.rx.value == 31
    p.b = 2
    assert seen == [31, 7]


def test_redefine_read_in_batch_notifies_once_at_end():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    seen, structure = [], []
    out.rx.watch(seen.append)
    out.rx.on_redefine(structure.append)
    with param.batch():
        mid.rx.redefine(b)
        assert out.rx.value == 20
        assert seen == []
        assert structure == []
    assert seen == [20]
    assert structure == [out]


def test_redefine_equal_value_fires_nothing():
    a, b = rx(1), rx(2)
    mid = a + 1
    out = mid * 2
    assert out.rx.value == 4
    generation = out.rx.generation
    mid_generation = mid.rx.generation
    seen = []
    out.rx.watch(seen.append)
    mid.rx.redefine(b)
    assert out.rx.value == 4
    assert seen == []
    assert out.rx.generation == generation
    assert mid.rx.generation == mid_generation


def test_redefine_recovers_from_propagated_error():
    a, b = rx(0, error_mode='propagate'), rx(4)
    mid = a.rx.pipe(lambda v: 1 / v)
    out = mid * 2
    assert isinstance(out.rx.value, param.reactive.ReactiveError)
    mid.rx.redefine(b.rx.pipe(lambda v: 1 / v))
    assert out.rx.value == 0.5
    assert mid.rx.error is None


def test_redefine_keeps_meta_label_and_error_mode():
    a, b = rx(1), rx(10)
    mid = a.rx.pipe(lambda v: v)
    mid._error_mode = 'propagate'
    mid.rx.label = 'mid'
    mid.rx.meta['k'] = 'v'
    mid.rx.redefine(b)
    assert mid.rx.meta == {'k': 'v'}
    assert mid.rx.label == 'mid'
    assert mid._error_mode == 'propagate'


def test_redefine_rejects_cycle_through_allow_refs():
    a = rx(1)
    mid = a + 1
    sink = Sink(value=mid * 2)
    via = rx(sink.param.value) + 1
    with pytest.raises(ValueError, match='reads from it'):
        mid.rx.redefine(via)
    assert via.rx.value == 5


def test_redefine_rejects_cycle_through_bind_argument():
    a = rx(1)
    mid = a + 1
    via = rx(0).rx.pipe(lambda x, y: x + y, bind(lambda v: v, mid * 2))
    with pytest.raises(ValueError, match='reads from it'):
        mid.rx.redefine(via)
    via_fn = rx(bind(lambda v: v, mid))
    with pytest.raises(ValueError, match='reads from it'):
        mid.rx.redefine(via_fn)


def test_redefine_leaves_no_watchers_on_old_inputs():
    a, b = rx(1), rx(10)
    p = P()
    base_a, base_p = wrapper_watchers(a), len(watcher_ids(p))
    mid = (a + p.param.a).rx.pipe(lambda v: v)
    out = mid * 2
    out.rx.watch(lambda v: None)
    Sink(value=out)
    bind(lambda v: None, out, watch=True)
    assert wrapper_watchers(a) == base_a
    assert a._subscribers
    mid.rx.redefine(b)
    # The old graph's own nodes unwatch once collected.
    gc.collect()
    assert wrapper_watchers(a) == base_a
    assert not a._subscribers
    assert len(watcher_ids(p)) == base_p


def test_redefine_consumers_update_without_rebuild():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    sink = Sink(value=out)
    calls, deps = [], []
    bind(calls.append, out, watch=True)

    param.depends(out, watch=True)(deps.append)
    refs = list(sink._param__private.refs)
    mid.rx.redefine(b)
    assert list(sink._param__private.refs) == refs
    assert sink.value == 20
    assert calls == [20]
    assert deps == [20]
    b.rx.value = 11
    assert (sink.value, calls[-1], deps[-1]) == (22, 22, 22)
    a.rx.value = 7
    assert (sink.value, calls[-1], deps[-1]) == (22, 22, 22)


def test_redefine_on_redefine_fires_once():
    a, b = rx(1), rx(10)
    mid = a + 1
    left, right = mid * 2, mid * 3
    out = left + right
    calls = []
    out.rx.on_redefine(calls.append)
    mid.rx.redefine(b)
    assert calls == [out]


def test_redefine_dependencies_reflect_new_graph():
    p = P()
    mid = p.param.a.rx() + 1
    out = mid * 2
    assert out.rx.dependencies == (p.param.a,)
    mid.rx.redefine(p.param.b.rx())
    assert out.rx.dependencies == (p.param.b,)
    assert param.parameterized.resolve_ref(out) == [p.param.b, out._override_channel.param.value]


def test_redefine_override_reference_follows_new_definition():
    a, b = rx(1), rx(10)
    ref = a + 1
    expr = rx(100) + rx(0)
    expr.rx.overrides[1] = ref
    calls = []
    expr.rx.watch(calls.append)
    ref.rx.redefine(b + 1)
    assert expr.rx.value == 111
    b.rx.value = 20
    assert calls[-1] == 121
    a.rx.value = 5
    assert expr.rx.value == 121


def test_on_redefine_fires_for_node_and_downstream():
    p = P()
    root = p.param.a.rx()
    child = root + 1
    grandchild = child * 2
    calls = []
    root.rx.on_redefine(calls.append)
    grandchild.rx.on_redefine(calls.append)
    root.rx.redefine(p.param.b.rx())
    assert sorted(map(id, calls)) == sorted([id(root), id(grandchild)])
    calls.clear()
    child.rx.redefine(p.param.b.rx() + 1)
    assert calls == [grandchild]


def test_on_redefine_not_on_value_change():
    p = P()
    expr = p.param.a.rx() + 1
    calls = []
    expr.rx.on_redefine(calls.append)
    p.a = 5
    assert expr.rx.value == 6
    assert calls == []


def test_on_redefine_once_per_batch():
    p = P()
    root = p.param.a.rx()
    expr = root + p.param.b.rx()
    calls = []
    expr.rx.on_redefine(calls.append)
    with param.batch():
        root.rx.redefine(p.param.b.rx())
        root.rx.redefine(p.param.a.rx())
        assert calls == []
    assert calls == [expr]


def test_on_redefine_unregister():
    p = P()
    expr = p.param.a.rx() + 1
    calls = []
    handle = expr.rx.on_redefine(calls.append)
    expr.rx.redefine(p.param.b.rx() + 1)
    handle.unregister()
    handle.unregister()
    expr.rx.redefine(p.param.b.rx() + 1)
    assert calls == [expr]


def test_on_redefine_bound_method_held_weakly():
    p = P()
    expr = p.param.a.rx() + 1
    calls = []

    class Listener:
        def cb(self, node):
            calls.append(node)

    listener = Listener()
    expr.rx.on_redefine(listener.cb)
    expr.rx.redefine(p.param.b.rx() + 1)
    assert calls == [expr]
    del listener
    gc.collect()
    expr.rx.redefine(p.param.b.rx() + 1)
    assert calls == [expr]
    assert not expr._redefine_handles


def test_on_redefine_plain_function_held_strongly():
    p = P()
    expr = p.param.a.rx() + 1
    calls = []

    def make():
        def cb(node):
            calls.append(node)
        return cb

    expr.rx.on_redefine(make())
    gc.collect()
    expr.rx.redefine(p.param.b.rx() + 1)
    assert calls == [expr]


class NestedSink(param.Parameterized):
    value = param.Parameter(allow_refs=True, nested_refs=True)


class Source(param.Parameterized):
    value = param.Integer(0)


def test_redefine_in_batch_relays_before_source_watchers():
    a, b = Source(value=1), Source(value=2)
    node = a.param.value.rx() + 0
    sink = Sink(value=node)
    seen, sink_calls = [], []
    b.param.watch(lambda e: seen.append(sink.value), 'value')
    sink.param.watch(lambda e: sink_calls.append(e.new), 'value')
    with param.batch():
        node.rx.redefine(b.param.value.rx() + 0)
        b.value = 8
    assert seen == [8]
    assert sink.value == 8
    assert sink_calls == [8]


def test_redefine_in_batch_without_write_notifies_consumer_once():
    a, b = Source(value=1), Source(value=2)
    node = a.param.value.rx() + 0
    sink = Sink(value=node)
    calls = []
    sink.param.watch(lambda e: calls.append(e.new), 'value')
    with param.batch():
        node.rx.redefine(b.param.value.rx() + 0)
    assert calls == [2]


def test_redefine_without_write_notifies_consumer_once():
    a, b = Source(value=1), Source(value=2)
    node = a.param.value.rx() + 0
    sink = Sink(value=node)
    calls = []
    sink.param.watch(lambda e: calls.append(e.new), 'value')
    node.rx.redefine(b.param.value.rx() + 0)
    assert calls == [2]


def test_redefine_to_equal_value_leaves_consumer_silent():
    a, b = Source(value=1), Source(value=1)
    node = a.param.value.rx() + 0
    sink = Sink(value=node)
    calls = []
    sink.param.watch(lambda e: calls.append(e.new), 'value')
    node.rx.redefine(b.param.value.rx() + 0)
    assert calls == []
    b.value = 3
    assert calls == [3]


def test_redefine_releases_ref_watcher_on_old_source():
    a, b = Source(value=1), Source(value=2)
    node = a.param.value.rx() + 0
    sink = Sink(value=node)
    old = node._prev
    (_, watcher), = sink._param__private.ref_watchers
    assert watcher.inst is node and old._subscribers
    node.rx.redefine(b.param.value.rx() + 0)
    assert not old._subscribers
    assert node._subscribers[id(watcher)] is watcher
    a.value = 5
    assert sink.value == 2
    b.value = 7
    assert sink.value == 7


def test_redefine_ref_consumer_is_garbage_collected():
    a, b = Source(value=1), Source(value=2)
    node = a.param.value.rx() + 0
    sink = Sink(value=node)
    node.rx.redefine(b.param.value.rx() + 0)
    assert node._subscribers
    ref = weakref.ref(sink)
    sink.value = 0
    del sink
    gc.collect()
    assert ref() is None
    node.rx.redefine(rx(3))
    assert not node._subscribers


def test_redefine_keeps_ref_watchers_of_unchanged_owners():
    a, b, c = Source(value=1), Source(value=2), Source(value=3)
    node = a.param.value.rx() + 0
    sink = NestedSink(value=[node, c.param.value])
    before = list(c.param.watchers['value']['value'])
    node.rx.redefine(b.param.value.rx() + 0)
    assert c.param.watchers['value']['value'] == before
    assert sink.value == [2, 3]



def _owners(roots):
    return [p.owner for r in roots for p in r.rx.dependencies]


def _ref_watcher_lists(owners):
    out = []
    for owner in owners:
        per = {}
        for name, whats in owner._param__private.watchers.items():
            for what, watchers in whats.items():
                fields = [
                    (getattr(w.fn, '__qualname__', None), w.mode, w.parameter_names, w.what,
                     w.onlychanged, w.queued, w.precedence, type(w.inst), w.cls)
                    for w in watchers
                ]
                if fields:
                    per[(name, what)] = fields
        out.append(per)
    return out


@pytest.mark.parametrize('n_sinks', [1, 3])
def test_redefine_ref_watchers_match_fresh_sink(n_sinks):
    old_roots = [rx(i) for i in range(4)]
    new_roots = [rx(i) for i in range(4, 8)]
    node = old_roots[0] + old_roots[1] + old_roots[2] + old_roots[3]
    sinks = [Sink(value=node) for _ in range(n_sinks)]
    old = list(node._subscribers.values())
    assert len(old) == n_sinks
    assert all(root._subscribers for root in old_roots)
    node.rx.redefine(new_roots[0] + new_roots[1] + new_roots[2] + new_roots[3])
    rewired = _ref_watcher_lists(_owners(new_roots))

    fresh_roots = [rx(i) for i in range(4, 8)]
    fresh_node = rx(0) + 0
    fresh_node.rx.redefine(fresh_roots[0] + fresh_roots[1] + fresh_roots[2] + fresh_roots[3])
    for _ in range(n_sinks):
        Sink(value=fresh_node)
    assert rewired
    assert rewired == _ref_watcher_lists(_owners(fresh_roots))
    assert all(node._subscribers[id(w)] is w for w in old)
    assert not any(root._subscribers for root in old_roots)
    assert all(s.value == 22 for s in sinks)


def test_redefine_then_unwatch_removes_rewired_watchers():
    a, b, base, mid, out = _consumer_fixture()
    base_b = wrapper_watchers(b)
    seen = []
    watchers = out.rx.watch(seen.append)
    mid.rx.redefine(b)
    assert wrapper_watchers(b) == base_b
    assert b._subscribers
    out.rx.unwatch(watchers)
    assert not out._subscribers and not b._subscribers
    gc.collect()
    b.rx.value = 11
    a.rx.value = 5
    assert seen == [20]
    assert wrapper_watchers(a) == base
    # Only the graph's own invalidation watchers remain on the new input.
    assert all(
        isinstance(w.fn, param.parameterized._WeakInvalidator)
        for w in b._wrapper.param.watchers['object']['value']
    )


def test_redefine_bind_watch_follows_new_source():
    a, b, base, mid, out = _consumer_fixture()
    calls = []
    bind(calls.append, out, watch=True)
    mid.rx.redefine(b)
    a.rx.value = 3
    b.rx.value = 7
    assert calls == [20, 14]


def test_redefine_depends_method_follows_new_source():
    a, b, base, mid, out = _consumer_fixture()

    class C(param.Parameterized):
        calls = param.List()

        @param.depends(out, watch=True)
        def record(self):
            self.calls.append(out.rx.value)

    c = C()
    mid.rx.redefine(b)
    assert c.calls == [20]
    a.rx.value = 3
    assert c.calls == [20]
    b.rx.value = 7
    assert c.calls == [20, 14]


def test_redefine_and_write_in_batch_calls_consumers_once():
    a, b, base, mid, out = _consumer_fixture()
    seen, calls, deps = [], [], []
    out.rx.watch(seen.append)
    bind(calls.append, out, watch=True)
    param.depends(out, watch=True)(deps.append)
    sink = Sink(value=out)
    with param.batch():
        mid.rx.redefine(b)
        b.rx.value = 30
    assert seen == calls == deps == [60]
    assert sink.value == 60


def test_redefine_consumers_are_garbage_collected():
    a, b, base, mid, out = _consumer_fixture()

    class C(param.Parameterized):
        @param.depends(out, watch=True)
        def record(self):
            pass

    c = C()
    ref = weakref.ref(c)
    mid.rx.redefine(b)
    del c
    gc.collect()
    # Active subscriptions retain inline methods as well as functions.
    assert ref() is not None
    next(iter(out._subscribers.values())).remove()
    gc.collect()
    assert ref() is None
    calls = []
    bind(calls.append, out, watch=True)
    mid.rx.redefine(rx(3))
    assert not b._subscribers
    gc.collect()
    mid.rx.redefine(a)
    assert calls == [6, 2]


def test_redefine_rx_of_bind_follows_new_source():
    a, b = rx(1), rx(10)
    mid = a + 1
    outer = rx(bind(lambda v: v * 2, mid))
    assert outer.rx.value == 4
    mid.rx.redefine(b)
    assert outer.rx.value == 20
    a.rx.value = 5
    assert outer.rx.value == 20
    b.rx.value = 11
    assert outer.rx.value == 22


def test_redefine_rx_of_bind_downstream_updates_once():
    a, b = rx(1), rx(10)
    mid = a + 1
    outer = rx(bind(lambda v: v * 2, mid)) + 1
    seen = []
    outer.rx.watch(seen.append)
    mid.rx.redefine(b)
    assert seen == [21]
    a.rx.value = 5
    assert seen == [21]
    b.rx.value = 11
    assert seen == [21, 23]


def test_redefine_rx_of_nested_bind():
    a, b = rx(1), rx(10)
    mid = a + 1
    outer = rx(bind(lambda v: v + 1, bind(lambda v: v * 2, mid)))
    assert outer.rx.value == 5
    mid.rx.redefine(b)
    assert outer.rx.value == 21
    b.rx.value = 11
    assert outer.rx.value == 23


def test_redefine_rx_of_bind_is_collected():
    a, b = rx(1), rx(10)
    mid = a + 1
    outer = rx(bind(lambda v: v * 2, mid))
    outer.rx.value
    ref = weakref.ref(outer)
    del outer
    gc.collect()
    assert ref() is None
    assert not mid._bind_readers
    mid.rx.redefine(b)
    assert mid.rx.value == 10


# Reference specs on methods, without any redefine

def test_depends_method_indirect_reference_spec_watched():
    class P(param.Parameterized):
        a = param.Integer(default=1)

    p = P()
    expr = p.param.a.rx() + 1

    class Q(param.Parameterized):
        seen = param.List(default=[])

        @param.depends(expr)
        def compute(self):
            return expr.rx.value

        @param.depends('compute', watch=True)
        def report(self):
            self.seen.append(self.compute())

    q = Q()
    p.a = 4
    assert q.seen == [5]


def test_depends_async_method_reference_spec_awaited_in_order():
    class P(param.Parameterized):
        a = param.Integer(default=1)
        x = param.Integer(default=0)

    p = P()
    expr = p.param.a.rx() + 1

    class Q(param.Parameterized):
        seen = param.List(default=[])

        @param.depends(expr, p.param.x, watch=True)
        async def method(self):
            self.seen.append((expr.rx.value, p.x))

    async def run():
        q = Q()
        p.a = 4
        await asyncio.sleep(0.01)
        p.x = 5
        await asyncio.sleep(0.01)
        return q

    q = asyncio.run(run())
    assert q.seen == [(5, 0), (5, 5)]


def test_depends_method_reference_spec_runs_before_user_watcher():
    class P(param.Parameterized):
        a = param.Integer(default=1)

    p = P()
    expr = p.param.a.rx() + 1
    order = []
    p.param.watch(lambda e: order.append('user'), ['a'])

    class Q(param.Parameterized):
        @param.depends(expr, watch=True)
        def method(self):
            order.append('method')

    q = Q()
    p.a = 4
    assert order == ['method', 'user']
    del q


def test_depends_method_not_called_without_self():
    class P(param.Parameterized):
        a = param.Integer(default=1)

    p = P()
    expr = p.param.a.rx() + 1
    selves = []

    class Q(param.Parameterized):
        @param.depends(expr, p.param.a, watch=True)
        def method(self, *args):
            selves.append(self)

    q = Q()
    p.a = 2
    assert selves == [q]


def test_rx_unwatch_falsey_owner():
    class P(param.Parameterized):
        a = param.Integer(default=1)

        def __bool__(self):
            return False

    p = P()
    x = p.param.a.rx() + 1
    calls = []
    ws = x.rx.watch(calls.append)
    x.rx.unwatch(ws)
    p.a = 5
    assert calls == []


# Redefine regressions

class _PAB(param.Parameterized):
    a = param.Integer(default=1)
    b = param.Integer(default=2)


def test_redefine_rejects_cycle_through_parameter_refs():
    x = rx(1) + 1
    s = Sink(value=x)
    t = Sink(value=s.param.value)
    with pytest.raises(ValueError):
        x.rx.redefine(rx(t.param.value) + 1)
    assert s.value == 2 and t.value == 2
    assert x.rx.value == 2


def test_redefine_rejects_cycle_through_override():
    x = rx(1) + 1
    via = rx(10) + 1
    via.rx.overrides[1] = bind(lambda v: v, x)
    with pytest.raises(ValueError):
        x.rx.redefine(via)
    assert x.rx.value == 2


def test_redefine_dispose_keeps_replacement_inputs():
    x = rx(5)
    y = x + 1
    y.rx.redefine(bind(lambda v: v * 2, x), dispose=True)
    assert y.rx.value == 10
    x.rx.value = 6
    assert y.rx.value == 12


def test_redefine_in_batch_sends_no_synthetic_events():
    p = _PAB()
    x = rx(5)
    s = Sink(value=x)
    events = []
    p.param.watch(lambda *es: events.extend((e.name, e.old, e.new) for e in es), ['a', 'b'])
    with param.batch():
        x.rx.redefine(p.param.a.rx() + 1)
        p.b = 22
    assert events == [('b', 2, 22)]
    assert s.value == 2


def test_redefine_relays_class_owner_refs():
    class P(param.Parameterized):
        a = param.Integer(default=1)

    x = rx(5)
    s = Sink(value=x)
    with param.batch():
        x.rx.redefine(P.param.a.rx() + 1)
    assert s.value == 2


def test_redefine_skips_sink_whose_ref_was_replaced():
    p = _PAB()
    x = rx(1)
    s = Sink(value=x)
    calls = []
    s.value = bind(lambda v: calls.append(v) or len(calls), p.param.b)
    assert calls == [2]
    x.rx.redefine(rx(10))
    assert calls == [2]
    assert s.value == 1


def test_redefine_slice_ref_with_nested_refs():
    class NSink(param.Parameterized):
        value = param.Parameter(allow_refs=True, nested_refs=True)

    a, b = rx(1), rx(10)
    node = a + 1
    s = NSink(value=slice(node, 20))
    assert s.value == slice(2, 20)
    node.rx.redefine(b)
    assert s.value == slice(10, 20)
    b.rx.value = 11
    assert s.value == slice(11, 20)


def test_redefine_watch_stops_reading_retired_source():
    class D(param.Parameterized):
        n = param.Dynamic(default=1)

    retired = []

    def source():
        if retired:
            raise RuntimeError('retired source evaluated')
        return 1

    d = D(n=source)
    x = d.param.n.rx() + 1
    seen = []
    x.rx.watch(seen.append)
    y = rx(10)
    x.rx.redefine(y)
    assert seen == [10]
    retired.append(True)
    y.rx.value = 12
    assert seen == [10, 12]


def test_redefine_batch_keeps_first_snapshot():
    x = rx(2)
    out = x + 0
    seen = []
    out.rx.watch(seen.append)
    with param.batch():
        x.rx.redefine(10)
        out.rx.value
        x.rx.redefine(10)
    assert seen == [10]


def test_redefine_batch_async_callbacks_once():
    x = rx(2)
    y = rx(10)
    seen = []

    @param.depends(x, watch=True)
    async def cb(v):
        seen.append(v)

    async def run():
        with param.batch():
            x.rx.redefine(y)
            y.rx.value = 12
        await asyncio.sleep(0.02)

    asyncio.run(run())
    assert seen == [12]


def test_redefine_defers_on_redefine_to_worker_batch_owner():
    import contextvars
    import threading
    x = rx(1)
    out = x + 1
    threads = []
    out.rx.on_redefine(lambda node: threads.append(threading.current_thread().name))

    def work():
        x.rx.redefine(rx(5))

    with param.batch():
        ctx = contextvars.copy_context()
        th = threading.Thread(target=ctx.run, args=(work,), name='worker')
        th.start()
        th.join()
        assert threads == ['worker']


def test_redefine_releases_previous_value_on_mirror():
    class Obj:
        pass

    a = rx(Obj())
    out = a.rx.pipe(lambda o: 1)
    assert out.rx.value == 1
    old = weakref.ref(a.rx.value)
    a.rx.redefine(rx(Obj()))
    assert out.rx.value == 1
    gc.collect()
    assert old() is None


def test_redefine_callback_error_finishes_rewiring():
    p = _PAB(b=5)
    x = p.param.a.rx() + 1
    first, second = Sink(value=x), Sink(value=x)
    seen = []
    x.rx.watch(seen.append)

    def boom(event):
        raise RuntimeError('boom')
    w = first.param.watch(boom, 'value')
    with pytest.raises(RuntimeError):
        x.rx.redefine(p.param.b.rx())
    first.param.unwatch(w)
    assert (x.rx.value, first.value, second.value) == (5, 5, 5)
    assert seen == [5]
    p.b = 15
    assert (first.value, second.value) == (15, 15)
    assert seen == [5, 15]
    p.a = 7
    assert seen == [5, 15]


def test_redefine_removed_watchers_stay_removed():
    x = rx(1)
    calls = []
    for w in x.rx.watch(calls.append):
        w.remove()
    y = rx(10)
    x.rx.redefine(y)
    y.rx.value = 8
    assert calls == []


def test_redefine_many_watch_consumers_keep_their_own_watchers():
    a, b = rx(1), rx(2)
    x = a + b
    kept_calls, removed_calls = [], []
    kept = x.rx.watch(kept_calls.append)
    removed = x.rx.watch(removed_calls.append)
    # Removing one of a consumer's watchers ends that consumer only.
    removed[0].remove()
    c, d = rx(10), rx(20)
    x.rx.redefine(c + d)
    assert kept_calls == [30]
    assert removed_calls == []
    assert list(x._subscribers.values()) == kept
    d.rx.value = 21
    assert kept_calls == [30, 31]
    assert removed_calls == []


def test_redefine_callback_skip_is_consumed():
    x = rx(1)
    seen = []

    @param.depends(x, watch=True)
    def cb(v):
        if v == 10:
            raise param.Skip
        seen.append(v)

    x.rx.redefine(10)
    x.rx.redefine(11)
    assert seen == [11]


def test_redefine_updates_bind_dependencies():
    p = _PAB()
    x = p.param.a.rx() + 1
    f = bind(lambda v: v * 10, x)
    assert p.param.a in f.rx.dependencies
    x.rx.redefine(p.param.b.rx())
    deps = f.rx.dependencies
    assert p.param.b in deps and p.param.a not in deps
    assert f() == 20


def test_on_redefine_raising_listener_does_not_starve_others():
    x = rx(1)
    out = x + 1
    calls = []

    def boom(node):
        raise ValueError('boom')

    x.rx.on_redefine(boom)
    x.rx.on_redefine(lambda node: calls.append('x'))
    out.rx.on_redefine(lambda node: calls.append('out'))
    with pytest.raises(ValueError, match='boom'):
        x.rx.redefine(rx(5))
    assert sorted(calls) == ['out', 'x']


def test_redefine_async_method_without_executor_raises_runtime_error(monkeypatch):
    p = _PAB()
    x = p.param.a.rx() + 1

    @param.depends(x, watch=True)
    async def cb(v):
        pass

    monkeypatch.setattr(param.parameterized, 'async_executor', None)
    with pytest.raises(RuntimeError, match='asynchronous executor'):
        p.a = 3


def test_redefine_watcher_remove_after_replacement():
    x = rx(5)
    seen = []
    ws = x.rx.watch(seen.append)
    stale = list(ws)
    y = rx(10)
    x.rx.redefine(y)
    assert seen == [10]
    for w in stale:
        w.remove()
    y.rx.value = 12
    assert seen == [10]


def test_redefine_watch_returns_live_watchers():
    x = rx(5)
    seen = []
    ws = x.rx.watch(seen.append)
    y = rx(10)
    x.rx.redefine(y)
    for w in list(ws):
        w.remove()
    y.rx.value = 12
    assert seen == [10]


def test_redefine_round_trip_with_intermediate_read_is_silent():
    x = rx(2)
    out = x + 0
    out.rx.value
    seen_rx, seen_bind, seen_depends = [], [], []
    out.rx.watch(seen_rx.append)
    bind(seen_bind.append, out, watch=True)

    @param.depends(out, watch=True)
    def cb(v):
        seen_depends.append(v)

    with param.batch():
        x.rx.redefine(10)
        assert out.rx.value == 10
        x.rx.redefine(2)
    assert out.rx.value == 2
    assert seen_rx == seen_bind == seen_depends == []


def test_depends_method_reference_with_inherited_class_parameter():
    p = _PAB()
    expr = p.param.a.rx() + 1
    calls = []

    class Q(_PAB):
        @param.depends(expr, _PAB.param.b, watch=True)
        def method(self, *args):
            calls.append(self.b)

    q = Q()
    q.b = 5
    assert calls == [5]


def test_depends_method_reference_and_parameter_via_methods_call_once():
    p = _PAB()
    expr = p.param.a.rx() + 1
    calls = []

    class R(param.Parameterized):
        @param.depends(expr)
        def compute(self):
            return expr.rx.value

        @param.depends(p.param.a)
        def compute2(self):
            return p.a

        @param.depends('compute', 'compute2', watch=True)
        def report(self):
            calls.append(p.a)

    r = R()
    p.a = 7
    assert calls == [7]
    expr.rx.redefine(p.param.b.rx())
    calls.clear()
    p.a = 8
    assert calls == [8]
    p.b = 3
    assert calls == [8, 8]
    names = {d.name for d in r.param.method_dependencies('compute')}
    assert 'b' in names and 'a' not in names


def test_redefine_rejects_cycle_through_decorated_method():
    p = _PAB()
    x = p.param.a.rx() + 1

    class Q(param.Parameterized):
        @param.depends(x)
        def m(self):
            return x.rx.value + 1

    q = Q()
    with pytest.raises(ValueError, match='reads from it'):
        x.rx.redefine(q.m)
    assert x.rx.value == 2


def test_redefine_dispose_protects_decorated_method_inputs():
    x = rx(5)
    y = x + 1

    class Q(param.Parameterized):
        @param.depends(x)
        def m(self):
            return x.rx.value * 2

    q = Q()
    y.rx.redefine(q.m, dispose=True)
    assert y.rx.value == 10
    x.rx.value = 6
    assert y.rx.value == 12


def test_redefine_drops_bind_edges_of_detached_reader():
    p = _PAB()
    x = p.param.a.rx() + 1
    y = rx(bind(lambda v: v * 2, x))
    q = rx(7)
    assert (x.rx.value, y.rx.value) == (2, 4)
    y.rx.redefine(q)
    x.rx.redefine(y)
    assert x.rx.value == 7
    assert p.param.a not in x.rx.dependencies
    q.rx.value = 8
    assert x.rx.value == 8


@pytest.mark.parametrize('key', [0, 1])
def test_redefine_while_masked_then_unmask_follows_new_input(key):
    a = rx(5)
    mid = a + 0
    out = mid + 5 if key == 0 else rx(5) + mid
    assert out.rx.value == 10
    seen = []
    out.rx.watch(seen.append)
    out.rx.overrides[key] = 100
    y = rx(10)
    mid.rx.redefine(y)
    del out.rx.overrides[key]
    assert out.rx.value == 15
    y.rx.value = 20
    assert out.rx.value == 25
    assert seen[-1] == 25


def test_redefine_reaches_bind_in_pipe_and_override():
    p = _PAB(a=1, b=10)
    x = p.param.a.rx() + 1
    piped = rx(5).rx.pipe(bind(lambda v, u: v + u, x))
    over = rx(0) + 1
    over.rx.overrides[0] = bind(lambda v: v, x)
    assert (piped.rx.value, over.rx.value) == (7, 3)
    x.rx.redefine(p.param.b.rx())
    assert (piped.rx.value, over.rx.value) == (15, 11)
    assert p.param.a not in piped.rx.dependencies
    p.b = 14
    assert (piped.rx.value, over.rx.value) == (19, 15)
    p.a = 3
    assert (piped.rx.value, over.rx.value) == (19, 15)


def test_redefine_in_batch_relays_once_with_write_to_new_input():
    p = _PAB()
    x = rx(5)
    calls = []
    sink = Sink(value=bind(lambda v: calls.append(v) or len(calls), x))
    with param.batch():
        x.rx.redefine(p.param.a.rx() + 1)
        p.a = 3
    assert calls == [5, 4]
    assert sink.value == 2


def test_redefine_in_batch_skips_relay_for_replaced_reference():
    p = _PAB()
    x = rx(5)
    first, second = [], []
    sink = Sink(value=bind(lambda v: first.append(v) or v, x))
    with param.batch():
        x.rx.redefine(p.param.a.rx() + 1)
        sink.value = bind(lambda v: second.append(v) or v * 10, x)
    assert first == [5]
    assert second == [2]
    assert sink.value == 20


def test_redefine_stops_reading_retired_dynamic_input():
    state = {'retired': False}

    def produce():
        if state['retired']:
            raise RuntimeError('retired read')
        return 1

    class D(param.Parameterized):
        v = param.Dynamic(default=produce)

    d = D()
    x = d.param.v.rx() + 1
    seen = []

    @param.depends(x, watch=True)
    def cb(v):
        seen.append(v)

    nested = bind(lambda v: v, bind(lambda v: v + 1, x))
    bind(lambda v: seen.append(('nested', v)), nested, watch=True)
    sink = Sink(value=bind(lambda v: v * 2, x))
    y = rx(10)
    x.rx.redefine(y)
    state['retired'] = True
    y.rx.value = 11
    assert seen[-2:] == [11, ('nested', 12)]
    assert sink.value == 22
    assert nested() == 12


def test_redefine_fan_in_shares_one_dispatch_with_writes():
    p = _PAB()
    node = p.param.a.rx() + 10
    left, right = node + 1, node * 2
    seen = []
    bind(lambda x, y: seen.append((x, y)), left, right, watch=True)
    node.rx.redefine(p.param.b.rx())
    assert seen == [(3, 4)]
    with param.batch():
        p.b = 3
        assert (left.rx.value, right.rx.value) == (4, 6)
        assert seen == [(3, 4)]
    assert seen == [(3, 4), (4, 6)]


def test_redefine_inline_watch_survives_and_relays_before_source_watcher():
    p = _PAB()
    node = p.param.a.rx()
    sink = Sink(value=node * 2)
    values, relayed = [], []
    (node + 1).rx.watch(values.append)
    p.param.watch(lambda e: relayed.append(sink.value), 'b')
    node.rx.redefine(p.param.b)
    gc.collect()
    p.b = 5
    assert values == [3, 6]
    assert relayed == [10]


def test_redefine_with_event_reset_and_discard():
    class Button(param.Parameterized):
        click = param.Event()

    button = Button()
    node = rx(False)
    values = []
    node.rx.watch(values.append, onlychanged=False)
    node.rx.redefine(button.param.click)
    assert values == []
    button.click = True
    assert button.click is False
    assert values == [True]
    with param.parameterized.discard_events(button):
        button.click = True
    assert values == [True]
    button.param.trigger('click')
    assert values == [True, True]


def test_redefine_local_batch_does_not_defer_another_owner():
    p, q = _PAB(), _PAB()
    node = p.param.a.rx()
    seen = []
    node.rx.watch(seen.append)
    node.rx.redefine(p.param.b)
    q.param.watch(lambda e: seen.append('other'), 'a')
    with param.parameterized.batch_call_watchers(p):
        p.b = 3
        q.a = 2
        p.b = 4
        assert seen == [2, 'other']
    assert seen == [2, 'other', 4]


def test_redefine_inside_callback_follows_latest_definition():
    node, first, second = rx(1), rx(2), rx(3)
    seen = []

    def switch(value):
        seen.append(value)
        if value == 2:
            node.rx.redefine(second)

    node.rx.watch(switch)
    node.rx.redefine(first)
    first.rx.value = 4
    second.rx.value = 5
    assert seen == [2, 3, 5]


def test_redefine_skip_waits_for_a_value():
    def positive(value):
        if value < 0:
            raise param.Skip
        return value

    node, source = rx(1), rx(-1)
    sink = Sink(value=node)
    seen = []
    node.rx.watch(seen.append)
    node.rx.redefine(source.rx.pipe(positive))
    assert sink.value == 1 and not seen
    source.rx.value = 2
    assert sink.value == 2 and seen == [2]


async def test_redefine_updating_follows_new_async_input():
    ready = asyncio.Event()

    async def wait(value):
        await ready.wait()
        return value

    node = rx(1)
    out = node + 1
    updating = out.rx.updating()
    seen = []
    out.rx.watch(seen.append)
    node.rx.redefine(rx(10).rx.pipe(wait))
    assert updating.rx.value and not seen
    ready.set()
    await async_wait_until(lambda: seen == [11])
    assert not updating.rx.value


def test_redefine_masked_input_updates_cached_dependencies():
    p = _PAB()
    node = p.param.a.rx()
    out = node + 1
    out.rx.overrides[0] = 100
    assert out.rx.dependencies == (p.param.a,)
    node.rx.redefine(p.param.b)
    assert out.rx.dependencies == (p.param.b,)
    assert out.rx.value == 101
    del out.rx.overrides[0]
    assert out.rx.value == 3


def test_redefine_dispose_keeps_another_subscriber():
    source = rx(1)
    node = source + 1
    sink = Sink(value=source)
    node.rx.redefine(5, dispose=True)
    source.rx.value = 7
    assert sink.value == 7


def test_redefine_class_parameter_with_allow_refs():
    node = rx(1)
    node.rx.redefine(Sink.param.value)
    assert node.rx.value is None


async def test_redefine_equal_async_value_is_silent():
    async def identity(value):
        return value

    node = rx(1)
    source = rx(1)
    seen = []
    assert node.rx.value == 1
    node.rx.watch(seen.append, onlychanged=False)
    replacement = source.rx.pipe(identity)
    node.rx.redefine(replacement)
    await async_wait_until(lambda: not replacement.rx.awaiting)
    assert node.rx.value == 1 and not seen
    source.rx.value = 2
    await async_wait_until(lambda: seen == [2])


@pytest.mark.parametrize('write_first', [True, False])
def test_redefine_equal_after_write_in_batch(write_first):
    node, source = rx(2), rx(10)
    seen = []
    node.rx.watch(seen.append, onlychanged=False)
    with param.batch():
        if write_first:
            source.rx.value = 2
        node.rx.redefine(source)
        if not write_first:
            source.rx.value = 2
    assert seen == []


def test_redefine_batch_replaces_subscription_between_changes():
    node = rx(5)
    sink = Sink(value=node)
    with param.batch():
        node.rx.redefine(2)
        sink.value = bind(lambda v: v * 10, node)
        node.rx.redefine(11)
    assert sink.value == 110


def test_redefine_reentrant_reference_replacement_is_not_replayed():
    node = rx(1)
    first, second = Sink(value=node), Sink(value=node)
    seen = []

    def replace(event):
        second.value = bind(lambda v: seen.append(v) or v * 10, node)

    first.param.watch(replace, 'value')
    node.rx.redefine(2)
    assert seen == [2] and second.value == 20


def test_redefine_remove_queued_subscription():
    node = rx(1)
    seen = []
    watchers = node.rx.watch(seen.append)
    with param.batch():
        node.rx.redefine(2)
        for watcher in watchers:
            watcher.remove()
    assert not seen


def test_redefine_method_and_nested_bind_inputs():
    p = _PAB()
    node = p.param.a.rx() + 1

    class Q(param.Parameterized):
        @param.depends(node)
        def double(self):
            return node.rx.value * 2

    q = Q()
    sink = Sink(value=q.double)
    via = rx(3).rx.pipe(lambda a, b: a + b, b=q.double)
    nested = rx(3).rx.pipe(lambda a, d: a + d['k'], {'k': bind(lambda v: v * 2, node)})
    assert (sink.value, via.rx.value, nested.rx.value) == (4, 7, 7)
    with pytest.raises(ValueError, match='reads from it'):
        node.rx.redefine(via)
    node.rx.redefine(p.param.b)
    p.b = 20
    assert (sink.value, via.rx.value, nested.rx.value) == (40, 43, 43)


def test_redefine_subscriptions_release_retired_owner():
    p = _PAB()
    ref = weakref.ref(p)
    node = p.param.a.rx() + 1
    seen = []
    node.rx.watch(seen.append)
    bind(seen.append, node, watch=True)
    param.depends(node, watch=True)(seen.append)
    node.rx.redefine(10)
    del p
    gc.collect()
    assert ref() is None
    assert seen == [10, 10, 10]
