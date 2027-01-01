"""Unit test for param.depends."""

import asyncio

import param
import pytest

from param.parameterized import _parse_dependency_spec, resolve_ref, resolve_value


@pytest.fixture
def class_name(request):
    try:
        yield request.param
    finally:
        pass


class TestDependencyParser:

    def test_parameter_value(self):
        obj, attr, what = _parse_dependency_spec('parameter')
        assert obj is None
        assert attr == 'parameter'
        assert what == 'value'

    def test_parameter_attribute(self):
        obj, attr, what = _parse_dependency_spec('parameter:constant')
        assert obj is None
        assert attr == 'parameter'
        assert what == 'constant'

    def test_subobject_parameter(self):
        obj, attr, what = _parse_dependency_spec('subobject.parameter')
        assert obj == '.subobject'
        assert attr == 'parameter'
        assert what == 'value'

    def test_subobject_parameter_attribute(self):
        obj, attr, what = _parse_dependency_spec('subobject.parameter:constant')
        assert obj == '.subobject'
        assert attr == 'parameter'
        assert what == 'constant'

    def test_sub_subobject_parameter(self):
        obj, attr, what = _parse_dependency_spec('subobject.subsubobject.parameter')
        assert obj == '.subobject.subsubobject'
        assert attr == 'parameter'
        assert what == 'value'

    def test_sub_subobject_parameter_attribute(self):
        obj, attr, what = _parse_dependency_spec('subobject.subsubobject.parameter:constant')
        assert obj == '.subobject.subsubobject'
        assert attr == 'parameter'
        assert what == 'constant'


class TestParamDependsSubclassing:

    def test_param_depends_override_depends_subset(self):

        class A(param.Parameterized):
            a = param.Parameter()
            b = param.Parameter()

            @param.depends('a', 'b', watch=True)
            def test(self):
                pass

        a = A()

        assert len(a.param.method_dependencies('test')) == 2

        class B(A):

            @param.depends('b')
            def test(self):
                pass

        b = B()

        assert len(b.param.method_dependencies('test')) == 1
        assert len(B.param._depends['watch']) == 0

    def test_param_depends_override_depends_subset_watched(self):

        class A(param.Parameterized):
            a = param.Parameter()
            b = param.Parameter()

            @param.depends('a', 'b', watch=True)
            def test(self):
                pass

        a = A()

        assert len(a.param.method_dependencies('test')) == 2

        class B(A):

            @param.depends('b', watch=True)
            def test(self):
                pass

        b = B()

        assert len(b.param.method_dependencies('test')) == 1
        assert len(B.param._depends['watch']) == 1
        m, _, _, deps, _ = B.param._depends['watch'][0]
        assert m == 'test'
        assert len(deps) == 1
        assert deps[0].name == 'b'

    def test_param_depends_override_all_depends(self):

        class A(param.Parameterized):
            a = param.Parameter()
            b = param.Parameter()

            @param.depends('a', 'b', watch=True)
            def test(self):
                pass

        a = A()
        assert len(a.param.method_dependencies('test')) == 2

        class B(A):

            def test(self):
                pass

        b = B()
        assert len(b.param.method_dependencies('test')) == 3
        assert len(B.param._depends['watch']) == 0

    def test_param_depends_subclass_ordering(self):

        values = []

        class A(param.Parameterized):
            a = param.String()

            @param.depends('a', watch=True)
            def test(self):
                values.append(self.a)

        class B(A):

            @param.depends('a', watch=True)
            def more_test(self):
                values.append(self.a.upper())

        b = B()

        b.a = 'a'

        assert values == ['a', 'A']



