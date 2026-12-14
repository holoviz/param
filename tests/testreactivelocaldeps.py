"""
Tests for the private local dependencies param's own consumers watch on an
``rx`` node (its change trigger) while ``resolve_ref``/``_dinfo`` keep
returning the flattened parameters other packages read.
"""
import gc
import weakref

import param
import pytest

from param.parameterized import resolve_ref, transform_reference
from param.reactive import bind, rx


class P(param.Parameterized):
    a = param.Integer(1)
    b = param.Integer(2)


class Consumer(param.Parameterized):
    value = param.Parameter(allow_refs=True)

    calls = param.List()

    @param.depends('value', watch=True)
    def _record(self):
        self.calls.append(self.value)


def watched(watchers):
    return {(w.inst, name) for w in watchers for name in w.parameter_names}


def trigger_of(node):
    return resolve_ref(transform_reference(node)._local_deps[0], local=True)[0]


@pytest.fixture
def p():
    return P()


def test_resolve_ref_default_is_flattened(p):
    expr = p.param.a.rx() + p.param.b.rx()
    deps = resolve_ref(expr)
    channel = expr._override_channel.param.value
    # Operand expressions contribute their own override channel to `_params`.
    assert deps[:2] == [p.param.a, p.param.b]
    assert deps == [*expr._params, channel]


def test_resolve_ref_default_chain_is_flattened(p):
    expr = (p.param.a.rx() + 1) * p.param.b
    assert resolve_ref(expr) == [p.param.a, p.param.b, expr._override_channel.param.value]


def test_binding_dinfo_is_flattened(p):
    expr = p.param.a.rx() + 1
    binding = transform_reference(expr)
    assert list(binding._dinfo['kw'].values()) == [p.param.a, expr._override_channel.param.value]


def test_bind_dinfo_is_flattened(p):
    expr = p.param.a.rx() + 1
    bound = bind(lambda x, y: x + y, expr, p.param.b)
    binding = transform_reference(expr)
    assert bound._dinfo['kw'] == {
        '__arg0_arg___arg0': binding._dinfo['kw']['__arg0'],
        '__arg0_arg___arg1': binding._dinfo['kw']['__arg1'],
        '__arg1': p.param.b,
    }
    assert resolve_ref(bound) == [p.param.a, expr._override_channel.param.value, p.param.b]


def test_resolve_ref_local_returns_trigger(p):
    expr = p.param.a.rx() + 1
    assert resolve_ref(expr, local=True) == [trigger_of(expr)]
    assert trigger_of(expr) is expr._change_trigger.param.value


def test_resolve_ref_local_through_bind(p):
    expr = p.param.a.rx() + 1
    bound = bind(lambda x, y: x + y, expr, p.param.b)
    assert resolve_ref(bound, local=True) == [trigger_of(expr), p.param.b]


def test_resolve_ref_local_recursive(p):
    expr = p.param.a.rx() + 1
    assert resolve_ref([expr, p.param.b], recursive=True, local=True) == [trigger_of(expr), p.param.b]


def test_resolve_ref_local_plain_parameter(p):
    assert resolve_ref(p.param.a, local=True) == [p.param.a]


def test_bind_watch_watches_only_trigger(p):
    expr = p.param.a.rx() * 10
    calls = []
    bound = bind(calls.append, expr, watch=True)
    trigger = expr._change_trigger
    assert watched(bound._watchers) == {(trigger, 'value')}
    p.a = 2
    assert calls == [20]


def test_bind_watch_through_chain(p):
    expr = ((p.param.a.rx() + 1) * 2) + p.param.b
    calls = []
    bound = bind(calls.append, expr, watch=True)
    assert watched(bound._watchers) == {(expr._change_trigger, 'value')}
    p.a = 3
    p.b = 0
    assert calls == [10, 8]


def test_bind_watch_through_nested_bind(p):
    expr = p.param.a.rx() + 1
    inner = bind(lambda x: x * 2, expr)
    calls = []
    outer = bind(calls.append, inner, watch=True)
    assert watched(outer._watchers) == {(expr._change_trigger, 'value')}
    p.a = 4
    assert calls == [10]


def test_bind_watch_batch_calls_once(p):
    expr = p.param.a.rx() + p.param.b
    calls = []
    bind(calls.append, expr, watch=True)
    with param.batch():
        p.a = 10
        p.b = 20
    assert calls == [30]


def test_bind_watch_follows_overrides(p):
    expr = p.param.a.rx() + 1
    calls = []
    bind(calls.append, expr, watch=True)
    expr.rx.overrides[0] = 10
    assert calls[-1] == 11


def test_depends_method_on_allow_refs_watches_only_trigger(p):
    expr = (p.param.a.rx() + 1) * p.param.b
    c = Consumer(value=expr)
    refs = c._param__private.ref_watchers
    assert watched(w for _, w in refs) == {(expr._change_trigger, 'value')}
    p.a = 2
    assert c.value == 6
    assert c.calls == [6]


