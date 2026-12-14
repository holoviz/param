"""Public introspection on the ``.rx`` accessor."""

import asyncio
import gc

import param
import pytest

from param.parameterized import resolve_ref, resolve_value, transform_reference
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


def test_bind_method_dependency_view_follows_subobject(p):
    class Parent(param.Parameterized):
        sub = param.ClassSelector(class_=P)

        @param.depends('sub.a')
        def value(self):
            return self.sub.a

    parent = Parent(sub=p)
    bound = bind(lambda value: value * 10, parent.value)
    assert bound() == 10
    assert isinstance(bound._dinfo, dict)
    info = dict(bound._dinfo)
    assert info.get('watch') is False
    assert info.get('dependencies') == ()
    kw = info['kw']
    snapshot = dict(kw)
    assert snapshot == {'__arg0_arg0': p.param.a}
    parent.sub = P(a=3)
    assert bound() == 30
    assert resolve_ref(bound) == [parent.sub.param.a]
    assert kw['__arg0_arg0'] is parent.sub.param.a
    assert snapshot['__arg0_arg0'] is p.param.a


def test_bind_nested_dependency_names(p):
    @param.depends(p.param.a, b=p.param.b)
    def add(a, b):
        return a + b

    inner = bind(abs, p.param.a)
    bound = bind(lambda *args, **kw: (args, kw), inner, add, x=inner, y=add, z=p.param.b)
    kw = bound._dinfo['kw']
    assert list(kw.items()) == [
        ('__arg0_arg___arg0', p.param.a), ('__arg1_arg0', p.param.a),
        ('__arg1_arg_b', p.param.b), ('__kwarg_x___arg0', p.param.a),
        ('__kwarg_y_arg0', p.param.a), ('__kwarg_y_b', p.param.b), ('z', p.param.b),
    ]
    with pytest.raises(TypeError):
        kw['z'] = p.param.a


def test_bind_function_dependency_keeps_name(p):
    inner = bind(pow, p.param.a)
    outer = bind(inner, 2)
    assert outer._dinfo['kw']['__fn'] is p.param.a
    assert resolve_value(outer) == 1


def test_rx_binding_dependency_view(p):
    expr = rx(p.param.a)
    binding = transform_reference(expr)
    kw = binding._dinfo['kw']
    assert kw['__arg0'] is p.param.a
    assert list(kw.values()) == resolve_ref(expr)
    assert list(bind(abs, expr)._dinfo['kw']) == ['__arg0_arg___arg0', '__arg0_arg___arg1']
    with pytest.raises(TypeError):
        kw['__arg0'] = p.param.b


def test_output_updates_live_dependency_info_in_place(p):
    bound = bind(abs, p.param.a)
    info = bound._dinfo
    output = param.output(value=param.Number)(bound)
    assert output._dinfo is info
    assert info['outputs'][0][0] == 'value'
    assert info['kw']['__arg0'] is p.param.a


def test_depends_on_references_passes_values_not_flattened_parameters(p):
    expr = p.param.a.rx() + 1
    double = bind(lambda b: 2 * b, p.param.b)

    @param.depends(expr, y=double)
    def add(x, y):
        return x + y

    assert resolve_value(add) == 6
    assert list(add._dinfo['dependencies']) == resolve_ref(expr)
    derived = rx(add)
    assert derived.rx.value == 6
    bound = bind(abs, add)
    assert bound() == 6
    p.a = 3
    p.b = 4
    assert resolve_value(bound) == derived.rx.value == 12
    assert resolve_ref(bound) == [*resolve_ref(expr), p.param.b]
    assert all(isinstance(dep, param.Parameter) for dep in add._dinfo['kw'].values())
    assert list(bound._dinfo['kw'].values()) == resolve_ref(bound)


def test_depends_reference_expansion_does_not_reuse_argument_names(p):
    expr = p.param.a.rx() + 1

    @param.depends(x=expr, y=p.param.b)
    def add(x, y):
        return x + y

    kw = add._dinfo['kw']
    assert kw['__kwarg_x'] is p.param.a
    assert kw['y'] is p.param.b
    assert 'x' not in kw
    assert list(kw.values()) == resolve_ref(add)
    assert resolve_value(add) == 4


def test_depends_on_bind_has_no_key_named_after_the_argument(p):
    @param.depends(x=bind(abs, p.param.a))
    def f(x):
        return x

    assert list(f._dinfo['kw']) == ['__kwarg_x']


def test_depends_string_specs_survive_next_to_references(p):
    class Q(param.Parameterized):
        a = param.Number(1)

        @param.depends('a', p.param.b.rx() + 1)
        def method(self):
            return self.a

    deps = list(Q.method._dinfo['dependencies'])
    assert deps[0] == 'a'
    assert p.param.b in deps


def test_depends_dotted_method_reference_follows_subobject(p):
    class Parent(param.Parameterized):
        sub = param.ClassSelector(class_=P)

        @param.depends('sub.a')
        def value(self):
            return self.sub.a

    parent = Parent(sub=p)

    @param.depends(x=parent.value)
    def f(x):
        return x

    view = f._dinfo['kw']
    assert list(view.values()) == [p.param.a]
    parent.sub = P(a=3)
    assert list(view.values()) == [parent.sub.param.a]


def test_bind_async_nested_reference_uses_values_at_scheduling_time(p):
    inner = bind(lambda a: a * 10, p.param.a)

    async def outer(x):
        return x

    bound = bind(outer, inner)
    p.a = 2
    assert asyncio.run(bound()) == 20


def test_depends_on_bound_function_positional(p):
    @param.depends(bind(abs, p.param.a))
    def increment(value):
        return value + 1

    assert resolve_value(increment) == 2


def test_bind_nested_reference_runs_once(p):
    calls = []
    inner = bind(lambda a: calls.append(a) or a, p.param.a)
    outer = bind(abs, inner, watch=True)
    assert resolve_value(outer) == 1
    p.a = 3
    assert calls == [1, 3]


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


def test_depends_bound_function_followed_by_parameters_is_wrapped(p):
    bound = bind(lambda: 1)
    wrapped = param.depends(bound, p.param.b)
    assert wrapped._dinfo['kw'] == {} and list(wrapped._dinfo['dependencies']) == [p.param.b]
