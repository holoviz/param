"""
Unit test for object selector parameters.

Originally implemented as doctests in Topographica in the file
testEnumerationParameter.txt
"""
import re
import unittest

from collections import OrderedDict

import param
import pytest

from .utils import check_defaults

try:
    import numpy as np
except ModuleNotFoundError:
    np = None

opts=dict(A=[1,2],B=[3,4],C=dict(a=1,b=2))


class TestSelectorParameters(unittest.TestCase):

    def setUp(self):
        super().setUp()
        class P(param.Parameterized):
            e = param.Selector(objects=[5,6,7])
            f = param.Selector(default=10)
            h = param.Selector(default=None)
            g = param.Selector(objects=[7,8])
            i = param.Selector(default=7, objects=[9], check_on_set=False)
            s = param.Selector(default=3, objects=OrderedDict(one=1,two=2,three=3))
            p = param.Selector(default=3, objects=dict(one=1,two=2,three=3))
            d = param.Selector(default=opts['B'], objects=opts)

        self.P = P

    def _check_defaults(self, p):
        assert p.default is None
        assert p.allow_None is None
        assert p.objects == []
        assert p.compute_default_fn is None
        assert p.check_on_set is False
        assert p.names == {}

    def test_defaults_class(self):
        class P(param.Parameterized):
            s = param.Selector()

        check_defaults(P.param.s, label='S')
        self._check_defaults(P.param.s)

    def test_defaults_inst(self):
        class P(param.Parameterized):
            s = param.Selector()

        p = P()

        check_defaults(p.param.s, label='S')
        self._check_defaults(p.param.s)

    def test_defaults_unbound(self):
        s = param.Selector()

        check_defaults(s, label=None)
        self._check_defaults(s)

    def test_unbound_default_inferred(self):
        s = param.Selector(objects=[0, 1, 2])

        assert s.default == 0

    def test_unbound_default_explicit(self):
        s = param.Selector(default=1, objects=[0, 1, 2])

        assert s.default == 1

    def test_unbound_default_check_on_set_inferred(self):
        s1 = param.Selector(objects=[0, 1, 2])
        s2 = param.Selector(objects=[])
        s3 = param.Selector(objects={})
        s4 = param.Selector()

        assert s1.check_on_set is True
        assert s2.check_on_set is False
        assert s3.check_on_set is False
        assert s4.check_on_set is False

    def test_unbound_default_check_on_set_explicit(self):
        s1 = param.Selector(check_on_set=True)
        s2 = param.Selector(check_on_set=False)

        assert s1.check_on_set is True
        assert s2.check_on_set is False

    def test_set_object_constructor(self):
        p = self.P(e=6)
        self.assertEqual(p.e, 6)

    def test_allow_None_is_None(self):
        p = self.P()
        assert p.param.e.allow_None is None
        assert p.param.f.allow_None is None
        assert p.param.g.allow_None is None
        assert p.param.h.allow_None is None
        assert p.param.i.allow_None is None
        assert p.param.s.allow_None is None
        assert p.param.d.allow_None is None

    def test_allow_None_set_and_behavior_class(self):
        class P(param.Parameterized):
            a = param.Selector(objects=dict(a=1), allow_None=True)
            b = param.Selector(objects=dict(a=1), allow_None=False)
            c = param.Selector(default=1, objects=dict(a=1), allow_None=True)
            d = param.Selector(default=1, objects=dict(a=1), allow_None=False)

        assert P.param.a.allow_None is True
        assert P.param.b.allow_None is False
        assert P.param.c.allow_None is True
        assert P.param.d.allow_None is False

        P.a = None
        assert P.a is None
        with pytest.raises(
            ValueError,
            match=re.escape(r"Selector parameter 'P.b' does not accept None; valid options include: '[1]'")
        ):
            P.b = None
        P.c = None
        assert P.c is None
        with pytest.raises(ValueError):
            P.d = None

    def test_allow_None_set_and_behavior_instance(self):
        class P(param.Parameterized):
            a = param.Selector(objects=dict(a=1), allow_None=True)
            b = param.Selector(objects=dict(a=1), allow_None=False)
            c = param.Selector(default=1, objects=dict(a=1), allow_None=True)
            d = param.Selector(default=1, objects=dict(a=1), allow_None=False)

        p = P()

        assert p.param.a.allow_None is True
        assert p.param.b.allow_None is False
        assert p.param.c.allow_None is True
        assert p.param.d.allow_None is False

        p.a = None
        assert p.a is None
        with pytest.raises(ValueError):
            p.b = None
        p.c = None
        assert p.c is None
        with pytest.raises(ValueError):
            p.d = None

    def test_autodefault(self):
        class P(param.Parameterized):
            o1 = param.Selector(objects=[6, 7])
            o2 = param.Selector(objects={'a': 1, 'b': 2})

        assert P.o1 == 6
        assert P.o2 == 1

        p = P()

        assert p.o1 == 6
        assert p.o2 == 1

    def test_get_range_list(self):
        r = self.P.param['g'].get_range()
        self.assertEqual(r['7'],7)
        self.assertEqual(r['8'],8)

    def test_get_range_ordereddict(self):
        r = self.P.param['s'].get_range()
        self.assertEqual(r['one'],1)
        self.assertEqual(r['two'],2)

    def test_get_range_dict(self):
        r = self.P.param['p'].get_range()
        self.assertEqual(r['one'],1)
        self.assertEqual(r['two'],2)

    def test_get_range_mutable(self):
        r = self.P.param['d'].get_range()
        self.assertEqual(r['A'],opts['A'])
        self.assertEqual(r['C'],opts['C'])
        self.d=opts['A']
        self.d=opts['C']
        self.d=opts['B']

    def test_set_object_outside_bounds(self):
        p = self.P(e=6)
        try:
            p.e = 9
        except ValueError:
            pass
        else:
            raise AssertionError("Object set outside range.")

    def test_set_object_setattr(self):
        p = self.P(e=6)
        p.f = 9
        self.assertEqual(p.f, 9)
        p.g = 7
        self.assertEqual(p.g, 7)
        p.i = 12
        self.assertEqual(p.i, 12)


    def test_set_object_not_None(self):
        p = self.P(e=6)
        p.g = 7
        try:
            p.g = None
        except ValueError:
            pass
        else:
            raise AssertionError("Object set outside range.")

    def test_set_object_setattr_post_error(self):
        p = self.P(e=6)
        p.f = 9
        self.assertEqual(p.f, 9)
        p.g = 7
        try:
            p.g = None
        except ValueError:
            pass
        else:
            raise AssertionError("Object set outside range.")

        self.assertEqual(p.g, 7)
        p.i = 12
        self.assertEqual(p.i, 12)

    def test_initialization_out_of_bounds(self):
        try:
            class Q(param.Parameterized):
                q = param.Selector(default=5, objects=[4])
        except ValueError:
            pass
        else:
            raise AssertionError("Selector created outside range.")


    def test_initialization_no_bounds(self):
        try:
            class Q(param.Parameterized):
                q = param.Selector(default=5, objects=10)
        except TypeError:
            pass
        else:
            raise AssertionError("Selector created without range.")

    def test_check_on_set_on_init_unbound(self):

        i = param.Selector(default=7, objects=[9], check_on_set=False)
        h = param.Selector(default=None)

        assert i.objects == [9, 7]
        assert h.objects == []

    @pytest.mark.xfail(raises=AssertionError)
    def test_check_on_set_on_init_unbound_unsupported(self):
        # Tricky to update the objects to contain the default on an unbound
        # Selector as in that case the objects is always an empty list, that
        # is returned by the objects factory.

        f = param.Selector(default=10)

        assert f.objects == [10]

    def test_check_on_set_on_init_class(self):

        assert self.P.param.i.objects == [9, 7]
        assert self.P.param.f.objects == [10]
        assert self.P.param.h.objects == []

    def test_check_on_set_on_init_instance(self):

        p = self.P()

        assert p.param.i.objects == [9, 7]
        assert p.param.f.objects == [10]
        assert p.param.h.objects == []

    def test_check_on_set_defined(self):
        class P(param.Parameterized):
            o1 = param.Selector(check_on_set=True)
            o2 = param.Selector(check_on_set=False)

        assert P.param.o1.check_on_set is True
        assert P.param.o2.check_on_set is False

        p = P()

        assert p.param.o1.check_on_set is True
        assert p.param.o2.check_on_set is False

    def test_check_on_set_empty_objects(self):
        class P(param.Parameterized):
            o = param.Selector()

        assert P.param.o.check_on_set is False

        p = P()

        assert p.param.o.check_on_set is False

    def test_check_on_set_else(self):
        class P(param.Parameterized):
            o = param.Selector(objects=[0, 1])

        assert P.param.o.check_on_set is True

        p = P()

        assert p.param.o.check_on_set is True

    def test_inheritance_behavior1(self):
        class A(param.Parameterized):
            p = param.Selector()

        class B(A):
            p = param.Selector()

        assert B.param.p.default is None
        assert B.param.p.objects == []
        assert B.param.p.check_on_set is False

        b = B()

        assert b.param.p.default is None
        assert b.param.p.objects == []
        assert b.param.p.check_on_set is False

    def test_inheritance_behavior2(self):
        class A(param.Parameterized):
            p = param.Selector(objects=[0, 1])

        class B(A):
            p = param.Selector()

        assert B.param.p.objects == [0, 1]
        assert B.param.p.default == 0
        assert B.param.p.check_on_set is True

        b = B()

        assert b.param.p.objects == [0, 1]
        assert b.param.p.default == 0
        assert b.param.p.check_on_set is True

    def test_inheritance_behavior3(self):
        class A(param.Parameterized):
            p = param.Selector(default=1, objects=[0, 1])

        class B(A):
            p = param.Selector()

        assert B.param.p.objects == [0, 1]
        assert B.param.p.default == 1
        assert B.param.p.check_on_set is True

        b = B()

        assert b.param.p.objects == [0, 1]
        assert b.param.p.default == 1
        assert b.param.p.check_on_set is True

    def test_inheritance_behavior4(self):
        class A(param.Parameterized):
            p = param.Selector(objects=[0, 1], check_on_set=False)

        class B(A):
            p = param.Selector()

        assert B.param.p.objects == [0, 1]
        assert B.param.p.default == 0
        assert B.param.p.check_on_set is False

        b = B()

        assert b.param.p.objects == [0, 1]
        assert b.param.p.default == 0
        assert b.param.p.check_on_set is False

    def test_inheritance_behavior5(self):
        class A(param.Parameterized):
            p = param.Selector(objects=[0, 1], check_on_set=True)

        class B(A):
            p = param.Selector()

        assert B.param.p.objects == [0, 1]
        assert B.param.p.default == 0
        assert B.param.p.check_on_set is True

        b = B()

        assert b.param.p.objects == [0, 1]
        assert b.param.p.default == 0
        assert b.param.p.check_on_set is True

    def test_inheritance_behavior6(self):
        class A(param.Parameterized):
            p = param.Selector(default=0, objects=[0, 1])

        class B(A):
            p = param.Selector(default=1)

        assert B.param.p.objects == [0, 1]
        assert B.param.p.default == 1
        assert B.param.p.check_on_set is True

        b = B()

        assert b.param.p.objects == [0, 1]
        assert b.param.p.default == 1
        assert b.param.p.check_on_set is True

    def test_inheritance_behavior7(self):
        class A(param.Parameterized):
            p = param.Selector(default=0)

        class B(A):
            p = param.Selector(default=1)

        assert B.param.p.objects == [0, 1]
        assert B.param.p.default == 1
        assert B.param.p.check_on_set is False

        b = B()

        assert b.param.p.objects == [0, 1]
        assert b.param.p.default == 1
        assert b.param.p.check_on_set is False


    def test_no_instantiate_when_constant(self):
        # https://github.com/holoviz/param/issues/287
        objs = [object(), object()]

        class A(param.Parameterized):
            p = param.Selector(default=objs[0], objects=objs, constant=True)

        a = A()
        assert a.p is objs[0]

    def test_objects_not_shared_in_class_hierarchy_1(self):
        # https://github.com/holoviz/param/issues/793

        class A(param.Parameterized):
            p = param.Selector(objects=[1, 2], check_on_set=False)

        class B(A):
            p = param.Selector(default=2)


        b = B()
        b.p = 3

        assert A.param.p.objects == [1, 2]
        assert B.param.p.objects == [1, 2]
        assert b.param.p.objects == [1, 2, 3]

    def test_objects_not_shared_in_class_hierarchy_2(self):
        # https://github.com/holoviz/param/issues/793

        class A(param.Parameterized):
            p = param.Selector()

        class B(A):
            p = param.Selector()


        b = B()
        b.p = 2

        assert A.param.p.objects == []

    def test_objects_not_shared_across_instance_class(self):
        # https://github.com/holoviz/param/issues/746

        class P(param.Parameterized):
            s = param.Selector(objects=[1, 2], check_on_set=False)

        p = P()

        p.s = 3
        assert P.param.s.objects == [1, 2]
        assert p.param.s.objects == [1, 2, 3]

        P.s = 4
        assert P.param.s.objects == [1, 2, 4]
        assert p.param.s.objects == [1, 2 ,3]


