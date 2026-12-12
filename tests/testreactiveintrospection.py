"""Public introspection and structure-change hooks on the ``.rx`` accessor."""
import gc

import param
import pytest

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


def test_on_redefine_fires_for_node_and_downstream(p):
    root = p.param.a.rx()
    child = root + 1
    grandchild = child * 2
    calls = []
    root.rx.on_redefine(calls.append)
    grandchild.rx.on_redefine(calls.append)
    child._notify_structure_change()
    assert calls == [grandchild]
    root._notify_structure_change()
    assert calls[0] is grandchild and sorted(map(id, calls[1:])) == sorted([id(root), id(grandchild)])


def test_on_redefine_not_on_value_change(p):
    expr = p.param.a.rx() + 1
    calls = []
    expr.rx.on_redefine(calls.append)
    p.a = 5
    assert expr.rx.value == 6
    assert calls == []


def test_on_redefine_once_per_batch(p):
    root = p.param.a.rx()
    expr = root + p.param.b.rx()
    calls = []
    expr.rx.on_redefine(calls.append)
    with param.batch():
        root._notify_structure_change()
        expr._notify_structure_change()
        root._notify_structure_change()
        assert calls == []
    assert calls == [expr]


def test_on_redefine_unregister(p):
    expr = p.param.a.rx() + 1
    calls = []
    handle = expr.rx.on_redefine(calls.append)
    expr._notify_structure_change()
    handle.unregister()
    handle.unregister()
    expr._notify_structure_change()
    assert calls == [expr]


def test_on_redefine_bound_method_held_weakly(p):
    expr = p.param.a.rx() + 1
    calls = []

    class Listener:
        def cb(self, node):
            calls.append(node)

    listener = Listener()
    expr.rx.on_redefine(listener.cb)
    expr._notify_structure_change()
    assert calls == [expr]
    del listener
    gc.collect()
    expr._notify_structure_change()
    assert calls == [expr]
    assert not expr._redefine_handles


def test_on_redefine_plain_function_held_strongly(p):
    expr = p.param.a.rx() + 1
    calls = []

    def make():
        def cb(node):
            calls.append(node)
        return cb

    expr.rx.on_redefine(make())
    gc.collect()
    expr._notify_structure_change()
    assert calls == [expr]
