"""Unit tests for checking the API defended to create custom Parameters."""

import copy
import inspect
import pickle

import param
import pytest

from .utils import check_defaults


@pytest.fixture
def custom_parameter():
    class CustomParameter(param.Parameter):
        def __init__(self, default='custom', **params):
            super().__init__(default=default, **params)

    return CustomParameter


@pytest.fixture
def custom_parameter_with_slot():
    class CustomParameter(param.Parameter):

        __slots__ = ['foo', 'bar']

        def __init__(self, default='custom', foo=True, bar=None, **params):
            super().__init__(default=default,  **params)
            self.foo = foo
            self.bar = bar

    return CustomParameter



def _check_simple_defaults(param):
    assert param.default == 'custom'
    assert param.allow_None is False


def _check_slot_defaults(param):
    assert param.default == 'custom'
    assert param.allow_None is False
    assert param.foo is True
    assert param.bar is None


def test_customparam_defaults_unbound(custom_parameter):
    c = custom_parameter()

    check_defaults(c, label=None)
    _check_simple_defaults(c)


def test_customparam_defaults_class(custom_parameter):
    class P(param.Parameterized):
        c = custom_parameter()

    check_defaults(P.param.c, label='C')
    _check_simple_defaults(P.param.c)


def test_customparam_defaults_inst(custom_parameter):
    class P(param.Parameterized):
        c = custom_parameter()

    p = P()

    check_defaults(p.param.c, label='C')
    _check_simple_defaults(p.param.c)


def test_customparam_slot_defaults_unbound(custom_parameter_with_slot):
    c = custom_parameter_with_slot()

    check_defaults(c, label=None)
    _check_slot_defaults(c)


def test_customparam_slot_defaults_class(custom_parameter_with_slot):
    class P(param.Parameterized):
        c = custom_parameter_with_slot()

    check_defaults(P.param.c, label='C')
    _check_slot_defaults(P.param.c)


def test_customparam_slot_defaults_inst(custom_parameter_with_slot):
    class P(param.Parameterized):
        c = custom_parameter_with_slot()

    p = P()

    check_defaults(p.param.c, label='C')
    _check_slot_defaults(p.param.c)


def test_customparam_inheritance(custom_parameter_with_slot):
    class A(param.Parameterized):
        c = param.Parameter(doc='foo')

    class B(A):
        c = custom_parameter_with_slot()

    assert B.param.c.doc == 'foo'
    assert B().param.c.doc == 'foo'


def test_customparam_inheritance_override(custom_parameter_with_slot):
    class A(param.Parameterized):
        c = param.Parameter(doc='foo')

    class B(A):
        c = custom_parameter_with_slot(doc='bar')

    assert B.param.c.doc == 'bar'
    assert B().param.c.doc == 'bar'


def test_bound_parameter_reads_bypass_python_getattribute():
    assert param.Number.__getattribute__ is object.__getattribute__


class Redecl(param.Number):
    __slots__ = ['bounds']


def test_redeclared_bounds_slot():
    """Explicit bounds in a redeclared slot survive binding and pickling."""
    class Parent(param.Parameterized):
        x = param.Number(1.0, bounds=(0, 10))

    class Child(Parent):
        x = Redecl(2.0, bounds=(0, 3))

    assert Child.param.x.bounds == (0, 3)
    assert pickle.loads(pickle.dumps(Redecl(1.0, bounds=(0, 3)))).bounds == (0, 3)


@pytest.mark.parametrize('parameter', [param.Number, param.Integer, param.Range])
def test_omitted_constraints_during_validation(parameter):
    """Reading a default before binding must not override inherited constraints."""
    original = parameter()
    duplicate = copy.copy(original)
    assert original.bounds is duplicate.bounds is None
    object.__setattr__(duplicate, 'bounds', None)

    class Parent(param.Parameterized):
        a = parameter(bounds=(0, 10))
        b = parameter(bounds=(0, 10))

    class Child(Parent):
        a = original
        b = duplicate

    assert Child.param.a.bounds == (0, 10)
    assert Child.param.b.bounds is None