class _NoTruthValue:
    """Comparison result whose truth value is undefined, like ``pandas.NA``."""

    def __bool__(self):
        raise TypeError("boolean value of NA is ambiguous")


class _NoTruthEq:
    """Object whose ``==`` returns a result with no truth value."""

    def __eq__(self, other):
        return _NoTruthValue()

    __hash__ = object.__hash__


@pytest.mark.skipif(np is None, reason='numpy is not installed')
class TestSelectorNumpyObjects:
    # https://github.com/holoviz/param/issues/1291

    def setup_method(self):
        self.first = np.array([1, 2])
        self.second = np.array([3, 4])

    def test_set_other_object(self):
        first, second = self.first, self.second

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first, second])

        p = P()
        p.s = second
        assert p.s is second
        p.s = first
        assert p.s is first

    def test_set_other_object_class(self):
        first, second = self.first, self.second

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first, second])

        P.s = second
        assert P.s is second

    def test_default_not_first_object(self):
        first, second = self.first, self.second

        class P(param.Parameterized):
            s = param.Selector(default=second, objects=[first, second])

        assert P.s is second

    def test_object_selector_default_not_first_object(self):
        first, second = self.first, self.second

        class P(param.Parameterized):
            s = param.ObjectSelector(default=second, objects=[first, second])

        assert P.s is second

    def test_set_other_object_dict(self):
        first, second = self.first, self.second

        class P(param.Parameterized):
            s = param.Selector(default=first, objects={'first': first, 'second': second})

        p = P()
        p.s = second
        assert p.s is second

    def test_set_object_outside_bounds(self):
        first, second = self.first, self.second

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first, second])

        p = P()
        for value in (np.array([5, 6]), np.array([1, 2, 3])):
            with pytest.raises(ValueError, match="does not accept"):
                p.s = value
        assert p.s is first

    def test_set_equal_copy_outside_bounds(self):
        # An equal multi-element array that is not one of the objects is not
        # selectable: its == with an object has no truth value, so only
        # identity can match it.
        first, second = self.first, self.second

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first, second])

        p = P()
        with pytest.raises(ValueError, match="does not accept"):
            p.s = second.copy()

    def test_check_on_set_false(self):
        first, second = self.first, self.second

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first], check_on_set=False)

        p = P()
        p.s = second
        assert p.s is second
        p.s = first
        p.s = second
        objects = p.param.s.objects
        assert len(objects) == 2
        assert objects[0] is first
        assert objects[1] is second

    def test_set_equal_copy_size_one(self):
        # A size-one array's == has a truth value, so an equal copy matches.
        only = np.array([1])

        class P(param.Parameterized):
            s = param.Selector(default=only, objects=[only])

        p = P()
        p.s = np.array([1])
        with pytest.raises(ValueError, match="does not accept"):
            p.s = np.array([2])

    def test_objects_with_different_shapes(self):
        short, long = np.array([1, 2]), np.array([1, 2, 3])

        class P(param.Parameterized):
            s = param.Selector(default=short, objects=[short, long])

        p = P()
        p.s = long
        assert p.s is long


