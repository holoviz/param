import asyncio
import contextvars
import functools
import gc
import operator
import threading
import weakref

from contextlib import nullcontext

import param
import pytest

from param.reactive import bind, rx

from .utils import async_wait_until


class P(param.Parameterized):
    a = param.Integer(1)
    b = param.Integer(2)


class Sink(param.Parameterized):
    value = param.Parameter(allow_refs=True)


class NestedSink(param.Parameterized):
    value = param.Parameter(allow_refs=True, nested_refs=True)


@pytest.fixture
def chain():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    assert out.rx.value == 4
    return a, b, mid, out


def watch_consumers(out):
    watched, bound, dependent = [], [], []
    out.rx.watch(watched.append)
    bind(bound.append, out, watch=True)
    param.depends(out, watch=True)(dependent.append)
    return watched, bound, dependent


def wrapper_watchers(node):
    return node._wrapper.param.watchers['object']['value'][:]


def test_redefine_mid_graph_node(chain):
    a, b, mid, out = chain
    tail = out.rx.pipe(lambda v: v + 0.5)
    assert tail.rx.value == 4.5
    assert mid.rx.redefine(b - 3) is mid
    assert tail.rx.value == 14.5
    a.rx.value = 5
    assert not mid._dirty and not out._dirty
    b.rx.value = 11
    assert tail.rx.value == 16.5


def test_redefine_keeps_other_reads_of_old_input():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2 + a
    mid.rx.redefine(b)
    assert out.rx.value == 21
    a.rx.value = 2
    assert out.rx.value == 22


def test_redefine_repeatedly(chain):
    a, b, mid, out = chain
    seen = []
    out.rx.watch(seen.append)
    sink = Sink(value=out)
    mid.rx.redefine(b)
    mid.rx.redefine(lambda old: old.rx.pipe(lambda v: -v))
    b.rx.value = 12
    assert sink.value == out.rx.value == -24
    mid.rx.redefine(a)
    b.rx.value = 100
    a.rx.value = 3
    assert seen == [20, -20, -24, 2, 6]
    assert sink.value == out.rx.value == 6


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


def double_method(node):
    class Q(param.Parameterized):
        @param.depends(node)
        def double(self):
            return node.rx.value * 2

    return Q().double


def override_with_bind(node):
    via = rx(10) + 1
    via.rx.overrides[1] = bind(lambda v: v, node)
    return via


@pytest.mark.parametrize('replacement', [
    lambda x: x * 2,
    lambda x: Sink(value=x * 2).param.value.rx() + 1,
    lambda x: Sink(value=Sink(value=x).param.value).param.value.rx() + 1,
    lambda x: rx(0).rx.pipe(lambda a, b: a + b, bind(abs, x * 2)),
    lambda x: rx(bind(abs, x)),
    override_with_bind,
    double_method,
], ids=['reader', 'allow_refs', 'chained_refs', 'bind_arg', 'bind_root', 'override', 'method'])
def test_redefine_rejects_cycle(chain, replacement):
    a, _, mid, out = chain
    via = replacement(mid)
    with pytest.raises(ValueError, match='reads from it'):
        mid.rx.redefine(via)
    assert mid.rx.value == 2 and out.rx.value == 4
    a.rx.value = 2
    assert out.rx.value == 6


@pytest.mark.parametrize('replacement', [lambda x: bind(lambda v: v * 2, x), double_method], ids=['bind', 'method'])
def test_redefine_dispose_keeps_replacement_inputs(replacement):
    x = rx(5)
    y = x + 1
    y.rx.redefine(replacement(x), dispose=True)
    assert y.rx.value == 10
    x.rx.value = 6
    assert y.rx.value == 12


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


@pytest.mark.parametrize('batched', [False, True])
def test_redefine_consumers_update_without_rebuild(chain, batched):
    a, b, mid, out = chain
    base = wrapper_watchers(a)
    sink = Sink(value=out)
    ref = sink._param__private.refs['value']
    watched, bound, dependent = watch_consumers(out)
    with param.batch() if batched else nullcontext():
        mid.rx.redefine(b)
        if batched:
            b.rx.value = 30
            assert watched == bound == dependent == []
    gc.collect()
    assert wrapper_watchers(a) == base
    assert not a._subscribers
    assert sink._param__private.refs['value'] is ref
    first = 60 if batched else 20
    assert sink.value == first
    assert watched == bound == dependent == [first]
    a.rx.value = 7
    assert sink.value == first
    b.rx.value = 11
    assert watched == bound == dependent == [first, 22]
    assert sink.value == 22