class TestParamDepends:

    def setup_method(self):

        class P(param.Parameterized):
            a = param.Parameter()
            b = param.Parameter()

            single_count = param.Integer()
            attr_count = param.Integer()
            single_nested_count = param.Integer()
            double_nested_count = param.Integer()
            nested_attr_count = param.Integer()
            nested_count = param.Integer()

            @param.depends('a', watch=True)
            def single_parameter(self):
                self.single_count += 1

            @param.depends('a:constant', watch=True)
            def constant(self):
                self.attr_count += 1

            @param.depends('b.a', watch=True)
            def single_nested(self):
                self.single_nested_count += 1

            @param.depends('b.b.a', watch=True)
            def double_nested(self):
                self.double_nested_count += 1

            @param.depends('b.a:constant', watch=True)
            def nested_attribute(self):
                self.nested_attr_count += 1

            @param.depends('b.param', watch=True)
            def nested(self):
                self.nested_count += 1

        class AP(param.Parameterized):
            a = param.Parameter()
            b = param.Parameter()

            single_count = param.Integer()
            attr_count = param.Integer()
            single_nested_count = param.Integer()
            double_nested_count = param.Integer()
            nested_attr_count = param.Integer()
            nested_count = param.Integer()

            @param.depends('a', watch=True)
            async def single_parameter(self):
                self.single_count += 1

            @param.depends('a:constant', watch=True)
            async def constant(self):
                self.attr_count += 1

            @param.depends('b.a', watch=True)
            async def single_nested(self):
                self.single_nested_count += 1

            @param.depends('b.b.a', watch=True)
            async def double_nested(self):
                self.double_nested_count += 1

            @param.depends('b.a:constant', watch=True)
            async def nested_attribute(self):
                self.nested_attr_count += 1

            @param.depends('b.param', watch=True)
            async def nested(self):
                self.nested_count += 1


        class P2(param.Parameterized):

            @param.depends(P.param.a)
            def external_param(self, a):
                pass

        class AP2(param.Parameterized):

            @param.depends(AP.param.a)
            async def external_param(self, a):
                pass


        self.P = P
        self.AP = AP
        self.P2 = P2
        self.AP2 = AP2

    def test_param_depends_on_init(self):
        class A(param.Parameterized):

            a = param.Parameter()

            value = param.Integer()

            @param.depends('a', watch=True, on_init=True)
            def callback(self):
                self.value += 1

        a = A()
        assert a.value == 1

        a.a = True
        assert a.value == 2

    def test_param_depends_on_init_without_watch(self):
        calls = []

        class A(param.Parameterized):
            a = param.Integer()

            @param.depends('a', on_init=True)
            def callback(self):
                calls.append(self.a)

            @param.depends(on_init=True)
            def no_args_callback(self):
                calls.append('no_args')

        a = A(a=1)
        assert calls == [1, 'no_args']

        a.a = 2
        assert calls == [1, 'no_args']

    @pytest.mark.parametrize('watch', [False, True])
    async def test_param_depends_async_on_init(self, watch):
        calls = []

        class A(param.Parameterized):
            a = param.Integer()

            @param.depends('a', watch=watch, on_init=True)
            async def callback(self):
                calls.append(self.a)

        a = A(a=1)
        await asyncio.sleep(0)
        assert calls == [1]

        a.a = 2
        await asyncio.sleep(0)
        assert calls == ([1, 2] if watch else [1])

    @pytest.mark.parametrize('watch', [False, True])
    def test_param_depends_on_init_alias_runs_once(self, watch):
        calls = []

        class A(param.Parameterized):
            a = param.Integer()

            @param.depends('a', watch=watch, on_init=True)
            def callback(self):
                calls.append(self.a)

            alias = callback

        A(a=1)
        assert calls == [1]

    def test_param_depends_on_init_subclassing(self):
        calls = []

        class A(param.Parameterized):
            a = param.Parameter()

            @param.depends('a', on_init=True)
            def init_only(self):
                calls.append('A.init_only')

            @param.depends('a', watch=True, on_init=True)
            def watched_init(self):
                calls.append('A.watched_init')

        class B(A):
            @param.depends(on_init=True)
            def extra_init(self):
                calls.append('B.extra_init')

        b = B()
        assert calls == ['A.init_only', 'A.watched_init', 'B.extra_init']
        calls.clear()
        b.a = 1
        assert calls == ['A.watched_init']

        class C(A):
            @param.depends('a', watch=True, on_init=True)
            def init_only(self):
                calls.append('C.init_only')

            @param.depends('a', on_init=True)
            def watched_init(self):
                calls.append('C.watched_init')

        calls.clear()
        c = C()
        assert calls == ['C.init_only', 'C.watched_init']
        calls.clear()
        c.a = 1
        assert calls == ['C.init_only']

        class D(A):
            def init_only(self):
                calls.append('D.init_only')

            @param.depends('a', watch=True)
            def watched_init(self):
                calls.append('D.watched_init')

        calls.clear()
        d = D()
        assert calls == []
        d.a = 1
        assert calls == ['D.watched_init']

    def test_param_depends_on_init_explicit_parameter_args(self):
        class Source(param.Parameterized):
            a = param.Integer(default=10)
            b = param.Integer(default=20)

        src = Source()
        seen = []

        class Target(param.Parameterized):
            @param.depends(src.param.a, on_init=True)
            def positional(self, a):
                seen.append(('pos', a))

            @param.depends(b=src.param.b, on_init=True)
            def keyword(self, b):
                seen.append(('kw', b))

            @param.depends(src.param.a, b=src.param.b, on_init=True)
            def mixed(self, a, b):
                seen.append(('mixed', a, b))

        Target()
        assert seen == [('pos', 10), ('kw', 20), ('mixed', 10, 20)]

        src.a = 11
        src.b = 22
        assert seen == [('pos', 10), ('kw', 20), ('mixed', 10, 20)]

    async def test_param_depends_async_on_init_explicit_parameter_args(self):
        class Source(param.Parameterized):
            a = param.Integer(default=3)
            b = param.Integer(default=4)

        src = Source()
        seen = []

        class Target(param.Parameterized):
            @param.depends(src.param.a, b=src.param.b, on_init=True)
            async def setup(self, a, b):
                seen.append((a, b))

        Target()
        await asyncio.sleep(0)
        assert seen == [(3, 4)]

        src.a = 5
        src.b = 6
        await asyncio.sleep(0)
        assert seen == [(3, 4)]

    @pytest.mark.parametrize('watch', [False, True])
    def test_param_depends_on_init_preserves_constructor_and_hook_refs(self, watch):
        class Source(param.Parameterized):
            a = param.Integer(default=1)
            b = param.Integer(default=2)

        src = Source()

        class Target(param.Parameterized):
            x = param.Integer(allow_refs=True)
            y = param.Integer(allow_refs=True)

            @param.depends(watch=watch, on_init=True)
            def setup(self):
                self.y = src.param.b

        d = Target(x=src.param.a)
        assert d.x == 1
        assert d.y == 2

        src.a = 10
        assert d.x == 10
        assert d.y == 2

        src.b = 20
        assert d.x == 10
        assert d.y == 20

    def test_param_nested_depends_value_unchanged(self):
        class A(param.Parameterized):

            c = param.Parameter()

            d = param.Parameter()

        class B(param.Parameterized):

            a = param.Parameter()

            test_count = param.Integer()

            @param.depends('a.c', 'a.d', watch=True)
            def test(self):
                self.test_count += 1

        b = B(a=A(c=1))
        b.a = A(c=1)
        assert b.test_count == 0

    async def test_param_nested_depends_value_unchanged_async(self):
        class A(param.Parameterized):

            c = param.Parameter()

            d = param.Parameter()

        class B(param.Parameterized):

            a = param.Parameter()

            test_count = param.Integer()

            @param.depends('a.c', 'a.d', watch=True)
            async def test(self):
                self.test_count += 1

        b = B(a=A(c=1))
        b.a = A(c=1)
        assert b.test_count == 0

    def test_param_nested_at_class_definition(self):

        class A(param.Parameterized):

            c = param.Parameter()

            d = param.Parameter()

        class B(param.Parameterized):

            a = param.Parameter(A())

            test_count = param.Integer()

            @param.depends('a.c', 'a.d', watch=True)
            def test(self):
                self.test_count += 1

        b = B()

        b.a.c = 1
        assert b.test_count == 1

        b.a.param.update(c=2, d=1)
        assert b.test_count == 2

        b.a = A()
        assert b.test_count == 3

        B.a.c = 5
        assert b.test_count == 3

    async def test_param_nested_at_class_definition_async(self):

        class A(param.Parameterized):

            c = param.Parameter()

            d = param.Parameter()

        class B(param.Parameterized):

            a = param.Parameter(A())

            test_count = param.Integer()

            @param.depends('a.c', 'a.d', watch=True)
            async def test(self):
                self.test_count += 1

        b = B()

        b.a.c = 1

        await asyncio.sleep(0.01)

        assert b.test_count == 1

        b.a.param.update(c=2, d=1)

        await asyncio.sleep(0.01)

        assert b.test_count == 2

        b.a = A()

        await asyncio.sleep(0.01)

        assert b.test_count == 3

        B.a.c = 5

        await asyncio.sleep(0.01)

        assert b.test_count == 3

    def test_param_nested_depends_expands(self):
        class A(param.Parameterized):

            c = param.Parameter()

            d = param.Parameter()

        class B(param.Parameterized):

            a = param.Parameter()

            test_count = param.Integer()

            @param.depends('a.param', watch=True)
            def test(self):
                self.test_count += 1

        b = B(a=A(c=1, name='A'))
        b.a = A(c=1, name='A')
        assert b.test_count == 0

    async def test_param_nested_depends_expands_async(self):
        class A(param.Parameterized):

            c = param.Parameter()

            d = param.Parameter()

        class B(param.Parameterized):

            a = param.Parameter()

            test_count = param.Integer()

            @param.depends('a.param', watch=True)
            async def test(self):
                self.test_count += 1

        b = B(a=A(c=1, name='A'))
        b.a = A(c=1, name='A')

        await asyncio.sleep(0.01)

        assert b.test_count == 0

    def test_param_depends_class_default_dynamic(self):

        class A(param.Parameterized):
            c = param.Parameter()

        class B(param.Parameterized):
            a = param.Parameter(A())

            nested_count = param.Integer()

            @param.depends('a.c', watch=True)
            def nested(self):
                self.nested_count += 1

        b = B()

        b.a.c = 1
        assert b.nested_count == 1

        b.a = A()
        assert b.nested_count == 2

    async def test_param_depends_class_default_dynamic_async(self):

        class A(param.Parameterized):
            c = param.Parameter()

        class B(param.Parameterized):
            a = param.Parameter(A())

            nested_count = param.Integer()

            @param.depends('a.c', watch=True)
            async def nested(self):
                self.nested_count += 1

        b = B()

        b.a.c = 1

        await asyncio.sleep(0.01)

        assert b.nested_count == 1

        b.a = A()

        await asyncio.sleep(0.01)

        assert b.nested_count == 2

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_single_nested(self, class_name):
        inst = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('single_nested', intermediate=True)
        assert len(pinfos) == 0

        inst.b = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('single_nested', intermediate=True)
        assert len(pinfos) == 2
        pinfos = {(pi.inst, pi.name): pi for pi in pinfos}
        pinfo = pinfos[(inst, 'b')]
        assert pinfo.cls is getattr(self, class_name)
        assert pinfo.inst is inst
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'
        pinfo2 = pinfos[(inst.b, 'a')]
        assert pinfo2.cls is getattr(self, class_name)
        assert pinfo2.inst is inst.b
        assert pinfo2.name == 'a'
        assert pinfo2.what == 'value'

        if class_name == 'AP':
            await asyncio.sleep(0.01)

        assert inst.single_nested_count == 1

        inst.b.a = 1

        if class_name == 'AP':
            await asyncio.sleep(0.01)

        assert inst.single_nested_count == 2

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_single_nested_initialized_no_intermediates(self, class_name):
        init_b = getattr(self, class_name)()
        inst = getattr(self, class_name)(b=init_b)
        pinfos = inst.param.method_dependencies('single_nested', intermediate=False)
        assert len(pinfos) == 1

        assert pinfos[0].inst is init_b
        assert pinfos[0].name == 'a'

        new_b = getattr(self, class_name)()
        inst.b = new_b

        if class_name == 'AP':
            await asyncio.sleep(0.01)

        pinfos = inst.param.method_dependencies('single_nested', intermediate=False)
        assert len(pinfos) == 1
        assert pinfos[0].inst is new_b
        assert pinfos[0].name == 'a'

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_single_nested_initialized_only_intermediates(self, class_name):
        init_b = getattr(self, class_name)()
        inst = getattr(self, class_name)(b=init_b)
        pinfos = inst.param.method_dependencies('single_nested', intermediate='only')
        assert len(pinfos) == 1

        assert pinfos[0].inst is inst
        assert pinfos[0].name == 'b'

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_single_nested_initialized(self, class_name):
        init_b = getattr(self, class_name)()
        inst = getattr(self, class_name)(b=init_b)
        pinfos = inst.param.method_dependencies('single_nested', intermediate=True)
        assert len(pinfos) == 2

        inst.b = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('single_nested', intermediate=True)
        assert len(pinfos) == 2
        pinfos = {(pi.inst, pi.name): pi for pi in pinfos}
        pinfo = pinfos[(inst, 'b')]
        pinfo.cls is getattr(self, class_name)
        pinfo.inst is inst
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'
        pinfo2 = pinfos[(inst.b, 'a')]
        pinfo2.cls is getattr(self, class_name)
        pinfo2.inst is inst.b
        assert pinfo2.name == 'a'
        assert pinfo2.what == 'value'


        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.single_nested_count == 0

        inst.b.a = 1
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.single_nested_count == 1

        # Ensure watcher on initial value does not trigger event
        init_b.a = 2
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.single_nested_count == 1

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_double_nested(self, class_name):
        inst = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('double_nested', intermediate=True)
        assert len(pinfos) == 0

        inst.b = getattr(self, class_name)(b=getattr(self, class_name)())
        pinfos = inst.param.method_dependencies('double_nested', intermediate=True)
        assert len(pinfos) == 3
        pinfos = {(pi.inst, pi.name): pi for pi in pinfos}
        pinfo = pinfos[(inst, 'b')]
        assert pinfo.cls is getattr(self, class_name)
        assert pinfo.inst is inst
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'
        pinfo2 = pinfos[(inst.b, 'b')]
        assert pinfo2.cls is getattr(self, class_name)
        assert pinfo2.inst is inst.b
        assert pinfo2.name == 'b'
        assert pinfo2.what == 'value'
        pinfo3 = pinfos[(inst.b.b, 'a')]
        assert pinfo3.cls is getattr(self, class_name)
        assert pinfo3.inst is inst.b.b
        assert pinfo3.name == 'a'
        assert pinfo3.what == 'value'


        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.double_nested_count == 1

        inst.b.b.a = 1
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.double_nested_count == 2

        old_subobj = inst.b.b
        inst.b.b = getattr(self, class_name)(a=3)
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.double_nested_count == 3

        old_subobj.a = 4
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.double_nested_count == 3

        inst.b.b = getattr(self, class_name)(a=3)
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.double_nested_count == 3

        inst.b.b.a = 4
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.double_nested_count == 4

        inst.b.b = getattr(self, class_name)(a=3)
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.double_nested_count == 5

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_double_nested_partially_initialized(self, class_name):
        inst = getattr(self, class_name)(b=getattr(self, class_name)())
        pinfos = inst.param.method_dependencies('double_nested', intermediate=True)
        assert len(pinfos) == 2

        pinfos = {(pi.inst, pi.name): pi for pi in pinfos}
        pinfo = pinfos[(inst, 'b')]
        assert pinfo.cls == getattr(self, class_name)
        assert pinfo.inst == inst
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'
        pinfo = pinfos[(inst.b, 'b')]
        assert pinfo.cls == getattr(self, class_name)
        assert pinfo.inst == inst.b
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'

        inst.b.b = getattr(self, class_name)()
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.double_nested_count == 1

        inst.b.b.a = 1
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.double_nested_count == 2

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_nested_attribute(self, class_name):
        inst = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('nested_attribute', intermediate=True)
        assert len(pinfos) == 0

        inst.b = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('nested_attribute', intermediate=True)
        assert len(pinfos) == 2
        pinfos = {(pi.inst, pi.name): pi for pi in pinfos}
        pinfo = pinfos[(inst, 'b')]
        assert pinfo.cls == getattr(self, class_name)
        assert pinfo.inst == inst
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'
        pinfo2 = pinfos[(inst.b, 'a')]
        assert pinfo2.cls == getattr(self, class_name)
        assert pinfo2.inst == inst.b
        assert pinfo2.name == 'a'
        assert pinfo2.what == 'constant'

        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.nested_attr_count == 1

        inst.b.param.a.constant = True
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.nested_attr_count == 2

        new_b = getattr(self, class_name)()
        new_b.param.a.constant = True
        inst.b = new_b
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.nested_attr_count == 2

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_nested_attribute_initialized(self, class_name):
        inst = getattr(self, class_name)(b=getattr(self, class_name)())
        pinfos = inst.param.method_dependencies('nested_attribute', intermediate=True)
        assert len(pinfos) == 2

        inst.b = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('nested_attribute', intermediate=True)
        assert len(pinfos) == 2
        pinfos = {(pi.inst, pi.name): pi for pi in pinfos}
        pinfo = pinfos[(inst, 'b')]
        assert pinfo.cls == getattr(self, class_name)
        assert pinfo.inst == inst
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'
        pinfo2 = pinfos[(inst.b, 'a')]
        assert pinfo2.cls == getattr(self, class_name)
        assert pinfo2.inst == inst.b
        assert pinfo2.name == 'a'
        assert pinfo2.what == 'constant'

        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.nested_attr_count == 0

        inst.b.param.a.constant = True
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.nested_attr_count == 1

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_nested(self, class_name):
        inst = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('nested')
        assert len(pinfos) == 0

        inst.b = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('nested')
        assert len(pinfos) == 10
        pinfos = {(pi.inst, pi.name): pi for pi in pinfos}
        pinfo = pinfos[(inst, 'b')]
        assert pinfo.cls is getattr(self, class_name)
        assert pinfo.inst is inst
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'
        for p in ['a', 'b', 'name', 'nested_count', 'single_count', 'attr_count']:
            pinfo2 = pinfos[(inst.b, p)]
            assert pinfo2.cls is getattr(self, class_name)
            assert pinfo2.inst is inst.b
            assert pinfo2.name == p
            assert pinfo2.what == 'value'

        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.nested_count == 1

        inst.b.a = 1
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.nested_count == 3

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_nested_initialized(self, class_name):
        init_b = getattr(self, class_name)()
        inst = getattr(self, class_name)(b=init_b)
        pinfos = inst.param.method_dependencies('nested')
        assert len(pinfos) == 10

        inst.b = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('nested')
        assert len(pinfos) == 10
        pinfos = {(pi.inst, pi.name): pi for pi in pinfos}
        pinfo = pinfos[(inst, 'b')]
        assert pinfo.cls is getattr(self, class_name)
        assert pinfo.inst is inst
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'
        for p in ['a', 'b', 'name', 'nested_count', 'single_count', 'attr_count']:
            pinfo2 = pinfos[(inst.b, p)]
            assert pinfo2.cls is getattr(self, class_name)
            assert pinfo2.inst is inst.b
            assert pinfo2.name == p
            assert pinfo2.what == 'value'

        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.single_nested_count == 0

        inst.b.a = 1
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.single_nested_count == 1

        # Ensure watcher on initial value does not trigger event
        init_b.a = 2
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.single_nested_count == 1

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends_dynamic_nested_changed_value(self, class_name):
        init_b = getattr(self, class_name)(a=1)
        inst = getattr(self, class_name)(b=init_b)
        pinfos = inst.param.method_dependencies('nested')
        assert len(pinfos) == 10

        inst.b = getattr(self, class_name)(a=2)
        pinfos = inst.param.method_dependencies('nested')
        assert len(pinfos) == 10
        pinfos = {(pi.inst, pi.name): pi for pi in pinfos}
        pinfo = pinfos[(inst, 'b')]
        assert pinfo.cls is getattr(self, class_name)
        assert pinfo.inst is inst
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'
        for p in ['a', 'b', 'name', 'nested_count', 'single_count', 'attr_count']:
            pinfo2 = pinfos[(inst.b, p)]
            assert pinfo2.cls is getattr(self, class_name)
            assert pinfo2.inst is inst.b
            assert pinfo2.name == p
            assert pinfo2.what == 'value'

        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.single_nested_count == 1

        inst.b.a = 1
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.single_nested_count == 2

        # Ensure watcher on initial value does not trigger event
        init_b.a = 2
        if class_name == 'AP':
            await asyncio.sleep(0.01)
        assert inst.single_nested_count == 2

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_instance_depends(self, class_name):
        p = getattr(self, class_name)()
        pinfos = p.param.method_dependencies('single_parameter')
        assert len(pinfos) == 1
        pinfo = pinfos[0]
        assert pinfo.cls is getattr(self, class_name)
        assert pinfo.inst is p
        assert pinfo.name == 'a'
        assert pinfo.what == 'value'

        p.a = 1

        if class_name == 'AP':
            await asyncio.sleep(0.01)

        assert p.single_count == 1

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_class_depends(self, class_name):
        pinfos = getattr(self, class_name).param.method_dependencies('single_parameter')
        assert len(pinfos) == 1
        pinfo = pinfos[0]
        assert pinfo.cls is getattr(self, class_name)
        assert pinfo.inst is None
        assert pinfo.name == 'a'
        assert pinfo.what == 'value'

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_class_depends_constant(self, class_name):
        pinfos = getattr(self, class_name).param.method_dependencies('constant')
        assert len(pinfos) == 1
        pinfo = pinfos[0]
        assert pinfo.cls is getattr(self, class_name)
        assert pinfo.inst is None
        assert pinfo.name == 'a'
        assert pinfo.what == 'constant'

    @pytest.mark.parametrize('class_name', ['P', 'AP'], indirect=True)
    async def test_param_inst_depends_nested(self, class_name):
        inst = getattr(self, class_name)(b=getattr(self, class_name)())
        pinfos = inst.param.method_dependencies('nested')
        assert len(pinfos) == 10
        pinfos = {(pi.inst, pi.name): pi for pi in pinfos}
        pinfo = pinfos[(inst, 'b')]
        assert pinfo.cls is getattr(self, class_name)
        assert pinfo.inst is inst
        assert pinfo.name == 'b'
        assert pinfo.what == 'value'
        for p in ['name', 'a', 'b']:
            info = pinfos[(inst.b, p)]
            assert info.name == p
            assert info.inst is inst.b

    @pytest.mark.parametrize('class_name', ['P2', 'AP2'], indirect=True)
    async def test_param_external_param_instance(self, class_name):
        inst = getattr(self, class_name)()
        pinfos = inst.param.method_dependencies('external_param')
        pinfo = pinfos[0]
        assert pinfo.cls is getattr(self, class_name[:-1])
        assert pinfo.inst is None
        assert pinfo.name == 'a'
        assert pinfo.what == 'value'

    async def test_async(self):
        class P(param.Parameterized):
            a = param.Parameter()
            single_count = param.Integer()

            @param.depends('a', watch=True)
            async def single_parameter(self):
                self.single_count += 1

        inst = P()
        inst.a = 'test'

        await asyncio.sleep(0.01)

        assert inst.single_count == 1

    def test_param_depends_on_parameterized_attribute(self):
        # Issue https://github.com/holoviz/param/issues/635

        called = []

        class Sub(param.Parameterized):
            s = param.String()

        class P(param.Parameterized):
            test_param = param.Parameter()

            def __init__(self, **params):
                self._sub = Sub()
                super().__init__(**params)

            @param.depends('_sub.s', watch=True)
            def cb(self):
                called.append(1)

        p = P()
        p.test_param = 'modified'

        assert not called

    def test_param_depends_on_parameterized_attribute_async(self):
        # Issue https://github.com/holoviz/param/issues/635

        called = []

        class Sub(param.Parameterized):
            s = param.String()

        class P(param.Parameterized):
            test_param = param.Parameter()

            def __init__(self, **params):
                self._sub = Sub()
                super().__init__(**params)

            @param.depends('_sub.s', watch=True)
            async def cb(self):
                called.append(1)

        p = P()
        p.test_param = 'modified'

        assert not called

    def test_param_depends_on_method(self):

        method_count = 0

        class A(param.Parameterized):
            a = param.Integer()

            @param.depends('a', watch=True)
            def method1(self):
                pass

            @param.depends('method1', watch=True)
            def method2(self):
                nonlocal method_count
                method_count += 1

        inst = A()
        pinfos = inst.param.method_dependencies('method2')
        assert len(pinfos) == 1

        pinfo = pinfos[0]
        assert pinfo.cls is A
        assert pinfo.inst is inst
        assert pinfo.name == 'a'
        assert pinfo.what == 'value'

        inst.a = 2
        assert method_count == 1

    async def test_param_depends_on_method_async(self):

        method_count = 0

        class A(param.Parameterized):
            a = param.Integer()

            @param.depends('a', watch=True)
            async def method1(self):
                pass

            @param.depends('method1', watch=True)
            async def method2(self):
                nonlocal method_count
                method_count += 1

        inst = A()
        pinfos = inst.param.method_dependencies('method2')
        assert len(pinfos) == 1

        pinfo = pinfos[0]
        assert pinfo.cls is A
        assert pinfo.inst is inst
        assert pinfo.name == 'a'
        assert pinfo.what == 'value'

        inst.a = 2

        await asyncio.sleep(0.01)

        assert method_count == 1

    def test_param_depends_on_method_subparameter(self):

        method1_count = 0
        method2_count = 0

        class Sub(param.Parameterized):
            a = param.Integer()

            @param.depends('a')
            def method1(self):
                nonlocal method1_count
                method1_count += 1

        class Main(param.Parameterized):
            sub = param.Parameter()

            @param.depends('sub.method1', watch=True)
            def method2(self):
                nonlocal method2_count
                method2_count += 1

        sub = Sub()
        main = Main(sub=sub)
        pinfos = main.param.method_dependencies('method2')
        assert len(pinfos) == 1

        pinfo = pinfos[0]
        assert pinfo.cls is Sub
        assert pinfo.inst is sub
        assert pinfo.name == 'a'
        assert pinfo.what == 'value'

        sub.a = 2
        assert method1_count == 0
        assert method2_count == 1

    async def test_param_depends_on_method_subparameter_async(self):

        method1_count = 0
        method2_count = 0

        class Sub(param.Parameterized):
            a = param.Integer()

            @param.depends('a')
            async def method1(self):
                nonlocal method1_count
                method1_count += 1

        class Main(param.Parameterized):
            sub = param.Parameter()

            @param.depends('sub.method1', watch=True)
            async def method2(self):
                nonlocal method2_count
                method2_count += 1

        sub = Sub()
        main = Main(sub=sub)
        pinfos = main.param.method_dependencies('method2')
        assert len(pinfos) == 1

        pinfo = pinfos[0]
        assert pinfo.cls is Sub
        assert pinfo.inst is sub
        assert pinfo.name == 'a'
        assert pinfo.what == 'value'

        sub.a = 2

        await asyncio.sleep(0.01)

        assert method1_count == 0
        assert method2_count == 1

    def test_param_depends_on_method_subparameter_after_init(self):
        # Setup inspired from https://github.com/holoviz/param/issues/764

        method1_count = 0
        method2_count = 0

        class Controls(param.Parameterized):

            explorer = param.Parameter()

            @param.depends('explorer.method1', watch=True)
            def method2(self):
                nonlocal method2_count
                method2_count += 1


        class Explorer(param.Parameterized):

            controls = param.Parameter()

            x = param.Selector(objects=['a', 'b'])

            def __init__(self, **params):
                super().__init__(**params)
                self.controls = Controls(explorer=self)

            @param.depends('x')
            def method1(self):
                nonlocal method1_count
                method1_count += 1

        explorer = Explorer()

        pinfos = explorer.controls.param.method_dependencies('method2')
        assert len(pinfos) == 1

        pinfo = pinfos[0]
        assert pinfo.cls is Explorer
        assert pinfo.inst is explorer
        assert pinfo.name == 'x'
        assert pinfo.what == 'value'

        explorer.x = 'b'

        assert method1_count == 0
        assert method2_count == 1

    async def test_param_depends_on_method_subparameter_after_init_async(self):
        # Setup inspired from https://github.com/holoviz/param/issues/764

        method1_count = 0
        method2_count = 0

        class Controls(param.Parameterized):

            explorer = param.Parameter()

            @param.depends('explorer.method1', watch=True)
            async def method2(self):
                nonlocal method2_count
                method2_count += 1


        class Explorer(param.Parameterized):

            controls = param.Parameter()

            x = param.Selector(objects=['a', 'b'])

            def __init__(self, **params):
                super().__init__(**params)
                self.controls = Controls(explorer=self)

            @param.depends('x')
            async def method1(self):
                nonlocal method1_count
                method1_count += 1

        explorer = Explorer()

        pinfos = explorer.controls.param.method_dependencies('method2')
        assert len(pinfos) == 1

        pinfo = pinfos[0]
        assert pinfo.cls is Explorer
        assert pinfo.inst is explorer
        assert pinfo.name == 'x'
        assert pinfo.what == 'value'

        explorer.x = 'b'

        await asyncio.sleep(0.01)

        assert method1_count == 0
        assert method2_count == 1

    def test_param_depends_class_with_len(self):
        # https://github.com/holoviz/param/issues/747

        count = 0

        class P(param.Parameterized):
            x = param.Parameter()

            @param.depends('x', watch=True)
            def debug(self):
                nonlocal count
                count += 1

            # bool(P()) evaluates to False
            def __len__(self):
                return 0

        p = P()
        p.x = 1
        assert count == 1

    def test_param_depends_subobject_before_super_init(self):
        count = 0

        class X(param.Parameterized):
            p = param.Parameter()

        class Y(param.Parameterized):

            def __init__(self, **params):
                self.x = X()
                super().__init__(**params)

            # Check that creating this class doesn't error when resolving x.p
            @param.depends('x.p')
            def cb(self):
                nonlocal count
                count += 1

        y = Y()
        pinfos = y.param.method_dependencies('cb')
        assert len(pinfos) == 1
        pinfo = pinfos[0]
        assert pinfo.inst == y.x
        assert pinfo.cls == X
        assert pinfo.name == 'p'


