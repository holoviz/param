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


def test_replace_mid_graph_node():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = (mid * 2).rx.pipe(lambda v: v + 0.5)
    assert out.rx.value == 4.5

    assert mid.rx.replace(b - 3) is mid
    assert out.rx.value == 14.5
    b.rx.value = 11
    assert out.rx.value == 16.5


def test_replace_stops_watching_old_inputs():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    out.rx.value
    mid.rx.replace(b)
    out.rx.value
    assert not out._dirty

    a.rx.value = 5
    assert not out._dirty
    assert not mid._dirty


def test_replace_releases_old_watchers_and_graph():
    a, b = rx(1), rx(10)
    base = wrapper_watchers(a)
    mid = (a + 1).rx.pipe(lambda v: v)
    out = mid * 2
    out.rx.value
    assert wrapper_watchers(a) > base

    old = weakref.ref(mid._prev)
    mid.rx.replace(b)
    gc.collect()
    assert wrapper_watchers(a) == base
    assert old() is None


def test_replace_keeps_other_reads_of_old_input():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2 + a
    mid.rx.replace(b)
    assert out.rx.value == 21
    a.rx.value = 2
    assert out.rx.value == 22


def test_replace_repeatedly():
    a, b, c = rx(1), rx(2), rx(3)
    mid = a + 1
    out = mid * 10
    mid.rx.replace(b)
    assert out.rx.value == 20
    mid.rx.replace(c)
    assert out.rx.value == 30
    b.rx.value = 100
    assert out.rx.value == 30
    c.rx.value = 4
    assert out.rx.value == 40


def test_replace_with_function_inserts_around_current_implementation():
    a = rx(1)
    mid = a + 1
    out = mid * 2
    mid.rx.replace(lambda old: old.rx.pipe(lambda v: v * 100))
    assert out.rx.value == 400
    a.rx.value = 2
    assert out.rx.value == 600


def test_replace_with_function_preserves_overrides():
    a, fx = rx(1), rx(3)
    mid = a.rx.pipe(lambda v, fx: v * fx, fx=2)
    mid.rx.overrides['fx'] = fx
    out = mid + 0
    mid.rx.replace(lambda old: old - 1)
    assert out.rx.value == 2
    fx.rx.value = 5
    assert out.rx.value == 4


def test_replace_drops_overrides():
    a, b = rx(1), rx(10)
    mid = a.rx.pipe(lambda v, fx: v * fx, fx=2)
    mid.rx.overrides['fx'] = 3
    mid.rx.replace(b)
    assert mid.rx.value == 10
    with pytest.raises(AttributeError):
        mid.rx.overrides


def test_replace_with_value_and_reference():
    p = Sink(value=1)
    mid = rx(0) + 1
    out = mid * 2
    mid.rx.replace(7)
    assert out.rx.value == 14
    mid.rx.replace(p.param.value)
    assert out.rx.value == 2
    p.value = 4
    assert out.rx.value == 8


def test_replace_root_node():
    r = rx(3)
    out = r * 10
    r.rx.replace(lambda old: old + 1)
    assert out.rx.value == 40
    with pytest.raises(AttributeError):
        r.rx.value = 5


def test_replace_rejects_cycle():
    a = rx(1)
    mid = a + 1
    out = mid * 2
    with pytest.raises(ValueError, match='reads from it'):
        mid.rx.replace(out)
    assert out.rx.value == 4


def test_replace_notifies_watch_registered_before():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    seen = []
    out.rx.watch(seen.append)
    mid.rx.replace(b)
    assert seen == [20]
    b.rx.value = 11
    assert seen == [20, 22]
    a.rx.value = 2
    assert seen == [20, 22]


def test_replace_notifies_ref_and_bind_consumers():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    sink = Sink(value=out)
    calls = []
    bound = Sink(value=bind(lambda v: calls.append(v) or v, out))
    mid.rx.replace(b)
    assert sink.value == 20
    assert bound.value == 20
    b.rx.value = 11
    assert sink.value == 22
    assert calls[-1] == 22


def test_replace_twice_notifies_consumers_of_each_graph():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    seen = []
    out.rx.watch(seen.append)
    sink = Sink(value=out)
    mid.rx.replace(b)
    mid.rx.replace(lambda old: -old)
    b.rx.value = 12
    assert seen[-1] == -24
    assert sink.value == -24


def test_replace_in_batch_notifies_once():
    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid * 2
    seen = []
    out.rx.watch(seen.append)
    mid.rx.replace(b)
    with param.parameterized.batch_call_watchers(b._wrapper):
        b.rx.value = 20
    assert seen == [20, 40]