@pytest.mark.parametrize(('nested', 'expected'), [(False, [4, 20, 22]), (True, [5, 21, 23])])
def test_redefine_bound_sink(chain, nested, expected):
    a, b, mid, out = chain
    source = bind(lambda v: v + 1, out) if nested else out
    calls = []
    sink = Sink(value=bind(lambda v: calls.append(v) or v, source))
    mid.rx.redefine(b)
    assert sink.value == expected[1]
    gc.collect()
    assert not a._subscribers
    a.rx.value = 5
    b.rx.value = 11
    assert calls == expected
    assert sink.value == calls[-1]


def test_redefine_unknown_consumer_rewatches_from_on_redefine(chain):
    """External consumers watching flattened dependencies must refresh their snapshot."""
    a, b, mid, out = chain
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


def test_redefine_function_rooted_node():
    p = P(b=10)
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


@pytest.mark.parametrize(('final', 'expected'), [(10, [10]), (2, [])])
def test_redefine_batch_keeps_first_snapshot(final, expected):
    x = rx(2)
    out = x + 0
    assert out.rx.value == 2
    watched, bound, dependent = watch_consumers(out)
    structure = []
    out.rx.on_redefine(structure.append)
    with param.batch():
        x.rx.redefine(10)
        assert out.rx.value == 10
        x.rx.redefine(final)
        assert watched == bound == dependent == structure == []
    assert out.rx.value == final
    assert watched == bound == dependent == expected
    assert structure == [out]


@pytest.mark.parametrize(('final', 'expected'), [(1, []), (3, [4])])
@pytest.mark.parametrize('read', [False, True])
def test_redefine_after_old_source_write(final, expected, read):
    x = rx(1)
    out = x + 1
    assert out.rx.value == 2
    watched, bound, dependent = watch_consumers(out)
    structure = []
    out.rx.on_redefine(structure.append)
    with param.batch():
        x.rx.value = 9
        if read:
            assert out.rx.value == 10
        x.rx.redefine(final)
    assert watched == bound == dependent == expected
    assert structure == [out]


@pytest.mark.parametrize('write_other', [False, True])
def test_redefine_keeps_other_input_of_same_subscription(write_other):
    p = P()
    node = p.param.a.rx() + 1
    assert node.rx.value == 2
    seen = []
    bind(lambda x, y: seen.append((x, y)), node, p.param.b, watch=True)
    with param.batch():
        p.a = 9
        if write_other:
            p.b = 3
        node.rx.redefine(2)
    assert seen == ([(2, 3)] if write_other else [])


def test_redefine_equal_value_fires_nothing(chain):
    _, b, mid, out = chain
    b.rx.value = 2
    generations = mid.rx.generation, out.rx.generation
    seen, changes = [], []
    sink = Sink(value=out)
    out.rx.watch(seen.append)
    sink.param.watch(lambda e: changes.append(e.new), 'value')
    mid.rx.redefine(b)
    assert out.rx.value == sink.value == 4
    assert seen == changes == []
    assert (mid.rx.generation, out.rx.generation) == generations
    b.rx.value = 3
    assert seen == changes == [6]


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


def test_redefine_releases_old_watchers_and_graph():
    a, b = rx(1), rx(10)
    p = P()
    base = wrapper_watchers(a)
    mid = (a + p.param.a).rx.pipe(lambda v: v)
    old = weakref.ref(mid._prev)
    out = mid * 2
    watch_consumers(out)
    sink = Sink(value=out)
    assert wrapper_watchers(a) == base
    assert a._readers and a._subscribers
    assert p.param.watchers['a']['value']
    mid.rx.redefine(b)
    gc.collect()
    assert old() is None
    assert not a._subscribers
    assert wrapper_watchers(a) == base
    assert not p.param.watchers['a']['value']
    assert sink.value == 20


def test_redefine_dependencies_reflect_new_graph():
    p = P()
    mid = p.param.a.rx() + 1
    out = mid * 2
    f = bind(lambda v: v * 10, mid)
    assert out.rx.dependencies == (p.param.a,)
    assert p.param.a in f.rx.dependencies
    mid.rx.redefine(p.param.b.rx())
    assert out.rx.dependencies == (p.param.b,)
    assert param.parameterized.resolve_ref(out) == [p.param.b, out._override_channel.param.value]
    assert p.param.b in f.rx.dependencies and p.param.a not in f.rx.dependencies
    assert f() == 20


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


