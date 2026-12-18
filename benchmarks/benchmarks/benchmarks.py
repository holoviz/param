# Write the benchmarking functions here.
# See "Writing benchmarks" in the asv docs for more information.

import os

import param


class ImportSuite:

    def timeraw_import_param(self):
        return """
        import param
        """


class ParameterSuite:

    def time_instantiation(self):
        param.Parameter()

    def time_number(self):
        param.Number(1)

    def time_integer(self):
        param.Integer(1)

    def time_range(self):
        param.Range((0, 1))


class ParameterizedSuite:

    def time_class_bare(self):
        class P(param.Parameterized): pass

    def time_class_with_1_parameter(self):
        class P(param.Parameterized):
            x0 = param.Parameter()

    def time_class_with_10_parameter(self):
        class P(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()

    def time_class_with_100_parameter(self):
        class P(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()
            x10 = param.Parameter()
            x11 = param.Parameter()
            x12 = param.Parameter()
            x13 = param.Parameter()
            x14 = param.Parameter()
            x15 = param.Parameter()
            x16 = param.Parameter()
            x17 = param.Parameter()
            x18 = param.Parameter()
            x19 = param.Parameter()
            x20 = param.Parameter()
            x21 = param.Parameter()
            x22 = param.Parameter()
            x23 = param.Parameter()
            x24 = param.Parameter()
            x25 = param.Parameter()
            x26 = param.Parameter()
            x27 = param.Parameter()
            x28 = param.Parameter()
            x29 = param.Parameter()
            x30 = param.Parameter()
            x31 = param.Parameter()
            x32 = param.Parameter()
            x33 = param.Parameter()
            x34 = param.Parameter()
            x35 = param.Parameter()
            x36 = param.Parameter()
            x37 = param.Parameter()
            x38 = param.Parameter()
            x39 = param.Parameter()
            x40 = param.Parameter()
            x41 = param.Parameter()
            x42 = param.Parameter()
            x43 = param.Parameter()
            x44 = param.Parameter()
            x45 = param.Parameter()
            x46 = param.Parameter()
            x47 = param.Parameter()
            x48 = param.Parameter()
            x49 = param.Parameter()
            x50 = param.Parameter()
            x51 = param.Parameter()
            x52 = param.Parameter()
            x53 = param.Parameter()
            x54 = param.Parameter()
            x55 = param.Parameter()
            x56 = param.Parameter()
            x57 = param.Parameter()
            x58 = param.Parameter()
            x59 = param.Parameter()
            x60 = param.Parameter()
            x61 = param.Parameter()
            x62 = param.Parameter()
            x63 = param.Parameter()
            x64 = param.Parameter()
            x65 = param.Parameter()
            x66 = param.Parameter()
            x67 = param.Parameter()
            x68 = param.Parameter()
            x69 = param.Parameter()
            x70 = param.Parameter()
            x71 = param.Parameter()
            x72 = param.Parameter()
            x73 = param.Parameter()
            x74 = param.Parameter()
            x75 = param.Parameter()
            x76 = param.Parameter()
            x77 = param.Parameter()
            x78 = param.Parameter()
            x79 = param.Parameter()
            x80 = param.Parameter()
            x81 = param.Parameter()
            x82 = param.Parameter()
            x83 = param.Parameter()
            x84 = param.Parameter()
            x85 = param.Parameter()
            x86 = param.Parameter()
            x87 = param.Parameter()
            x88 = param.Parameter()
            x89 = param.Parameter()
            x90 = param.Parameter()
            x91 = param.Parameter()
            x92 = param.Parameter()
            x93 = param.Parameter()
            x94 = param.Parameter()
            x95 = param.Parameter()
            x96 = param.Parameter()
            x97 = param.Parameter()
            x98 = param.Parameter()
            x99 = param.Parameter()


class ParameterizedInstantiateSuite:

    def setup(self):
        class P1(param.Parameterized):
            x0 = param.Parameter()

        class P10(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()

        class P100(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()
            x10 = param.Parameter()
            x11 = param.Parameter()
            x12 = param.Parameter()
            x13 = param.Parameter()
            x14 = param.Parameter()
            x15 = param.Parameter()
            x16 = param.Parameter()
            x17 = param.Parameter()
            x18 = param.Parameter()
            x19 = param.Parameter()
            x20 = param.Parameter()
            x21 = param.Parameter()
            x22 = param.Parameter()
            x23 = param.Parameter()
            x24 = param.Parameter()
            x25 = param.Parameter()
            x26 = param.Parameter()
            x27 = param.Parameter()
            x28 = param.Parameter()
            x29 = param.Parameter()
            x30 = param.Parameter()
            x31 = param.Parameter()
            x32 = param.Parameter()
            x33 = param.Parameter()
            x34 = param.Parameter()
            x35 = param.Parameter()
            x36 = param.Parameter()
            x37 = param.Parameter()
            x38 = param.Parameter()
            x39 = param.Parameter()
            x40 = param.Parameter()
            x41 = param.Parameter()
            x42 = param.Parameter()
            x43 = param.Parameter()
            x44 = param.Parameter()
            x45 = param.Parameter()
            x46 = param.Parameter()
            x47 = param.Parameter()
            x48 = param.Parameter()
            x49 = param.Parameter()
            x50 = param.Parameter()
            x51 = param.Parameter()
            x52 = param.Parameter()
            x53 = param.Parameter()
            x54 = param.Parameter()
            x55 = param.Parameter()
            x56 = param.Parameter()
            x57 = param.Parameter()
            x58 = param.Parameter()
            x59 = param.Parameter()
            x60 = param.Parameter()
            x61 = param.Parameter()
            x62 = param.Parameter()
            x63 = param.Parameter()
            x64 = param.Parameter()
            x65 = param.Parameter()
            x66 = param.Parameter()
            x67 = param.Parameter()
            x68 = param.Parameter()
            x69 = param.Parameter()
            x70 = param.Parameter()
            x71 = param.Parameter()
            x72 = param.Parameter()
            x73 = param.Parameter()
            x74 = param.Parameter()
            x75 = param.Parameter()
            x76 = param.Parameter()
            x77 = param.Parameter()
            x78 = param.Parameter()
            x79 = param.Parameter()
            x80 = param.Parameter()
            x81 = param.Parameter()
            x82 = param.Parameter()
            x83 = param.Parameter()
            x84 = param.Parameter()
            x85 = param.Parameter()
            x86 = param.Parameter()
            x87 = param.Parameter()
            x88 = param.Parameter()
            x89 = param.Parameter()
            x90 = param.Parameter()
            x91 = param.Parameter()
            x92 = param.Parameter()
            x93 = param.Parameter()
            x94 = param.Parameter()
            x95 = param.Parameter()
            x96 = param.Parameter()
            x97 = param.Parameter()
            x98 = param.Parameter()
            x99 = param.Parameter()

        self.P1 = P1
        self.P10 = P10
        self.P100 = P100

    def time_1_parameters(self):
        self.P1()

    def time_10_parameters(self):
        self.P10()

    def time_100_parameters(self):
        self.P100()


class ParameterizedParamAccessSuite:

    def setup(self):
        class P1(param.Parameterized):
            x0 = param.Parameter()

        self.P1 = P1
        self.p1 = P1()

    def time_class(self):
        self.P1.param

    def time_instance(self):
        self.p1.param

class ParameterizedParamContainsSuite:

    def setup(self):
        class P1(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()

        self.P1 = P1
        self.p1 = P1()

    def time_class(self):
        'x5' in self.P1.param

    def time_instance(self):
        'x5' in self.p1.param


class ParameterizedSetattrSuite:

    def setup(self):
        class P1(param.Parameterized):
            x0 = param.Parameter()

        self.P1 = P1
        self.p1 = P1(x0=0)

    def time_class(self):
        self.P1.x0 = 1

    def time_instance(self):
        self.p1.x0 = 1


class ParameterizedDependsSuite:

    def time_declarative_1_parameter(self):
        class P(param.Parameterized):
            x0 = param.Parameter()

            @param.depends('x0')
            def foo0(self): pass

    def time_watch_1_parameter(self):
        class P(param.Parameterized):
            x0 = param.Parameter()

            @param.depends('x0', watch=True)
            def foo0(self): pass

    def time_declarative_10_parameters_separate_cb(self):
        class P(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()

            @param.depends('x0')
            def foo0(self): pass

            @param.depends('x1')
            def foo1(self): pass

            @param.depends('x2')
            def foo2(self): pass

            @param.depends('x3')
            def foo3(self): pass

            @param.depends('x4')
            def foo4(self): pass

            @param.depends('x5')
            def foo5(self): pass

            @param.depends('x6')
            def foo6(self): pass

            @param.depends('x7')
            def foo7(self): pass

            @param.depends('x8')
            def foo8(self): pass

            @param.depends('x9')
            def foo9(self): pass

    def time_declarative_10_parameters_shared_cb(self):
        class P(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()

            @param.depends('x0', 'x1', 'x2', 'x3', 'x4', 'x5', 'x6', 'x7', 'x8', 'x9')
            def foo(self): pass

    def time_watch_10_parameters_separate_cb(self):
        class P(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()

            @param.depends('x0', watch=True)
            def foo0(self): pass

            @param.depends('x1', watch=True)
            def foo1(self): pass

            @param.depends('x2', watch=True)
            def foo2(self): pass

            @param.depends('x3', watch=True)
            def foo3(self): pass

            @param.depends('x4', watch=True)
            def foo4(self): pass

            @param.depends('x5', watch=True)
            def foo5(self): pass

            @param.depends('x6', watch=True)
            def foo6(self): pass

            @param.depends('x7', watch=True)
            def foo7(self): pass

            @param.depends('x8', watch=True)
            def foo8(self): pass

            @param.depends('x9', watch=True)
            def foo9(self): pass

    def time_watch_10_parameters_shared_cb(self):
        class P(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()

            @param.depends('x0', 'x1', 'x2', 'x3', 'x4', 'x5', 'x6', 'x7', 'x8', 'x9', watch=True)
            def foo(self): pass


class ParameterizedDependsInstantiateSuite:

    def setup(self):
        class P1Declarative(param.Parameterized):
            x0 = param.Parameter()

            @param.depends('x0')
            def foo0(self): pass

        class P1Watch(param.Parameterized):
            x0 = param.Parameter()

            @param.depends('x0', watch=True)
            def foo0(self): pass

        class P10DeclarativeSeparate(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()

            @param.depends('x0')
            def foo0(self): pass

            @param.depends('x1')
            def foo1(self): pass

            @param.depends('x2')
            def foo2(self): pass

            @param.depends('x3')
            def foo3(self): pass

            @param.depends('x4')
            def foo4(self): pass

            @param.depends('x5')
            def foo5(self): pass

            @param.depends('x6')
            def foo6(self): pass

            @param.depends('x7')
            def foo7(self): pass

            @param.depends('x8')
            def foo8(self): pass

            @param.depends('x9')
            def foo9(self): pass

        class P10DeclarativeShared(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()

            @param.depends('x0', 'x1', 'x2', 'x3', 'x4', 'x5', 'x6', 'x7', 'x8', 'x9')
            def foo(self): pass

        class P10WatchSeparate(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()

            @param.depends('x0', watch=True)
            def foo0(self): pass

            @param.depends('x1', watch=True)
            def foo1(self): pass

            @param.depends('x2', watch=True)
            def foo2(self): pass

            @param.depends('x3', watch=True)
            def foo3(self): pass

            @param.depends('x4', watch=True)
            def foo4(self): pass

            @param.depends('x5', watch=True)
            def foo5(self): pass

            @param.depends('x6', watch=True)
            def foo6(self): pass

            @param.depends('x7', watch=True)
            def foo7(self): pass

            @param.depends('x8', watch=True)
            def foo8(self): pass

            @param.depends('x9', watch=True)
            def foo9(self): pass


        class P10WatchShared(param.Parameterized):
            x0 = param.Parameter()
            x1 = param.Parameter()
            x2 = param.Parameter()
            x3 = param.Parameter()
            x4 = param.Parameter()
            x5 = param.Parameter()
            x6 = param.Parameter()
            x7 = param.Parameter()
            x8 = param.Parameter()
            x9 = param.Parameter()

            @param.depends('x0', 'x1', 'x2', 'x3', 'x4', 'x5', 'x6', 'x7', 'x8', 'x9', watch=True)
            def foo(self): pass


        self.P1Declarative = P1Declarative
        self.P1Watch = P1Watch
        self.P10DeclarativeSeparate = P10DeclarativeSeparate
        self.P10DeclarativeShared = P10DeclarativeShared
        self.P10WatchSeparate = P10WatchSeparate
        self.P10WatchShared = P10WatchShared

    def time_declarative_1_parameter(self):
        self.P1Declarative()

    def time_watch_1_parameter(self):
        self.P1Watch()

    def time_declarative_10_parameters_separate_cb(self):
        self.P10DeclarativeSeparate()

    def time_declarative_10_parameters_shared_cb(self):
        self.P10DeclarativeShared()

    def time_watch_10_parameters_separate_cb(self):
        self.P10WatchSeparate()

    def time_watch_10_parameters_shared_cb(self):
        self.P10WatchShared()


class WatcherSuite:

    def setup(self):
        class P(param.Parameterized):
            x0 = param.Parameter(0)

            @param.depends('x0', watch=True)
            def foo0(self): pass

        self.p = P()

    def time_trigger(self):
        self.p.x0 += 1


class WatcherRegistrationSuite:
    """Register and remove watchers on a single parameter, separately from dispatch."""

    params = [100, 1000, 10000]
    param_names = ['n']
    number = 1

    def setup(self, n):
        class P(param.Parameterized):
            x = param.Integer()

        self.P = P
        self.p = P()
        watch = self.p.param.watch
        self.watchers = [watch(int, 'x') for _ in range(n)]

    def time_register(self, n):
        watch = self.P().param.watch
        for _ in range(n):
            watch(int, 'x')

    def time_unregister(self, n):
        unwatch = self.p.param.unwatch
        for watcher in self.watchers:
            unwatch(watcher)


class ResolvePathSuite:

    def setup(self):
        directory, filename = os.path.split(os.path.abspath(__file__))

        class P(param.Parameterized):
            path = param.Path(filename, search_paths=[directory], check_exists=True)

        self.P = P
        self.p = P()
        self.parameter = P.param.path
        self.filename = filename

    def time_class_read(self):
        _ = self.P.path

    def time_instance_read(self):
        _ = self.p.path

    def time_validate(self):
        self.parameter._validate(self.filename)


# Parameter types exercised by the value get/set suites below, as
# (type, constructor kwargs, a valid replacement value).
_VALUE_TYPES = {
    'Parameter': (param.Parameter, {'default': 1.0}, 2.0),
    'Number': (param.Number, {'default': 1.0, 'bounds': (0, 100)}, 2.0),
    'Integer': (param.Integer, {'default': 1}, 2),
    'Range': (param.Range, {'default': (0, 1), 'bounds': (0, 10)}, (0, 2)),
    'String': (param.String, {'default': 'a'}, 'b'),
    'Boolean': (param.Boolean, {'default': True}, False),
}


def _value_class(ptype):
    ptype_cls, kwargs, _ = _VALUE_TYPES[ptype]

    class P(param.Parameterized):
        x = ptype_cls(**kwargs)

    return P


class ParameterizedGetValueSuite:
    """
    Read a Parameter value, i.e. the Parameter.__get__ descriptor path.

    This is the single hottest operation in param: every attribute read on
    a Parameterized object dispatches through it.
    """

    params = list(_VALUE_TYPES)
    param_names = ['ptype']

    def setup(self, ptype):
        self.P = _value_class(ptype)
        self.p = self.P()
        # Warm up so the instance Parameter object already exists and this
        # measures the steady state rather than first-touch instantiation.
        self.p.x = _VALUE_TYPES[ptype][2]
        self.p.x

    def time_instance(self, ptype):
        self.p.x

    def time_class(self, ptype):
        self.P.x


class ParameterizedSetValueSuite:
    """
    Set a Parameter value, i.e. the Parameter.__set__ descriptor path,
    including validation and (absent) watcher dispatch.
    """

    params = list(_VALUE_TYPES)
    param_names = ['ptype']

    def setup(self, ptype):
        self.P = _value_class(ptype)
        self.p = self.P()
        self.value = _VALUE_TYPES[ptype][2]
        # Force instance Parameter creation up front so this measures the
        # steady state, not the one-off copy done on the first set.
        self.p.x = self.value

    def time_instance(self, ptype):
        self.p.x = self.value

    def time_class(self, ptype):
        self.P.x = self.value


class ParameterizedFirstSetValueSuite:
    """
    First set of a per_instance Parameter, which shallow-copies the class
    Parameter object onto the instance (see ``_instantiate_param_obj``).
    """

    def setup(self):
        self.P = _value_class('Number')

    def time_instantiate_and_first_set(self):
        p = self.P()
        p.x = 2.0


class ParameterBoundSlotSuite:

    def __init__(self):
        class Parent(param.Parameterized):
            x = param.Number(1.0, bounds=(0, 10))

        self.parent = Parent
        self.p = Parent.param.x

    def time_slot_reads(self):
        p = self.p
        p.owner
        p.name
        p.precedence
        p.default

    def time_subclass_creation(self):
        class Child(self.parent):
            x = param.Number(step=0.5)


class ParameterBoundConstraintSuite:

    params = ['Number', 'Integer', 'Range']
    param_names = ['ptype']

    def setup(self, ptype):
        self.p = _value_class(ptype).param.x

    def time_constraint_reads(self, ptype):
        p = self.p
        p.bounds
        p.inclusive_bounds
        p.softbounds
        p.step

    def time_get_soft_bounds(self, ptype):
        self.p.get_soft_bounds()


class ParameterUnboundSlotSuite:

    def setup(self):
        self.p = param.Number(default=1.0)

    def time_undefined_slot(self):
        # Never passed to the constructor, so resolved via _slot_defaults.
        self.p.bounds

    def time_concrete_slot(self):
        # Explicitly passed to the constructor, so no fallback.
        self.p.default


class DependencyInfoSuite:

    def setup(self):
        class Source(param.Parameterized):
            value = param.Number(1)

        self.value = Source().param.value
        self.bound = param.bind(abs, self.value)
        self.nested = param.bind(abs, self.bound)
        self.deep = param.bind(abs, self.nested)
        self.time_resolve_deep()
        self.time_read_parameter()
        self.time_read_nested_values()

    def time_bind(self):
        param.bind(abs, self.value)

    def time_bind_nested(self):
        param.bind(abs, self.bound)

    def time_rx(self):
        param.rx(self.value)

    def time_resolve_deep(self):
        return param.parameterized.resolve_ref(self.deep)

    def time_read_parameter(self):
        return self.bound._dinfo['kw']['__arg0']

    def time_read_nested_values(self):
        return tuple(self.nested._dinfo['kw'].values())


class RxChainSuite:
    """Value write on the root of a chain of ``n`` ``rx`` nodes with a watcher on the tail."""

    params = [100, 400, 800]
    param_names = ['n']

    def setup(self, n):
        self.root = param.rx(0)
        node = self.root
        for _ in range(n):
            node = node + 1
        node.rx.watch(lambda value: None)
        self.i = 0

    def time_root_write(self, n):
        self.i += 1
        self.root.rx.value = self.i


class RxFanOutSuite:
    """Value write on a root read by ``n`` ``rx`` nodes, each with a watcher."""

    params = [100, 1000]
    param_names = ['n']

    def setup(self, n):
        self.root = param.rx(0)
        self.children = [self.root + i for i in range(n)]
        for child in self.children:
            child.rx.watch(lambda value: None)
        self.i = 0

    def time_root_write(self, n):
        self.i += 1
        self.root.rx.value = self.i


class RxAllowRefsFanOutSuite:
    """Value write on a root read through ``allow_refs`` by ``n`` Parameterized objects."""

    params = [100, 1000]
    param_names = ['n']

    def setup(self, n):
        class Source(param.Parameterized):
            a = param.Integer(0)

        class Consumer(param.Parameterized):
            value = param.Parameter(allow_refs=True)

        self.source = Source()
        root = self.source.param.a.rx() + 1
        self.consumers = [Consumer(value=root + i) for i in range(n)]
        self.i = 0

    def time_root_write(self, n):
        self.i += 1
        self.source.a = self.i


class RxRedefineSuite:
    """
    Redefine the second node of a chain of ``n`` ``rx`` nodes with a watcher
    on the tail, alternating between sources with distinct values so every
    redefine delivers a new value.
    """

    params = [100, 400, 800]
    param_names = ['n']

    def setup(self, n):
        self.sources = [param.rx(0), param.rx(10)]
        self.head = self.sources[0] + 1
        node = self.head
        for _ in range(n):
            node = node + 1
        self.calls = []
        node.rx.watch(self.calls.append)
        self.tail = node
        self.i = 0

    def time_redefine(self, n):
        self.i += 1
        self.head.rx.redefine(self.sources[self.i % 2])

    def teardown(self, n):
        assert len(self.calls) == self.i


class RxRedefineWatchWideSuite:
    """Alternate between disjoint sums of 100 roots with n subscribers."""

    params = [100, 1000]
    param_names = ['n']

    def setup(self, n):
        def build(offset):
            total = param.rx(offset)
            for i in range(1, 100):
                total = total + param.rx(i + offset)
            return total

        self.sources = [build(0), build(1)]
        self.node = self.sources[0] + 0
        self.calls = 0
        for _ in range(n):
            self.node.rx.watch(self.record)
        self.i = 0

    def record(self, value):
        self.calls += 1

    def time_redefine(self, n):
        self.i += 1
        self.node.rx.redefine(self.sources[self.i % 2])

    def teardown(self, n):
        assert self.calls == n * self.i


class RxComposeSuite:
    """Compose ``n`` operator nodes on a chain, reading each one as it is added."""

    params = [100, 200]
    param_names = ['n']

    def setup(self, n):
        class Source(param.Parameterized):
            a = param.Integer(1)

        self.source = Source()

    def time_compose_and_read(self, n):
        node = param.rx(param.bind(lambda a: a, self.source.param.a))
        nodes = [node]
        for i in range(n):
            node = node + nodes[i // 2]
            nodes.append(node)
            node.rx.value


class RxDiamondSuite:
    """Build ``depth`` stacked diamonds of function-rooted ``rx`` nodes and read their value and dependencies."""

    params = [10, 16]
    param_names = ['depth']

    def setup(self, depth):
        class Source(param.Parameterized):
            a = param.Integer(1)

        self.source = Source()

    def _build(self, depth):
        node = param.rx(param.bind(lambda a: a, self.source.param.a))
        for _ in range(depth):
            left = param.rx(param.bind(lambda a: a, node))
            right = param.rx(param.bind(lambda a: a, node))
            node = param.rx(param.bind(lambda a, b: a + b, left, right))
        node.rx.value
        node.rx.dependencies
        return node

    def time_build_and_read_dependencies(self, depth):
        self._build(depth)

    def track_build_dependencies_memory(self, depth):
        import gc
        import tracemalloc

        gc.collect()
        tracemalloc.start()
        try:
            node = self._build(depth)
            return tracemalloc.get_traced_memory()[0]
        finally:
            tracemalloc.stop()
            del node

    track_build_dependencies_memory.unit = 'bytes'