class TestSelectorNoTruthValue:

    def test_set_other_object(self):
        first, second = _NoTruthEq(), _NoTruthEq()

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first, second])

        p = P()
        p.s = second
        assert p.s is second
        with pytest.raises(ValueError, match="does not accept"):
            p.s = _NoTruthEq()

    def test_check_on_set_false(self):
        first, second = _NoTruthEq(), _NoTruthEq()

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first], check_on_set=False)

        p = P()
        p.s = second
        p.s = second
        objects = p.param.s.objects
        assert len(objects) == 2
        assert objects[1] is second

    def test_value_error_truth_value(self):
        # A result whose truth value raises ValueError, like a multi-element
        # array, also counts as not equal.
        class ValueErrorTruth:
            def __bool__(self):
                raise ValueError("ambiguous")

        class ValueErrorEq:
            def __eq__(self, other):
                return ValueErrorTruth()

            __hash__ = object.__hash__

        first, second = ValueErrorEq(), ValueErrorEq()

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first, second])

        p = P()
        p.s = second
        assert p.s is second
        with pytest.raises(ValueError, match="does not accept"):
            p.s = ValueErrorEq()


class _RaisingEq:
    """Object whose ``==`` raises, like a choice that cannot be compared."""

    def __eq__(self, other):
        raise ValueError("cannot compare")

    __hash__ = object.__hash__


