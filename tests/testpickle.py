import pickle

from pathlib import Path

import param
import pytest

try:
    import cloudpickle
except (AttributeError, ModuleNotFoundError):
    # Not installed or PyPy on Windows
    cloudpickle = None
try:
    import numpy as np
except ModuleNotFoundError:
    np = None
try:
    import pandas as pd
except ModuleNotFoundError:
    pd = None


def eq(o1, o2):
    if not sorted(o1.param) == sorted(o2.param):
        return False

    for pname in o1.param:
        if getattr(o1, pname) != getattr(o2, pname):
            return False
    return True


@pytest.fixture
def pickler(request):
    if request.param is None:
        pytest.skip('cloudpickle not available')
    return request.param


@pytest.mark.parametrize('pickler', [cloudpickle, pickle], indirect=True)
def test_pickle_unbound_parameter(pickler):
    """Only omitted slots inherit after a round trip, even if a default was read."""
    n = param.Number(step=None)
    assert n.default == 0
    restored = pickler.loads(pickler.dumps(n))

    class Parent(param.Parameterized):
        x = param.Number(3, step=2)

    class Child(Parent):
        x = restored

    assert Child.x == 3
    assert Child.param.x.step is None


def test_load_legacy_parameter():
    # pickle.dumps(param.Number(step=2), protocol=4) on 75392f7, before
    # unbound Parameters kept track of omitted slots across pickling.
    n = pickle.loads(
        b'\x80\x04\x95H\x01\x00\x00\x00\x00\x00\x00'
        b'\x8c\x10param.parameters\x94'
        b'\x8c\x06Number\x94\x93\x94)\x81\x94}\x94('
        b'\x8c\x04name\x94N'
        b'\x8c\x07default\x94G\x00\x00\x00\x00\x00\x00\x00\x00'
        b'\x8c\x0fdefault_factory\x94N'
        b'\x8c\x03doc\x94N'
        b'\x8c\nprecedence\x94N'
        b'\x8c\x0binstantiate\x94\x89'
        b'\x8c\x08constant\x94\x89'
        b'\x8c\x08readonly\x94\x89'
        b'\x8c\x14pickle_default_value\x94\x88'
        b'\x8c\nallow_None\x94\x89'
        b'\x8c\x0cper_instance\x94\x88'
        b'\x8c\x08watchers\x94}\x94'
        b'\x8c\x05owner\x94N'
        b'\x8c\nallow_refs\x94\x89'
        b'\x8c\x0bnested_refs\x94\x89'
        b'\x8c\x06_label\x94N'
        b'\x8c\x08metadata\x94N'
        b'\x8c\x06bounds\x94N'
        b'\x8c\nsoftbounds\x94N'
        b'\x8c\x10inclusive_bounds\x94\x88\x88\x86\x94'
        b'\x8c\x04step\x94K\x02ub.'
    )
    assert n.default == 0
    assert n.step == 2
    assert n.bounds is None


# The 2.5.0 pickles depend on this class's module path and parameter names.
class RefPair(param.Parameterized):
    a = param.Integer(allow_refs=True)
    b = param.Integer(allow_refs=True)
    items = param.List(allow_refs=True, nested_refs=True)

    @param.depends('b')
    async def doubled(self):
        return 2 * self.b


@pytest.mark.parametrize(('fixture', 'expected'), [('pair', 20), ('async', 40)])
def test_unpickle_grouped_refs(fixture, expected):
    """Param 2.5 shared a watcher for a=src.param.a and b=src.param.b or src.doubled."""
    path = Path(__file__).parent / 'pickles' / f'{fixture}-2.5.0.pkl'
    src, dst = pickle.loads(path.read_bytes())
    dst.a = 10
    src.b = 20
    assert (dst.a, dst.b) == (10, expected)
    dst.b = 30
    assert not src.param.watchers['b']['value']


def test_unpickle_grouped_ref_chain():
    """The middle object is both a grouped target and the source of another pair."""
    path = Path(__file__).parent / 'pickles' / 'chain-2.5.0.pkl'
    src, mid, dst = pickle.loads(path.read_bytes())
    dst.a = 10
    mid.a = 20
    src.b = 30
    assert (mid.a, mid.b) == (20, 30)
    assert (dst.a, dst.b) == (10, 30)
    for source in (src, mid):
        assert not source.param.watchers['a']['value']
        assert len(source.param.watchers['b']['value']) == 1

    dst.b = 40
    mid.b = 50
    assert not mid.param.watchers['b']['value']
    assert not src.param.watchers['b']['value']


def test_unpickle_grouped_nested_refs():
    """Restore a target saved before its sources, with items=[left.param.b, right.param.a]."""
    path = Path(__file__).parent / 'pickles' / 'mixed-2.5.0.pkl'
    dst, left, right = pickle.loads(path.read_bytes())
    dst.a = right.param.b
    left.b = 3
    assert dst.items == [3, 0]
    right.a = 4
    right.b = 5
    assert dst.items == [3, 4]
    assert dst.a == 5


