import copy
import inspect
import pickle
import threading
import warnings

import pytest

import param


class _PickleablePostInit(param.Parameterized):
    value = param.Integer(default=1)

    def __post_init__(self):
        self.calls = getattr(self, "calls", 0) + 1


class TestMissingSuperInitWarning:
    def test_single_subclass_without_super_warns(self):
        class MissingSuper(param.Parameterized):
            x = param.Integer(default=1)

            def __init__(self, y=2):
                self.y = y

        with pytest.warns(UserWarning, match=r"MissingSuper\.__init__ did not call super\(\)\.__init__"):
            inst = MissingSuper(y=3)
        assert inst.y == 3

        with pytest.warns(UserWarning, match=r"Accessing '\.param' on an uninitialized MissingSuper instance"):
            _ = inst.param

    def test_multilevel_inheritance_warns_once_for_outermost_class(self):
        class BaseNoSuper(param.Parameterized):
            def __init__(self, a):
                self.a = a

        class ChildCallsBase(BaseNoSuper):
            def __init__(self, a, b):
                super().__init__(a)
                self.b = b

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            inst = ChildCallsBase(1, 2)

        assert inst.a == 1
        assert inst.b == 2
        assert len(caught) == 1
        assert "ChildCallsBase.__init__ did not call super().__init__" in str(caught[0].message)

    def test_mixin_with_super_init_not_reaching_parameterized_warns(self):
        class Mixin:
            def __init__(self, extra=0):
                self.extra = extra

        class Sub(param.Parameterized, Mixin):
            def __init__(self, extra=0):
                Mixin.__init__(self, extra=extra)

        with pytest.warns(UserWarning, match=r"Sub\.__init__ did not call super\(\)\.__init__"):
            inst = Sub(extra=5)
        assert inst.extra == 5

    def test_exception_before_super_does_not_warn(self):
        class FailingInit(param.Parameterized):
            def __init__(self):
                raise ValueError("boom")

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with pytest.raises(ValueError, match="boom"):
                FailingInit()
        assert caught == []

    def test_class_param_access_does_not_warn(self):
        class MissingSuper(param.Parameterized):
            x = param.Integer(default=1)

            def __init__(self):
                pass

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            _ = MissingSuper.param
        assert caught == []

    def test_param_access_before_super_inside_init_does_not_warn(self):
        class EarlyAccess(param.Parameterized):
            x = param.Integer(default=1)

            def __init__(self, **params):
                objs = self.param.objects(instance="existing")
                assert "x" in objs
                super().__init__(**params)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            EarlyAccess()
        assert caught == []

    def test_proper_super_init_emits_no_warning(self):
        class Good(param.Parameterized):
            x = param.Integer(default=1)

            def __init__(self, y=2, **params):
                super().__init__(**params)
                self.y = y

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            inst = Good(y=4, x=9)
        assert caught == []
        assert inst.x == 9
        assert inst.y == 4