def test_replace_dispose_old_inputs():
    x = rx(5)
    y = x + 1
    z = y * 3
    y.rx.replace(rx(1), dispose=True)
    gc.collect()
    assert z.rx.value == 3
    assert x._disposed


def test_replace_disposed_node_raises():
    a = rx(1)
    mid = a + 1
    mid.rx.dispose()
    with pytest.raises(RuntimeError):
        mid.rx.replace(rx(2))


def test_replace_follows_branches():
    a, b = rx(1), rx(10)
    mid = a + 1
    left, right = mid * 2, mid * 3
    mid.rx.replace(b)
    assert (left.rx.value, right.rx.value) == (20, 30)
    b.rx.value = 2
    assert (left.rx.value, right.rx.value) == (4, 6)


def test_replace_attribute_access_on_copy():
    class Obj:
        def __init__(self, v):
            self.v = v

    a, b = rx(Obj(1)), rx(Obj(2))
    mid = a.rx.pipe(lambda o: o)
    out = mid.v + 1
    assert out.rx.value == 2
    mid.rx.replace(b)
    assert out.rx.value == 3
    b.rx.value = Obj(5)
    assert out.rx.value == 6


async def test_replace_with_async_expression():
    async def slow(v):
        await asyncio.sleep(0.01)
        return v * 2

    a, b = rx(1), rx(10)
    mid = a + 1
    out = mid + 0
    seen = []
    out.rx.watch(seen.append)
    mid.rx.replace(b.rx.pipe(slow))
    await async_wait_until(lambda: bool(seen) and seen[-1] == 20)
    b.rx.value = 11
    await async_wait_until(lambda: seen[-1] == 22)


async def test_replace_async_node_cancels_pending_task():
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
    mid.rx.replace(b)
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


def test_replace_rebuilds_ref_consumer_watchers():
    a, b, base, mid, out = _consumer_fixture()
    sink = Sink(value=out)
    mid.rx.replace(b)
    gc.collect()
    assert wrapper_watchers(a) == base
    assert not out._forward_finalizers
    b.rx.value = 11
    assert sink.value == 22


def test_replace_rebuilds_watch_consumer_watchers():
    a, b, base, mid, out = _consumer_fixture()
    seen = []
    out.rx.watch(seen.append)
    mid.rx.replace(b)
    gc.collect()
    assert wrapper_watchers(a) == base
    assert not out._forward_finalizers
    b.rx.value = 11
    assert seen == [20, 22]


def test_replace_rebuilds_bind_watch_consumer_watchers():
    a, b, base, mid, out = _consumer_fixture()
    calls = []
    bind(calls.append, out, watch=True)
    mid.rx.replace(b)
    gc.collect()
    assert wrapper_watchers(a) == base
    assert calls == [20]
    a.rx.value = 5
    assert calls == [20]
    b.rx.value = 11
    assert calls == [20, 22]


def test_replace_rebuilds_nested_bind_consumer():
    a, b, base, mid, out = _consumer_fixture()
    calls = []
    inner = bind(lambda v: v + 1, out)
    sink = Sink(value=bind(lambda v: calls.append(v) or v, inner))
    mid.rx.replace(b)
    gc.collect()
    assert wrapper_watchers(a) == base
    n = len(calls)
    a.rx.value = 5
    assert len(calls) == n
    b.rx.value = 11
    assert sink.value == 23


def test_replace_rewires_node_reading_through_bind():
    a, b, base, mid, out = _consumer_fixture()
    other = rx(100).rx.pipe(lambda x, y: x + y, bind(lambda v: v, out))
    assert other.rx.value == 104
    mid.rx.replace(b)
    assert other.rx.value == 120
    b.rx.value = 11
    assert other.rx.value == 122


def test_replace_rewires_override_referencing_node():
    a, b, base, mid, out = _consumer_fixture()
    other = rx(1).rx.pipe(lambda x, y: x + y, y=0)
    other.rx.overrides['y'] = out
    assert other.rx.value == 5
    mid.rx.replace(b)
    assert other.rx.value == 21
    b.rx.value = 11
    assert other.rx.value == 23


def test_replace_relays_to_unknown_consumer():
    a, b, base, mid, out = _consumer_fixture()
    calls = []
    deps = param.parameterized.resolve_ref(out)
    for dep in deps:
        dep.owner.param.watch(lambda *events: calls.append(out.rx.value), dep.name)
    mid.rx.replace(b)
    calls.clear()
    b.rx.value = 11
    assert 22 in calls