class P1(param.Parameterized):
    x = param.Parameter()

@pytest.mark.parametrize('pickler', [cloudpickle, pickle], indirect=True)
@pytest.mark.parametrize('protocol', [0, pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL])
def test_pickle_simple_class(pickler, protocol):
    s = pickler.dumps(P1, protocol=protocol)
    cls = pickler.loads(s)
    assert cls is P1


@pytest.mark.parametrize('pickler', [cloudpickle, pickle], indirect=True)
@pytest.mark.parametrize('protocol', [0, pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL])
def test_pickle_simple_instance(pickler, protocol):
    p = P1()
    s = pickler.dumps(p, protocol=protocol)
    inst = pickler.loads(s)
    assert eq(p, inst)


@pytest.mark.parametrize('pickler', [cloudpickle, pickle], indirect=True)
@pytest.mark.parametrize('protocol', [0, pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL])
def test_pickle_simple_instance_modif_after(pickler, protocol):
    p = P1()
    s = pickler.dumps(p, protocol=protocol)
    p.x = 'modified'
    inst = pickler.loads(s)
    assert not eq(p, inst)
    assert inst.x is None


class P2(param.Parameterized):
    a = param.Parameter()
    b = param.String()
    c = param.Dynamic()
    d = param.Number()
    e = param.Integer()
    f = param.Action()
    g = param.Event()
    h = param.Callable()
    i = param.Tuple()
    k = param.NumericTuple()
    l = param.Range()
    m = param.XYCoordinates()
    n = param.CalendarDateRange()
    o = param.DateRange()
    p = param.List()
    q = param.HookList()
    r = param.Path()
    s = param.Filename()
    t = param.Foldername()
    u = param.Date()
    v = param.CalendarDate()
    w = param.Selector()
    x = param.ObjectSelector()
    y = param.FileSelector()
    z = param.ListSelector()
    aa = param.MultiFileSelector()
    ab = param.ClassSelector(class_=type(None))
    ac = None if pd is None else param.Series()
    ad = param.Dict()
    ae = None if pd is None else param.DataFrame()
    af = None if np is None else param.Array()


@pytest.mark.parametrize('pickler', [cloudpickle, pickle], indirect=True)
@pytest.mark.parametrize('protocol', [0, pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL])
def test_pickle_all_parameters_class(pickler, protocol):
    s = pickler.dumps(P2, protocol=protocol)
    cls = pickler.loads(s)
    assert cls is P2


@pytest.mark.parametrize('pickler', [cloudpickle, pickle], indirect=True)
@pytest.mark.parametrize('protocol', [0, pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL])
def test_pickle_all_parameters_instance(pickler, protocol):
    p = P2()
    s = pickler.dumps(p, protocol=protocol)
    inst = pickler.loads(s)
    assert eq(p, inst)


class P3(param.Parameterized):
    a = param.Integer(0)
    count = param.Integer(0)

    @param.depends("a", watch=True)
    def cb(self):
        self.count += 1


@pytest.mark.parametrize('pickler', [cloudpickle, pickle], indirect=True)
@pytest.mark.parametrize('protocol', [0, pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL])
def test_pickle_depends_watch_class(pickler, protocol):
    s = pickler.dumps(P3, protocol=protocol)
    cls = pickler.loads(s)
    assert cls is P3


@pytest.mark.parametrize('pickler', [cloudpickle, pickle], indirect=True)
@pytest.mark.parametrize('protocol', [0, pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL])
def test_pickle_depends_watch_instance(pickler, protocol):
    # https://github.com/holoviz/param/issues/757
    p = P3()
    s = pickler.dumps(p, protocol=protocol)
    inst = pickler.loads(s)
    assert eq(p, inst)

    inst.a += 1
    assert inst.count == 1


class P4(param.Parameterized):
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


@pytest.mark.parametrize('pickler', [cloudpickle, pickle], indirect=True)
@pytest.mark.parametrize('protocol', [0, pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL])
def test_pickle_complex_depends_class(pickler, protocol):
    s = pickler.dumps(P4, protocol=protocol)
    cls = pickler.loads(s)
    assert cls is P4


@pytest.mark.parametrize('pickler', [cloudpickle, pickle], indirect=True)
@pytest.mark.parametrize('protocol', [0, pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL])
def test_pickle_complex_depends_instance(pickler, protocol):
    p = P4()
    s = pickler.dumps(p, protocol=protocol)
    inst = pickler.loads(s)
    assert eq(p, inst)


@pytest.mark.skipif(cloudpickle is None, reason='cloudpickle not available')
@pytest.mark.parametrize('protocol', [0, pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL])
def test_issue_757(protocol):
    # https://github.com/holoviz/param/issues/759
    class P(param.Parameterized):
        a = param.Parameter()

    p = P()
    s = cloudpickle.dumps(p, protocol=protocol)
    inst = cloudpickle.loads(s)
    assert eq(p, inst)
