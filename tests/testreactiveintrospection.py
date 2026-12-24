"""Public introspection on the ``.rx`` accessor."""

import asyncio
import gc

import param
import pytest

from param.parameterized import resolve_ref, transform_reference
from param.reactive import bind, rx


class P(param.Parameterized):
    a = param.Number(1)
    b = param.Number(2)

    @param.depends('a', 'b')
    def total(self):
        return self.a + self.b


class R(param.Parameterized):
    value = param.Parameter(allow_refs=True)


@pytest.fixture
def p():
    return P()


def _watcher_count(obj, name):
    return sum(len(ws) for ws in obj.param.watchers.get(name, {}).values())


def test_dependencies_value_root():
    root = rx(1)
    assert (root + 1).rx.dependencies == (root._wrapper.param.object,)


def test_dependencies_returns_tuple(p):
    assert isinstance((p.param.a.rx() + 1).rx.dependencies, tuple)


def test_dependencies_on_parameter_accessor(p):
    assert p.param.a.rx.dependencies == (p.param.a,)


def test_dependencies_composite(p):
    node = p.param.a.rx() + p.param.b.rx()
    refs = resolve_ref(node)
    assert refs[-1] is node._override_channel.param.value
    assert node.rx.dependencies == tuple(refs[:-1])
    assert node.rx.dependencies[0] is p.param.a
    assert p.param.b in node.rx.dependencies


def test_dependencies_bind_order(p):
    f = bind(lambda b, a: a + b, p.param.b, p.param.a)
    assert f.rx.dependencies == (p.param.b, p.param.a)
    assert rx(f).rx.dependencies == (p.param.b, p.param.a)


def test_rx_binding_dependency_view(p):
    expr = rx(p.param.a)
    binding = transform_reference(expr)
    kw = binding._dinfo['kw']
    assert kw['__arg0'] is p.param.a
    assert list(kw.values()) == resolve_ref(expr)
    assert list(bind(abs, expr)._dinfo['kw']) == ['__arg0_arg___arg0', '__arg0_arg___arg1']
    with pytest.raises(TypeError):
        kw['__arg0'] = p.param.b


@pytest.mark.parametrize('kind', ['rx', 'bind', 'depends'])
def test_dependency_values_across_redefine(p, kind):
    """An iterator sees one set of dependencies, but the view stays live."""
    expr = p.param.a.rx() + p.param.b
    if kind == 'rx':
        values = transform_reference(expr)._dinfo['kw'].values()
    elif kind == 'bind':
        values = bind(abs, bind(abs, expr))._dinfo['kw'].values()
    else:
        @param.depends(expr)
        def f(value):
            return value

        values = f._dinfo['dependencies']

    before = resolve_ref(expr)
    it = iter(values)
    assert next(it) is p.param.a
    expr.rx.redefine(p.param.b.rx())
    assert list(it) == before[1:]
    assert list(values) == resolve_ref(expr)
    assert p.param.a not in values


def test_dependency_items_across_redefine(p):
    """A nested binding's items iterator keeps the keys and values it started with."""
    expr = p.param.a.rx() + p.param.b
    kw = bind(abs, bind(abs, expr))._dinfo['kw']
    items = kw.items()
    before = list(items)
    it = iter(items)
    assert next(it) == before[0]
    expr.rx.redefine(p.param.b.rx())
    assert list(it) == before[1:]
    assert dict(items) == dict(kw)
    assert list(dict(items).values()) == resolve_ref(expr)


def test_dependencies_method(p):
    assert (rx(p.total) * 2).rx.dependencies == (p.param.a, p.param.b)


def test_dependencies_ref_in_operation_args(p):
    root = rx(1)
    assert (root + p.param.b).rx.dependencies == (root._wrapper.param.object, p.param.b)


def test_dependencies_allow_refs_stops_at_owner(p):
    r = R(value=p.param.a)
    assert (r.param.value.rx() + 1).rx.dependencies == (r.param.value,)


def test_dependencies_nested_bind(p):
    inner = bind(lambda a: a + 1, p.param.a)
    outer = bind(lambda x, b: x * b, inner, p.param.b)
    assert rx(outer).rx.dependencies == (p.param.a, p.param.b)


def test_dependencies_where_reports_trigger_not_branch(p):
    cond = p.param.a.rx() > 0
    deps = cond.rx.where(p.param.b, 0).rx.dependencies
    # The condition's override channel is an upstream trigger, so it stays.
    assert deps[:2] == (p.param.a, cond._override_channel.param.value)
    assert len(deps) == 3
    assert type(deps[2].owner).__name__ == 'Trigger'
    assert p.param.b not in deps


def test_dependencies_excludes_own_override_channel(p):
    node = p.param.a.rx() + 1
    assert resolve_ref(node) == [p.param.a, node._override_channel.param.value]
    assert node.rx.dependencies == (p.param.a,)


def test_dependencies_unchanged_by_override(p):
    expr = p.param.a.rx() + 1
    expr.rx.overrides[0] = p.param.b
    assert expr.rx.dependencies == (p.param.a,)
    p.b = 10
    assert expr.rx.value == 11


def test_dependencies_async_bind_runs_nothing(p):
    calls = []

    async def record(a):
        calls.append(a)
        return a

    f = bind(record, p.param.a)
    before = _watcher_count(p, 'a')

    async def read():
        for _ in range(3):
            assert f.rx.dependencies == (p.param.a,)
        await asyncio.sleep(0)

    asyncio.run(read())
    gc.collect()
    assert _watcher_count(p, 'a') == before
    p.a = 5
    assert calls == []
    assert _watcher_count(p, 'a') == before


def test_dependencies_dynamic_does_not_sample():
    samples = []

    def gen():
        samples.append(1)
        return len(samples)

    class D(param.Parameterized):
        x = param.Dynamic(default=gen)

    d = D()
    count = len(samples)
    before = _watcher_count(d, 'x')
    for _ in range(3):
        assert d.param.x.rx.dependencies == (d.param.x,)
    gc.collect()
    assert len(samples) == count
    assert _watcher_count(d, 'x') == before
    d.x = 3
    assert _watcher_count(d, 'x') == before