@pytest.mark.parametrize(('parameter', 'value'), [(param.Number, 2), (param.Range, (0, 2))])
def test_constraint_set_before_super_init(parameter, value):
    """Subclass validation must see constraints assigned before super().__init__()."""
    class Custom(parameter):
        def __init__(self):
            self.bounds = (0, 1)
            super().__init__(value)

    with pytest.raises(ValueError, match='must be .*not 2'):
        Custom()


def test_plain_slots_before_and_after_binding():
    """Validation in a subclass can read defaults before the Parameter has a name."""
    class Count(param.Number):
        _slot_defaults = dict(param.Number._slot_defaults, default=2, step=1)

    count = Count()
    assert count.default == inspect.signature(Count).parameters['default'].default == 2
    assert count.step == inspect.signature(Count).parameters['step'].default == 1
    assert count.bounds is None

    class Parent(param.Parameterized):
        n = Count(4, bounds=(0, 10), step=2, doc='count')

    class Child(Parent):
        n = count

    class Grandchild(Child):
        n = Count(step=1, doc=None)

    assert Child.param.n.step == 2
    assert Grandchild.param.n.step == 1
    assert Grandchild.param.n.doc is None
    assert Grandchild.param.n.bounds == (0, 10)
    assert repr(Grandchild(name='test')) == "Grandchild(n=4, name='test')"


@pytest.mark.parametrize(('step', 'expected'), [(0.25, 0.25), (None, None), (param.Undefined, 1)])
def test_direct_slot_write_after_init(step, expected):
    """Custom Parameters may bypass __setattr__ when initializing their slots."""
    class CustomNumber(param.Number):
        def __init__(self):
            super().__init__()
            object.__setattr__(self, 'step', step)

    class Parent(param.Parameterized):
        x = param.Number(step=1)

    class Child(Parent):
        x = CustomNumber()

    assert Child.param.x.step == expected


def test_custom_parameter_new():
    class CustomNumber(param.Number):
        def __new__(cls):
            return object.__new__(cls)

    n = CustomNumber()
    assert n.default == 0

    class P(param.Parameterized):
        x = n

    assert P.x == 0


def test_reset_instantiate_before_binding():
    n = param.Number(instantiate=True)
    n.instantiate = param.Undefined
    assert n.instantiate is False

    class P(param.Parameterized):
        x = n

    assert P.param.x.instantiate is False
    assert P().x == 0


def test_computed_slot_default_before_binding():
    """The input to a computed default can be assigned later in the constructor."""
    class Scaled(param.Number):
        __slots__ = ['scale']
        _slot_defaults = dict(param.Number._slot_defaults, scale=lambda p: p.step * 2)

        def __init__(self):
            self.scale = param.Undefined
            super().__init__(step=3)

    n = Scaled()
    assert n.scale == 6
    n.scale = 10
    n.scale = param.Undefined
    n.step = 4
    assert n.scale == 8

    class P(param.Parameterized):
        x = n

    assert P.param.x.scale == 8


@pytest.mark.parametrize('copier', [copy.copy, copy.deepcopy])
def test_unbound_slot_assignment_after_copy(copier):
    """Assigning the default explicitly must override inheritance only on the copy."""
    class Parent(param.Parameterized):
        a = param.Number(3, step=2)
        b = param.Number(3, step=2)

    original = param.Number()
    duplicate = copier(original)
    duplicate.step = None

    class Child(Parent):
        a = original
        b = duplicate

    assert Child.a == Child.b == 3
    assert Child.param.a.step == 2
    assert Child.param.b.step is None


def test_inheritance_parameter_attribute_without_default():

    class CustomParameter(param.Parameter):

        __slots__ = ['foo']

        # foo has no default value defined in _slot_defaults

        def __init__(self, foo=param.Undefined, **params):
            super().__init__(**params)
            self.foo = foo
            if self.foo == 'bar':
                pass

    with pytest.raises(
        KeyError,
        match="Slot 'foo' on unbound parameter 'CustomParameter' has no default value defined in `_slot_defaults`"
    ):
        CustomParameter()