def test_on_redefine_unregister():
    p = P()
    expr = p.param.a.rx() + 1
    calls = []
    handle = expr.rx.on_redefine(calls.append)
    p.a = 5
    assert expr.rx.value == 6 and not calls
    expr.rx.redefine(p.param.b.rx() + 1)
    handle.unregister()
    handle.unregister()
    expr.rx.redefine(p.param.a.rx() + 1)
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
    expr = rx(1)
    calls = []
    expr.rx.on_redefine(lambda node: calls.append(node))
    gc.collect()
    expr.rx.redefine(2)
    assert calls == [expr]


@pytest.mark.parametrize(('batched', 'write'), [(False, False), (True, False), (True, True)])
def test_redefine_relays_once_before_source_watchers(batched, write):
    p = P()
    node = p.param.a.rx() + 0
    sink = Sink(value=node)
    seen, changes = [], []
    p.param.watch(lambda e: seen.append(sink.value), 'b')
    sink.param.watch(lambda e: changes.append(e.new), 'value')
    with param.batch() if batched else nullcontext():
        node.rx.redefine(p.param.b.rx() + 0)
        if write:
            p.b = 8
    assert seen == ([8] if write else [])
    assert changes == [8 if write else 2]
    assert sink.value == changes[0]


def test_redefine_preserves_ref_watcher_until_disconnect(chain):
    a, b, mid, _ = chain
    sink = Sink(value=mid)
    (_, watcher), = sink._param__private.ref_watchers
    assert watcher.inst is mid and a._subscribers
    mid.rx.redefine(b)
    assert not a._subscribers
    assert mid._subscribers[id(watcher)] is watcher
    a.rx.value = 5
    assert sink.value == 10
    b.rx.value = 7
    assert sink.value == 7
    ref = weakref.ref(sink)
    sink.value = 0
    del sink, watcher
    gc.collect()
    assert ref() is None
    mid.rx.redefine(rx(3))
    assert not mid._subscribers


def test_redefine_keeps_ref_watchers_of_unchanged_owners(chain):
    _, b, mid, _ = chain
    p = P()
    sink = NestedSink(value=[mid, p.param.a])
    before = p.param.watchers['a']['value'][:]
    mid.rx.redefine(b)
    assert p.param.watchers['a']['value'] == before
    assert sink.value == [10, 1]


def test_redefine_preserves_subscriptions_across_multiple_roots():
    old = [rx(i) for i in range(4)]
    new = [rx(i) for i in range(4, 8)]
    node = sum(old)
    sinks = [Sink(value=node) for _ in range(3)]
    watchers = list(node._subscribers.values())
    assert len(watchers) == len(sinks)
    assert all(root._subscribers for root in old)
    fresh = sum(new)
    reference = Sink(value=fresh)
    before = [wrapper_watchers(root) for root in new]
    node.rx.redefine(fresh)
    assert [wrapper_watchers(root) for root in new] == before
    assert all(node._subscribers[id(w)] is w for w in watchers)
    assert not any(root._subscribers for root in old)
    assert all(sink.value == reference.value == 22 for sink in sinks)


@pytest.mark.parametrize('remove', ['unwatch', 'remove'])
def test_redefine_remove_watchers(chain, remove):
    a, b, mid, out = chain
    base_a, base_b = wrapper_watchers(a), wrapper_watchers(b)
    seen = []
    watchers = out.rx.watch(seen.append)
    original = list(watchers)
    mid.rx.redefine(b)
    assert watchers == original
    assert wrapper_watchers(b) == base_b
    assert b._subscribers
    if remove == 'unwatch':
        out.rx.unwatch(watchers)
    else:
        for watcher in original:
            watcher.remove()
    assert not out._subscribers and not b._subscribers
    b.rx.value = 11
    a.rx.value = 5
    assert seen == [20]
    assert wrapper_watchers(a) == base_a
    assert all(isinstance(w.fn, param.parameterized._WeakInvalidator) for w in wrapper_watchers(b))