class _BrokenTruthValue:
    def __bool__(self):
        raise RuntimeError("broken")


class _BrokenTruthEq:
    def __eq__(self, other):
        return _BrokenTruthValue()

    __hash__ = object.__hash__


class _AlwaysEq:
    def __eq__(self, other):
        return True

    __hash__ = object.__hash__


class _NeverEq:
    def __eq__(self, other):
        return False

    __hash__ = object.__hash__


class TestSelectorMembership:
    # Membership must behave like ``value in objects`` whenever == has a
    # truth value. https://github.com/holoviz/param/issues/1291

    def test_equal_object_matches(self):
        class P(param.Parameterized):
            s = param.Selector(default=1, objects=[1, 2])

        p = P()
        p.s = 2.0
        assert p.s == 2

    def test_object_compared_on_the_left(self):
        # ``value in objects`` evaluates ``obj == value``.
        match = _AlwaysEq()

        class P(param.Parameterized):
            s = param.Selector(default=match, objects=[match])

        p = P()
        value = _NeverEq()
        p.s = value
        assert p.s is value

    def test_identity_skips_eq(self):
        first = _RaisingEq()

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first], check_on_set=False)

        p = P()
        p.s = first
        assert p.s is first
        assert p.param.s.objects == [first]

    def test_stops_at_first_match(self):
        class P(param.Parameterized):
            s = param.Selector(default=1, objects=[1, _RaisingEq()])

        p = P()
        p.s = 1.0
        assert p.s == 1

    def test_eq_error_propagates(self):
        first = _RaisingEq()

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first])

        p = P()
        with pytest.raises(ValueError, match="cannot compare"):
            p.s = 2

    def test_eq_error_propagates_check_on_set_false(self):
        first = _RaisingEq()

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first], check_on_set=False)

        p = P()
        with pytest.raises(ValueError, match="cannot compare"):
            p.s = 2
        assert p.param.s.objects == [first]

    def test_truth_value_error_propagates(self):
        first = _BrokenTruthEq()

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first])

        p = P()
        with pytest.raises(RuntimeError, match="broken"):
            p.s = 2

    def test_compares_in_order(self):
        # Each object is compared in turn, so an earlier object whose ==
        # raises is reached before a later identical one.
        first, second = _RaisingEq(), object()

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first, second])

        p = P()
        with pytest.raises(ValueError, match="cannot compare"):
            p.s = second


@pytest.mark.skipif(np is None, reason='numpy is not installed')
class TestSelectorMembershipNumpy:
    # An error raised by == is only treated as "not equal" for two plain
    # NumPy arrays whose shapes can't be broadcast.

    def test_eq_error_against_array_propagates(self):
        first, array = _RaisingEq(), np.array([1, 2])

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first, array])

        p = P()
        with pytest.raises(ValueError, match="cannot compare"):
            p.s = array

    def test_eq_error_against_array_propagates_check_on_set_false(self):
        first = _RaisingEq()

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first], check_on_set=False)

        p = P()
        with pytest.raises(ValueError, match="cannot compare"):
            p.s = np.array([1, 2])
        assert p.param.s.objects == [first]

    def test_array_subclass_eq_error_propagates(self):
        class RaisingArray(np.ndarray):
            def __eq__(self, other):
                raise ValueError("cannot compare")

            __hash__ = None

        first = np.array([1, 2]).view(RaisingArray)
        second = np.array([1, 2, 3])

        class P(param.Parameterized):
            s = param.Selector(default=first, objects=[first, second])

        p = P()
        with pytest.raises(ValueError, match="cannot compare"):
            p.s = second
