"""Public introspection on the ``.rx`` accessor."""

import param
import pytest

from param.parameterized import resolve_ref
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


def _check(node):
    deps = node.rx.dependencies
    assert isinstance(deps, tuple)
    assert deps == tuple(node._params)
    return deps


def test_dependencies_value_root():
    node = rx(1) + 1
    _check(node)


def test_dependencies_parameter_root(p):
    deps = _check(p.param.a.rx() + p.param.b.rx())
    assert p.param.a in deps and p.param.b in deps


def test_dependencies_on_parameter_accessor(p):
    assert p.param.a.rx.dependencies == tuple(p.param.a.rx()._params)


def test_dependencies_bound_function(p):
    deps = _check(rx(bind(lambda a, b: a + b, p.param.a, p.param.b)))
    assert p.param.a in deps and p.param.b in deps


def test_dependencies_method(p):
    deps = _check(rx(p.total) * 2)
    assert p.param.a in deps and p.param.b in deps


def test_dependencies_ref_in_operation_args(p):
    deps = _check(rx(1) + p.param.b)
    assert p.param.b in deps


def test_dependencies_allow_refs_owner(p):
    r = R(value=p.param.a)
    deps = _check(r.param.value.rx() + 1)
    assert r.param.value in deps


def test_dependencies_nested_bind(p):
    inner = bind(lambda a: a + 1, p.param.a)
    outer = bind(lambda x, b: x * b, inner, p.param.b)
    deps = _check(rx(outer))
    assert p.param.a in deps and p.param.b in deps


def test_dependencies_where(p):
    cond = p.param.a.rx() > 0
    # The branches are reached through where's internal trigger, which
    # `_params` (and so `dependencies`) reports instead of `b` itself.
    deps = _check(cond.rx.where(p.param.b, 0))
    assert p.param.a in deps


def test_dependencies_excludes_override_channel(p):
    node = p.param.a.rx() + 1
    refs = resolve_ref(node)
    assert refs == [p.param.a, node._override_channel.param.value]
    assert node.rx.dependencies == (p.param.a,)