def test_redefine_depends_method_follows_new_source(chain):
    a, b, mid, out = chain
    calls = []

    class C(param.Parameterized):
        @param.depends(out, watch=True)
        def record(self):
            calls.append(out.rx.value)

    c = C()
    ref = weakref.ref(c)
    mid.rx.redefine(b)
    del c
    gc.collect()
    assert ref() is not None
    a.rx.value = 3
    b.rx.value = 7
    assert calls == [20, 14]
    next(iter(out._subscribers.values())).remove()
    gc.collect()
    assert ref() is None


@pytest.mark.parametrize('reader', [
    lambda x: rx(bind(lambda v: v * 2 + 1, x)),
    lambda x: rx(bind(lambda v: v * 2, x)) + 1,
    lambda x: rx(bind(lambda v: v + 1, bind(lambda v: v * 2, x))),
    lambda x: rx(1).rx.pipe(lambda a, b: a + b, bind(abs, x * 2)),
], ids=['bind', 'downstream', 'nested_bind', 'pipe_argument'])
def test_redefine_bound_reader(chain, reader):
    a, b, mid, _ = chain
    outer = reader(mid)
    assert outer.rx.value == 5
    seen = []
    outer.rx.watch(seen.append)
    mid.rx.redefine(b)
    assert outer.rx.value == 21
    a.rx.value = 5
    b.rx.value = 11
    assert outer.rx.value == 23
    assert seen == [21, 23]


def test_redefine_rx_of_bind_is_collected(chain):
    _, b, mid, _ = chain
    outer = rx(bind(lambda v: v * 2, mid))
    outer.rx.value
    ref = weakref.ref(outer)
    del outer
    gc.collect()
    assert ref() is None
    assert not mid._bind_readers
    mid.rx.redefine(b)
    assert mid.rx.value == 10


async def test_depends_async_method_reference_spec_awaited_in_order():
    p = P()
    expr = p.param.a.rx() + 1
    seen = []

    class Q(param.Parameterized):
        @param.depends(expr, p.param.b, watch=True)
        async def method(self):
            seen.append((expr.rx.value, p.b))

    Q()
    expr.rx.redefine(p.param.a.rx() + 2)
    await async_wait_until(lambda: seen == [(3, 2)])
    p.a = 3
    await async_wait_until(lambda: len(seen) == 2)
    p.b = 5
    await async_wait_until(lambda: len(seen) == 3)
    assert seen == [(3, 2), (5, 2), (5, 5)]


def test_depends_method_runs_once_before_user_watcher():
    p = P()
    expr = p.param.a.rx() + 1
    order = []
    p.param.watch(lambda e: order.append('user'), 'a')

    class Q(param.Parameterized):
        @param.depends(expr, p.param.a, watch=True)
        def method(self, *args):
            order.append(self)

    q = Q()
    assert expr.rx.value == 2
    expr.rx.redefine(p.param.a.rx() * 2)
    assert order == []
    p.a = 2
    assert order == [q, 'user']


def test_rx_unwatch_falsey_owner():
    class Falsey(P):
        def __bool__(self):
            return False

    p = Falsey()
    x = p.param.a.rx() + 1
    calls = []
    ws = x.rx.watch(calls.append)
    x.rx.unwatch(ws)
    x.rx.redefine(p.param.a.rx() * 3)
    p.a = 5
    assert calls == []


def test_redefine_in_batch_sends_no_synthetic_events():
    p = P()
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
    x = rx(5)
    s = Sink(value=x)
    with param.batch():
        x.rx.redefine(P.param.a.rx() + 1)
    assert s.value == 2


def test_redefine_skips_sink_whose_ref_was_replaced():
    p = P()
    x = rx(1)
    s = Sink(value=x)
    calls = []
    s.value = bind(lambda v: calls.append(v) or len(calls), p.param.b)
    assert calls == [2]
    x.rx.redefine(rx(10))
    assert calls == [2]
    assert s.value == 1


def test_redefine_slice_ref_with_nested_refs(chain):
    _, b, node, _ = chain
    s = NestedSink(value=slice(node, 20))
    assert s.value == slice(2, 20)
    node.rx.redefine(b)
    assert s.value == slice(10, 20)
    b.rx.value = 11
    assert s.value == slice(11, 20)


async def test_redefine_batch_async_callbacks_once():
    x, y = rx(2), rx(10)
    seen = []

    @param.depends(x, watch=True)
    async def cb(v):
        seen.append(v)

    with param.batch():
        x.rx.redefine(y)
        y.rx.value = 12
    await async_wait_until(lambda: bool(seen))
    assert seen == [12]