class TestParamDependsFunction:

    def setup_method(self):
        class P(param.Parameterized):
            a = param.Parameter()
            b = param.Parameter()


        self.P = P

    def test_param_depends_function_instance_params(self):
        p = self.P()

        @param.depends(p.param.a, c=p.param.b)
        def function(value, c):
            pass

        dependencies = {
            'dependencies': (p.param.a,),
            'kw': {'c': p.param.b},
            'watch': False,
            'on_init': False
        }
        assert function._dinfo == dependencies

    def test_param_depends_function_class_params(self):
        p = self.P

        @param.depends(p.param.a, c=p.param.b)
        def function(value, c):
            pass

        dependencies = {
            'dependencies': (p.param.a,),
            'kw': {'c': p.param.b},
            'watch': False,
            'on_init': False
        }
        assert function._dinfo == dependencies

    def test_param_depends_function_instance_params_watch(self):
        p = self.P(a=1, b=2)

        d = []

        @param.depends(p.param.a, c=p.param.b, watch=True)
        def function(value, c):
            d.append(value+c)

        p.a = 2
        assert d == [4]
        p.b = 3
        assert d == [4, 5]

    def test_param_depends_function_class_params_watch(self):
        p = self.P
        p.a = 1
        p.b = 2

        d = []

        @param.depends(p.param.a, c=p.param.b, watch=True)
        def function(value, c):
            d.append(value+c)

        p.a = 2
        assert d == [4]
        p.b = 3
        assert d == [4, 5]

    async def test_async(self):
        p = self.P(a=1)

        d = []

        @param.depends(p.param.a, watch=True)
        async def function(value):
            d.append(value)

        p.a = 2

        await asyncio.sleep(0.01)

        assert d == [2]