class TestPostInit:
    def test_post_init_runs_with_initialized_params(self):
        class WithPostInit(param.Parameterized):
            a = param.Integer(default=2)
            b = param.List(default_factory=lambda: [1, 2])

            def __post_init__(self):
                self.summary = (self.a, list(self.b), self.param["a"].default)

        inst = WithPostInit(a=7)
        assert inst.summary == (7, [1, 2], 2)

    def test_post_init_runs_once_in_multilevel_init_hierarchy(self):
        events = []

        class Parent(param.Parameterized):
            x = param.Integer(default=1)

            def __init__(self, **params):
                events.append("parent_init_start")
                super().__init__(**params)
                events.append("parent_init_end")

            def __post_init__(self):
                events.append(("parent_post_init", self.x))

        class Child(Parent):
            y = param.Integer(default=2)

            def __init__(self, **params):
                events.append("child_init_start")
                super().__init__(**params)
                events.append("child_init_end")

            def __post_init__(self):
                super().__post_init__()
                events.append(("child_post_init", self.x, self.y))

        Child(x=10, y=20)
        assert events == [
            "child_init_start",
            "parent_init_start",
            "parent_init_end",
            "child_init_end",
            ("parent_post_init", 10),
            ("child_post_init", 10, 20),
        ]

    def test_grandchild_post_init_with_inherited_wrapped_init(self):
        class Base(param.Parameterized):
            x = param.Integer(default=1)

            def __init__(self, **params):
                super().__init__(**params)

        class Sub(Base):
            def __post_init__(self):
                self.computed = self.x * 10

        assert Sub(x=3).computed == 30

    def test_post_init_not_called_when_super_omitted(self):
        called = False

        class Bad(param.Parameterized):
            def __init__(self):
                pass

            def __post_init__(self):
                nonlocal called
                called = True

        with pytest.warns(UserWarning, match=r"Bad\.__init__ did not call super\(\)\.__init__"):
            Bad()
        assert not called

    def test_post_init_exception_propagates(self):
        class FailingPostInit(param.Parameterized):
            def __post_init__(self):
                raise RuntimeError("post init error")

        with pytest.raises(RuntimeError, match="post init error"):
            FailingPostInit()

    def test_post_init_with_depends_on_init(self):
        log = []

        class Reactive(param.Parameterized):
            a = param.Integer(default=5)

            @param.depends("a", watch=True, on_init=True)
            def _on_a(self):
                log.append(("dep", self.a))

            def __post_init__(self):
                log.append(("post_init", self.a))

        Reactive(a=9)
        assert log == [("dep", 9), ("post_init", 9)]

    def test_nested_construction_runs_both_post_inits(self):
        class Inner(param.Parameterized):
            v = param.Integer(default=1)

            def __post_init__(self):
                self.ready = True

        class Outer(param.Parameterized):
            def __init__(self, **params):
                super().__init__(**params)
                self.inner = Inner(v=42)

            def __post_init__(self):
                self.outer_ready = self.inner.ready and self.inner.v == 42

        outer = Outer()
        assert outer.outer_ready is True

    def test_parameterized_function_is_unaffected(self):
        class Add(param.ParameterizedFunction):
            a = param.Integer(default=1)
            b = param.Integer(default=2)

            def __call__(self, **params):
                p = param.ParamOverrides(self, params)
                return p.a + p.b

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert Add(a=3, b=4) == 7
        assert caught == []

    def test_copy_deepcopy_and_pickle_do_not_rerun_post_init(self):
        inst = _PickleablePostInit(value=12)
        assert inst.calls == 1

        shallow = copy.copy(inst)
        deep = copy.deepcopy(inst)
        unpickled = pickle.loads(pickle.dumps(inst))

        assert shallow.calls == 1
        assert deep.calls == 1
        assert unpickled.calls == 1

    def test_thread_safety(self):
        errors = []
        results = []

        class Worker(param.Parameterized):
            tid = param.Integer()

            def __post_init__(self):
                results.append(self.tid)

        def run(i):
            try:
                Worker(tid=i)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=run, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert sorted(results) == list(range(20))


class TestSignatureParity:
    def test_signatures_preserved_across_init_patterns(self):
        class Plain(param.Parameterized):
            a = param.Integer(default=1)

        class PostInitOnly(param.Parameterized):
            a = param.Integer(default=1)

            def __post_init__(self):
                pass

        class CustomInit(param.Parameterized):
            a = param.Integer(default=1)

            def __init__(self, x, *, y=2, **params):
                super().__init__(**params)
                self.x = x
                self.y = y

        class VarArgsInit(param.Parameterized):
            def __init__(self, *args, **kwargs):
                super().__init__(**kwargs)

        class NoSuperInit(param.Parameterized):
            def __init__(self, x=1):
                self.x = x

        assert str(inspect.signature(Plain)) == "(*, a, name)"
        assert str(inspect.signature(PostInitOnly)) == "(*, a, name)"
        assert str(inspect.signature(CustomInit)) == "(x, *, y=2, **params)"
        assert str(inspect.signature(VarArgsInit)) == "(*args, **kwargs)"
        assert str(inspect.signature(NoSuperInit)) == "(x=1)"