def test_redefine_defers_on_redefine_to_worker_batch_owner():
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
    p = P(b=5)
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


def test_redefine_many_watch_consumers_keep_their_own_watchers():
    a, b = rx(1), rx(2)
    x = a + b
    kept_calls, removed_calls = [], []
    kept = x.rx.watch(kept_calls.append)
    removed = x.rx.watch(removed_calls.append)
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


def test_redefine_async_callback_requires_executor(monkeypatch):
    x = rx(1)

    @param.depends(x, watch=True)
    async def cb(v):
        pass

    monkeypatch.setattr(param.parameterized, 'async_executor', None)
    with pytest.raises(RuntimeError, match='asynchronous executor'):
        x.rx.redefine(3)


def test_depends_method_reference_with_inherited_class_parameter():
    p = P()
    expr = p.param.a.rx() + 1
    calls = []

    class Q(P):
        @param.depends(expr, P.param.b, watch=True)
        def method(self, *args):
            calls.append(self.b)

    q = Q()
    expr.rx.redefine(10)
    q.b = 5
    assert calls == [2, 5]


@pytest.mark.parametrize('also_direct', [False, True])
def test_depends_method_via_methods_calls_once(also_direct):
    p = P()
    expr = p.param.a.rx() + 1
    calls = []
    methods = ('compute', 'source') if also_direct else ('compute',)

    class R(param.Parameterized):
        @param.depends(expr)
        def compute(self):
            return expr.rx.value

        @param.depends(p.param.a)
        def source(self):
            return p.a

        @param.depends(*methods, watch=True)
        def report(self):
            calls.append(self.compute())

    r = R()
    p.a = 7
    assert calls == [8]
    expr.rx.redefine(p.param.b.rx())
    assert calls == [8, 2]
    calls.clear()
    p.a = 8
    p.b = 3
    assert calls == ([2, 3] if also_direct else [3])
    names = {d.name for d in r.param.method_dependencies('compute')}
    assert 'b' in names and 'a' not in names


def test_redefine_drops_bind_edges_of_detached_reader():
    p = P()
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
    p = P(a=5, b=10)
    mid = p.param.a.rx()
    out = mid + 5 if key == 0 else rx(5) + mid
    assert out.rx.value == 10
    seen = []
    out.rx.watch(seen.append)
    out.rx.overrides[key] = 100
    assert p.param.a in out.rx.dependencies
    mid.rx.redefine(p.param.b)
    assert p.param.b in out.rx.dependencies and p.param.a not in out.rx.dependencies
    assert out.rx.value == 105
    del out.rx.overrides[key]
    assert out.rx.value == 15
    p.b = 20
    assert out.rx.value == 25
    assert seen[-1] == 25


@pytest.mark.parametrize('key', ['y', 1])
def test_redefine_override_reference_follows_new_definition(chain, key):
    a, b, mid, out = chain
    expr = rx(1).rx.pipe(lambda x, y: x + y, y=0) if key == 'y' else rx(1) + rx(0)
    expr.rx.overrides[key] = out
    seen = []
    expr.rx.watch(seen.append)
    assert expr.rx.value == 5
    mid.rx.redefine(b)
    assert expr.rx.value == 21
    b.rx.value = 11
    a.rx.value = 5
    assert expr.rx.value == 23 and seen == [21, 23]


def test_redefine_reaches_bind_in_pipe_and_override():
    p = P(a=1, b=10)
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
    p = P()
    x = rx(5)
    calls = []
    sink = Sink(value=bind(lambda v: calls.append(v) or len(calls), x))
    with param.batch():
        x.rx.redefine(p.param.a.rx() + 1)
        p.a = 3
    assert calls == [5, 4]
    assert sink.value == 2


@pytest.mark.parametrize('redefine_again', [False, True])
def test_redefine_batch_replaces_subscription_between_changes(redefine_again):
    node = rx(5)
    first, second = [], []
    sink = Sink(value=bind(lambda v: first.append(v) or v, node))
    with param.batch():
        node.rx.redefine(2)
        sink.value = bind(lambda v: second.append(v) or v * 10, node)
        if redefine_again:
            node.rx.redefine(11)
    assert first == [5]
    assert second == ([2, 11] if redefine_again else [2])
    assert sink.value == second[-1] * 10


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
    watched, seen = [], []
    x.rx.watch(watched.append)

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
    assert watched == [10, 11]
    assert seen[-2:] == [11, ('nested', 12)]
    assert sink.value == 22
    assert nested() == 12