def test_misspelled_parameter_in_depends():
    with pytest.raises(AttributeError, match="Attribute 'tlim' could not be resolved on"):
        class Example(param.Parameterized):
            xlim = param.Range((0, 10), bounds=(0, 100))

            @param.depends("tlim")  # <- Misspelled xlim
            def test(self):
                return True


def test_misspelled_parameter_in_depends_non_Parameter():
    with pytest.raises(AttributeError, match="Attribute 'foo' could not be resolved on"):
        class Example(param.Parameterized):
            foo = 1

            @param.depends("foo")  # <- Not a Parameter
            def test(self):
                return True


def test_misspelled_parameter_in_depends_watch():
    with pytest.raises(AttributeError, match="Attribute 'tlim' could not be resolved on"):
        class Example(param.Parameterized):
            xlim = param.Range((0, 10), bounds=(0, 100))

            @param.depends("tlim", watch=True)  # <- Misspelled xlim
            def test(self):
                return True

def test_param_depends_on_undefined_attribute():
    class P2(param.Parameterized):
        value = param.String()

    class P1(param.Parameterized):

        def __init__(self, **params):
            super().__init__(**params)
            self.p2 = P2()

        @param.depends('p2.value', watch=True)
        def cb(self):
            print('fired')

    with pytest.raises(AttributeError) as excinfo:
        P1()

    assert "Dependency 'p2' could not be resolved" in str(excinfo.value)