def test_allow_refs_batch_updates_once(p):
    expr = p.param.a.rx() + p.param.b
    c = Consumer(value=expr)
    with param.batch():
        p.a = 5
        p.b = 5
    assert c.value == 10
    assert c.calls == [10]


def test_allow_refs_through_bind(p):
    expr = p.param.a.rx() + 1
    c = Consumer(value=bind(lambda x, y: x * y, expr, p.param.b))
    refs = c._param__private.ref_watchers
    assert watched(w for _, w in refs) == {(expr._change_trigger, 'value'), (p, 'b')}
    p.a = 2
    p.b = 3
    assert c.calls == [6, 9]


def test_allow_refs_reassigned(p):
    first = p.param.a.rx() + 1
    second = p.param.b.rx() + 1
    c = Consumer(value=first)
    c.value = second
    refs = c._param__private.ref_watchers
    assert watched(w for _, w in refs) == {(second._change_trigger, 'value')}
    p.a = 10
    p.b = 10
    assert c.value == 11


def test_rx_of_bind_watches_local_deps(p):
    expr = p.param.a.rx() + 1
    node = rx(bind(lambda x: x * 2, expr))
    # `_params` is unchanged; only what the node watches differs.
    assert node._params == [p.param.a, expr._override_channel.param.value]
    assert node._fn_watch_params == [expr._change_trigger.param.value]
    a_watchers = p._param__private.watchers.get('a', {}).get('value', [])
    assert not any(getattr(w.fn, '_ref', lambda: None)() == node._invalidate_obj for w in a_watchers)
    p.a = 3
    assert node.rx.value == 8


def test_rx_of_bind_value_in_batch(p):
    expr = p.param.a.rx() + p.param.b
    node = rx(bind(lambda x: x * 2, expr))
    calls = []
    bind(calls.append, node, watch=True)
    with param.batch():
        p.a = 1
        p.b = 1
    assert node.rx.value == 4
    assert calls == [4]


def test_depends_function_on_rx_positional(p):
    expr = p.param.a.rx() + p.param.b
    calls = []

    @param.depends(expr, watch=True)
    def fn(x):
        calls.append(x)

    assert watched(fn._watchers) == {(expr._change_trigger, 'value')}
    assert fn._dinfo['dependencies'] == (transform_reference(expr),)
    p.a = 4
    assert calls == [6]


def test_depends_function_on_rx_keyword(p):
    expr = (p.param.a.rx() + 1) * 2
    calls = []

    @param.depends(x=expr, y=p.param.b, watch=True)
    def fn(x, y):
        calls.append((x, y))

    assert watched(fn._watchers) == {(expr._change_trigger, 'value'), (p, 'b')}
    p.a = 2
    p.b = 5
    assert calls == [(6, 2), (6, 5)]


def test_depends_function_on_rx_batch_calls_once(p):
    expr = p.param.a.rx() + p.param.b
    calls = []

    @param.depends(expr, watch=True)
    def fn(x):
        calls.append(x)

    with param.batch():
        p.a = 10
        p.b = 20
    assert calls == [30]


def test_depends_method_on_rx(p):
    expr = p.param.a.rx() + p.param.b

    class Q(param.Parameterized):
        calls = param.List()

        @param.depends(expr, watch=True)
        def record(self):
            # As for a Parameter dependency, `depends` also registers a
            # function-level watcher that passes the value as `self`.
            if isinstance(self, Q):
                self.calls.append(expr.rx.value)

    q = Q()
    # Only the watcher goes through the change trigger.
    assert [d.pobj for d in q.param.method_dependencies('record')] == resolve_ref(expr)
    assert 'record' in [
        getattr(w.fn, '_watcher_name', None)
        for w in expr._change_trigger._param__private.watchers['value']['value']
    ]
    assert not any(
        getattr(w.fn, '_watcher_name', None) == 'record'
        for w in p._param__private.watchers.get('a', {}).get('value', [])
    )
    p.a = 3
    assert q.calls == [5]
    with param.batch():
        p.a = 1
        p.b = 1
    assert q.calls == [5, 2]


def test_operand_creates_no_trigger(p):
    x = p.param.a.rx()
    y = p.param.b.rx()
    expr = x + y
    assert expr.rx.value == 3
    assert y._change_trigger is None
    assert x._change_trigger is None
    assert expr._change_trigger is None


def test_default_resolve_ref_creates_no_trigger(p):
    expr = p.param.a.rx() + 1
    resolve_ref(expr)
    transform_reference(expr)._dinfo
    assert expr._change_trigger is None


def test_bind_without_watch_creates_no_trigger(p):
    expr = p.param.a.rx() + 1
    bind(lambda x: x, expr)
    assert expr._change_trigger is None