def test_redefine_fan_in_shares_one_dispatch_with_writes():
    p = P()
    node = p.param.a.rx() + 10
    left, right = node + 1, node * 2
    seen, changes = [], []
    join = left + right
    join.rx.on_redefine(changes.append)
    bind(lambda x, y: seen.append((x, y)), left, right, watch=True)
    node.rx.redefine(p.param.b.rx())
    assert seen == [(3, 4)]
    assert changes == [join]
    with param.batch():
        p.b = 3
        assert (left.rx.value, right.rx.value) == (4, 6)
        assert seen == [(3, 4)]
    assert seen == [(3, 4), (4, 6)]


def test_redefine_inline_watch_survives_and_relays_before_source_watcher():
    p = P()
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
    p, q = P(), P()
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
        return value * 2

    node, source = rx(1), rx(10)
    out = node + 1
    updating = out.rx.updating()
    seen = []
    out.rx.watch(seen.append)
    node.rx.redefine(source.rx.pipe(wait))
    assert updating.rx.value and not seen
    ready.set()
    await async_wait_until(lambda: seen == [21])
    assert not updating.rx.value
    source.rx.value = 11
    await async_wait_until(lambda: seen == [21, 23])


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
    p = P()
    node = p.param.a.rx() + 1
    double = double_method(node)
    sink = Sink(value=double)
    via = rx(3).rx.pipe(lambda a, b: a + b, b=double)
    nested = rx(3).rx.pipe(lambda a, d: a + d['k'], {'k': bind(lambda v: v * 2, node)})
    assert (sink.value, via.rx.value, nested.rx.value) == (4, 7, 7)
    with pytest.raises(ValueError, match='reads from it'):
        node.rx.redefine(via)
    node.rx.redefine(p.param.b)
    p.b = 20
    assert (sink.value, via.rx.value, nested.rx.value) == (40, 43, 43)


def test_redefine_subscriptions_release_retired_owner():
    p = P()
    ref = weakref.ref(p)
    node = p.param.a.rx() + 1
    watched, bound, dependent = watch_consumers(node)
    node.rx.redefine(10)
    del p
    gc.collect()
    assert ref() is None
    assert watched == bound == dependent == [10]


class Increment(param.ParameterizedFunction):
    step = param.Integer(1)

    def __call__(self, x):
        return x + self.step


class CallableObject:
    def __call__(self, old):
        return old + 1


@pytest.mark.parametrize(
    'value',
    [dict, Increment.instance(), CallableObject(), operator.neg, functools.partial(operator.add, 2)],
    ids=['class', 'parameterized_function', 'callable_object', 'builtin', 'partial'],
)
def test_redefine_with_non_function_callable_is_a_value(value):
    r = rx(0)
    out = r.rx.pipe(lambda v: v)
    r.rx.redefine(value)
    assert out.rx.value is value


def test_redefine_with_wrapped_partial_is_a_transform():
    r = rx(1)
    out = r * 2
    add_two = functools.partial(operator.add, 2)
    r.rx.redefine(lambda old: old.rx.pipe(add_two))
    assert out.rx.value == 6


def test_redefine_with_bound_method_is_a_transform():
    class Offset:
        def apply(self, old):
            return old + 5

    r = rx(1)
    out = r * 2
    r.rx.redefine(Offset().apply)
    assert out.rx.value == 12


def test_redefine_notifies_with_the_same_event_as_overrides():
    a, b = rx(1), rx(10)
    mid = a.rx.pipe(lambda v, k: v + k, k=0)
    out = mid * 2
    events = []
    param.parameterized.watch_ref(out, lambda *es: events.extend((e.obj, e.name, e.what) for e in es))
    mid.rx.overrides['k'] = 5
    assert len(events) == 1
    override_event = events.pop()
    mid.rx.redefine(b)
    assert events == [override_event]


def test_set_value_on_redefined_root_explains_redefine():
    r = rx(1)
    r.rx.redefine(rx(5))
    with pytest.raises(AttributeError, match=r'was redefined.*call `\.rx\.redefine\(\.\.\.\)` again'):
        r.rx.value = 3


def test_set_value_on_derived_expression_keeps_generic_error():
    r = rx(1)
    out = r + 1
    with pytest.raises(AttributeError, match='derived expression cannot be set'):
        out.rx.value = 3