class TestParamDependsReferences:
    """``depends`` on an ``rx`` expression or a bound function."""

    @pytest.fixture
    def p(self):
        class P(param.Parameterized):
            a = param.Integer(1)
            b = param.Integer(2)

        return P()

    def test_function_receives_reference_values(self, p):
        expr = p.param.a.rx() + 1
        double = param.bind(lambda b: 2 * b, p.param.b)

        @param.depends(expr, y=double)
        def add(x, y):
            return x + y

        assert resolve_value(add) == 6
        assert list(add._dinfo['dependencies']) == resolve_ref(expr)
        derived = param.rx(add)
        assert derived.rx.value == 6
        bound = param.bind(abs, add)
        assert bound() == 6
        p.a = 3
        p.b = 4
        assert resolve_value(bound) == derived.rx.value == 12
        assert resolve_ref(bound) == [*resolve_ref(expr), p.param.b]
        assert all(isinstance(dep, param.Parameter) for dep in add._dinfo['kw'].values())
        assert list(bound._dinfo['kw'].values()) == resolve_ref(bound)

    def test_reference_expansion_does_not_reuse_argument_names(self, p):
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

    def test_bound_dependency_uses_expanded_name(self, p):
        @param.depends(x=param.bind(abs, p.param.a))
        def f(x):
            return x

        assert list(f._dinfo['kw']) == ['__kwarg_x']

    def test_string_specs_survive_next_to_references(self, p):
        class Q(param.Parameterized):
            a = param.Number(1)

            @param.depends('a', p.param.b.rx() + 1)
            def method(self):
                return self.a

        deps = list(Q.method._dinfo['dependencies'])
        assert deps[0] == 'a'
        assert p.param.b in deps

    @pytest.mark.parametrize('method', ['value', 'outer'])
    def test_dotted_method_reference_follows_subobject(self, p, method):
        class Parent(param.Parameterized):
            sub = param.ClassSelector(class_=type(p))

            @param.depends('sub.a')
            def value(self):
                return self.sub.a

            @param.depends('value')
            def outer(self):
                return self.value()

        parent = Parent(sub=p)
        ref = getattr(parent, method)
        bound = param.bind(abs, ref)

        @param.depends(x=ref)
        def f(x):
            return x

        for fn in (f, bound):
            assert list(fn._dinfo['kw'].values()) == [p.param.a]
        parent.sub = type(p)(a=3)
        for fn in (f, bound):
            assert list(fn._dinfo['kw'].values()) == [parent.sub.param.a]
            assert resolve_ref(fn) == [parent.sub.param.a]

    @pytest.mark.parametrize('method', ['expression', 'mixed', 'keyword', 'positional'])
    def test_method_reference_dependencies_are_not_arguments(self, p, method):
        expr = p.param.a.rx() + 1
        bound = param.bind(abs, p.param.b)

        class Q(param.Parameterized):
            c = param.Integer(3)

            @param.depends(expr)
            def expression(self):
                return expr.rx.value

            @param.depends('c', expr)
            def mixed(self):
                return self.c + expr.rx.value

            @param.depends(x=bound)
            def keyword(self):
                return bound()

            @param.depends('c', bound)
            def positional(self):
                return self.c + bound()

        ref = getattr(Q(), method)
        assert resolve_value(ref) == ref()
        assert param.bind(abs, ref)() == ref()
        assert param.rx(ref).rx.value == ref()

    def test_method_still_receives_parameter_arguments(self, p):
        class Q(param.Parameterized):
            @param.depends(p.param.a, p.param.b.rx() + 1, b=p.param.b)
            def method(self, a, b):
                return a + b

        assert resolve_value(Q().method) == 3

    def test_copying_keyword_view_does_not_replace_raw_references(self, p):
        @param.depends(x=p.param.a.rx() + 1)
        def f(x):
            return x

        f._dinfo['kw'] = dict(f._dinfo['kw'])
        assert resolve_value(f) == 2
        assert p.param.a in resolve_ref(f)

    def test_function_on_rx_positional(self, p):
        expr = p.param.a.rx() + p.param.b
        calls = []

        @param.depends(expr, watch=True)
        def fn(x):
            calls.append(x)

        p.a = 4
        assert calls == [6]

    def test_function_on_rx_keyword(self, p):
        expr = (p.param.a.rx() + 1) * 2
        calls = []

        @param.depends(x=expr, y=p.param.b, watch=True)
        def fn(x, y):
            calls.append((x, y))

        p.a = 2
        p.b = 5
        assert calls == [(6, 2), (6, 5)]

    def test_function_on_bind(self, p):
        bound = param.bind(lambda a, b: a * b, p.param.a, p.param.b)
        calls = []

        @param.depends(x=bound, watch=True)
        def fn(x):
            calls.append(x)

        p.a = 3
        assert calls == [6]

    def test_function_on_positional_bind(self, p):
        bound = param.bind(abs, p.param.a)
        calls = []

        @param.depends(bound, watch=True)
        def record(value):
            calls.append(value)

        p.a = -3
        assert calls == [3]

    def test_depends_wraps_bound_function_with_parameter(self, p):
        """An explicit Parameter keeps the depends(func, *deps) calling convention."""
        bound = param.bind(lambda a, b: a + b, p.param.a)
        assert param.depends(bound, p.param.b)(10) == 11
        assert param.depends(bound, b=p.param.b)(10) == 11

    @pytest.mark.parametrize('decorate', [
        lambda bound: param.depends(value=bound, watch=True),
        lambda bound: param.depends(bound, watch=True),
        lambda bound: param.depends(bound, 'name', watch=True),
    ], ids=['keyword', 'positional', 'with_string'])
    def test_method_on_bind(self, p, decorate):
        bound = param.bind(abs, p.param.a)
        calls = []

        class Observer(param.Parameterized):
            @decorate(bound)
            def record(self):
                calls.append((self, bound()))

        p.a = -2
        assert calls == []
        observer = Observer()
        p.a = -3
        assert calls == [(observer, 3)]

    def test_function_on_rx_batch_calls_once(self, p):
        expr = p.param.a.rx() + p.param.b
        calls = []

        @param.depends(expr, watch=True)
        def fn(x):
            calls.append(x)

        with param.batch():
            p.a = 10
            p.b = 20
        assert calls == [30]

    @pytest.mark.parametrize('watch', [False, True])
    def test_method_on_init_with_rx_dependency(self, p, watch):
        expr = p.param.a.rx() + 1

        class Q(param.Parameterized):
            calls = param.List()

            @param.depends(expr, watch=watch, on_init=True)
            def record(self):
                self.calls.append(expr.rx.value)

        q = Q()
        assert q.calls == [2]
        expr.rx.redefine(p.param.b.rx() + 1)
        p.b = 4
        assert q.calls == ([2, 3, 5] if watch else [2])

    def test_method_on_rx(self, p):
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
        p.a = 3
        assert q.calls == [5]
        with param.batch():
            p.a = 1
            p.b = 1
        assert q.calls == [5, 2]