def test_allow_refs_creates_one_trigger(p):
    expr = p.param.a.rx() + 1
    c = Consumer(value=expr)
    trigger = expr._change_trigger
    assert trigger is not None
    Consumer(value=expr)
    assert expr._change_trigger is trigger
    p.a = 5
    assert c.value == 6


def test_depends_watch_creates_one_trigger(p):
    expr = p.param.a.rx() + 1
    calls = []
    param.depends(expr, watch=True)(calls.append)
    trigger = expr._change_trigger
    assert trigger is not None
    p.a = 3
    assert calls == [4]
    assert expr._change_trigger is trigger


def test_bind_watch_creates_one_trigger(p):
    expr = p.param.a.rx() + 1
    calls = []
    bind(calls.append, expr, watch=True)
    trigger = expr._change_trigger
    bind(calls.append, expr, watch=True)
    assert expr._change_trigger is trigger
    p.a = 3
    assert calls == [4, 4]


def test_late_trigger_watches_current_inputs(p):
    expr = p.param.a.rx() + 1
    resolve_ref(expr)
    p.a = 10
    assert expr.rx.value == 11
    c = Consumer(value=expr)
    assert c.value == 11
    p.a = 20
    assert c.value == 21


def test_cached_read_inside_batch_is_current(p):
    node = rx(bind(lambda x: x * 10, p.param.a.rx() + 1))
    assert node.rx.value == 20
    with param.batch():
        p.a = 2
        assert node.rx.value == 30


def test_cached_read_inside_batch_call_watchers_is_current(p):
    node = rx(bind(lambda x: x * 10, p.param.a.rx() + 1))
    assert node.rx.value == 20
    with param.parameterized.batch_call_watchers(p):
        p.a = 2
        assert node.rx.value == 30


def test_source_watcher_sees_relayed_allow_refs_value_in_batch(p):
    c = Consumer(value=p.param.a.rx() + 1)
    seen = []
    p.param.watch(lambda e: seen.append(c.value), 'a')
    with param.batch():
        p.a = 3
    assert seen == [4]


def test_fan_in_sees_every_sibling_updated(p):
    """A sibling cache must be dirty before any consumer of the write runs."""
    a = p.param.a.rx() + 10
    a.rx.watch(lambda v: None)
    b = p.param.a.rx() * 2
    assert b.rx.value == 2
    calls = []
    bind(lambda x, y: calls.append((x, y)), a, b, watch=True)
    p.a = 3
    assert calls == [(13, 6)]


def test_two_triggers_one_write_call_once(p):
    calls = []
    bind(lambda x, y: calls.append((x, y)), p.param.a.rx() + 10, p.param.a.rx() * 2, watch=True)
    p.a = 3
    assert calls == [(13, 6)]


@pytest.mark.parametrize('batched', ['update', 'batch'])
def test_trigger_and_parameter_call_once(p, batched):
    calls = []
    bind(lambda x, y: calls.append((x, y)), p.param.a.rx() + 1, p.param.b, watch=True)
    if batched == 'update':
        p.param.update(a=5, b=7)
    else:
        with param.batch():
            p.a = 5
            p.b = 7
    assert calls == [(6, 7)]


def test_triggers_on_two_owners_in_batch_call_once(p):
    q = P()
    calls = []
    bind(lambda x, y: calls.append((x, y)), p.param.a.rx() + 1, q.param.b.rx() * 2, watch=True)
    with param.batch():
        p.a = 5
        q.b = 7
    assert calls == [(6, 14)]


def test_inline_bind_watch_survives_collection(p):
    calls = []
    bind(calls.append, p.param.a.rx() + 1, watch=True)
    gc.collect()
    p.a = 3
    assert calls == [4]


def test_inline_rx_watch_survives_collection(p):
    calls = []
    (p.param.a.rx() + 1).rx.watch(calls.append)
    gc.collect()
    p.a = 3
    assert calls == [4]


def test_inline_depends_watch_survives_collection(p):
    calls = []
    param.depends(p.param.a.rx() + 1, watch=True)(calls.append)
    gc.collect()
    p.a = 3
    assert calls == [4]


def test_node_collected_after_unwatch(p):
    expr = p.param.a.rx() + 1
    watcher = expr.rx.watch(lambda v: None)
    ref = weakref.ref(expr)
    expr.rx.unwatch(watcher)
    del expr, watcher
    gc.collect()
    assert ref() is None


def test_unwatched_node_with_trigger_is_collected(p):
    expr = p.param.a.rx() + 1
    expr._ensure_change_trigger()
    ref = weakref.ref(expr)
    del expr
    gc.collect()
    assert ref() is None


def test_method_depends_on_rx_introspects_source_params(p):
    expr = p.param.a.rx() + 1

    class Q(param.Parameterized):
        @param.depends(expr)
        def m(self):
            return expr.rx.value

    q = Q()
    expected = [p.param.a, expr._override_channel.param.value]
    assert [d.pobj for d in q.param.method_dependencies('m')] == expected
    assert rx(q.m)._params == expected
    assert expr._change_trigger is None
