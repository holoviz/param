import datetime as dt
import json

import numpy as np
import pandas as pd

import param


class Flat(param.Parameterized):
    s0 = param.String(default='alpha')
    s1 = param.String(default='beta')
    s2 = param.String(default='gamma', allow_None=True)
    i0 = param.Integer(default=1, bounds=(0, 100))
    i1 = param.Integer(default=2)
    i2 = param.Integer(default=3)
    n0 = param.Number(default=0.5, bounds=(0, 1))
    n1 = param.Number(default=1.5)
    n2 = param.Number(default=2.5)
    b0 = param.Boolean(default=True)
    b1 = param.Boolean(default=False)
    sel0 = param.Selector(default='a', objects=['a', 'b', 'c'])
    sel1 = param.Selector(default=1, objects=[1, 2, 3])
    lsel = param.ListSelector(default=['a'], objects=['a', 'b', 'c'])
    date = param.Date(default=dt.datetime(2024, 1, 1))
    tup = param.NumericTuple(default=(1.0, 2.0))
    rng = param.Range(default=(0, 10))
    lst = param.List(default=['x', 'y', 'z'], item_type=str)
    dct = param.Dict(default={'a': 1, 'b': 'two'})
    color = param.Color(default='#ff0000')


class Leaf(param.Parameterized):
    label = param.String(default='leaf')
    value = param.Number(default=1.0)
    flag = param.Boolean(default=True)
    choice = param.Selector(default='a', objects=['a', 'b', 'c'])


class Mid(param.Parameterized):
    title = param.String(default='mid')
    leaf = param.ClassSelector(class_=Leaf)
    leaves = param.List(item_type=Leaf)


class Root(param.Parameterized):
    name_ = param.String(default='root')
    count = param.Integer(default=0)
    mid = param.ClassSelector(class_=Mid)
    mids = param.List(item_type=Mid)


class Data(param.Parameterized):
    frame = param.DataFrame()
    values = param.List(item_type=int)


def _leaf(i):
    return Leaf(label=f'leaf{i}', value=float(i), flag=bool(i % 2), choice='abc'[i % 3])


def _mid(i):
    return Mid(title=f'mid{i}', leaf=_leaf(i), leaves=[_leaf(i * 10 + j) for j in range(4)])


def _make(model):
    if model == 'flat':
        obj = Flat(
            s0='one', i0=42, n0=0.25, b0=False, sel0='b', lsel=['a', 'c'],
            date=dt.datetime(2025, 6, 1), lst=['p', 'q'], dct={'k': [1, 2, 3]},
        )
        return obj, 'n0'
    elif model == 'nested':
        return Root(count=3, mid=_mid(0), mids=[_mid(i) for i in range(1, 5)]), 'mid'
    else:
        frame = pd.DataFrame({
            'a': np.arange(1000),
            'b': np.linspace(0, 1, 1000),
            'c': [f'row{i}' for i in range(1000)],
        })
        return Data(frame=frame, values=list(range(1000))), 'values'


def _supported(fn):
    try:
        fn()
    except Exception as e:
        raise NotImplementedError(f'Not supported on this commit: {e!r}') from e


class _Base:

    params = ['flat', 'nested', 'data']
    param_names = ['model']


class SerializeSuite(_Base):

    def setup(self, model):
        self.obj, self.pname = _make(model)
        _supported(self.obj.param.serialize_parameters)

    def time_serialize_parameters(self, model):
        self.obj.param.serialize_parameters()

    def peakmem_serialize_parameters(self, model):
        self.obj.param.serialize_parameters()

    def time_serialize_value(self, model):
        self.obj.param.serialize_value(self.pname)


class DeserializeSuite(_Base):

    def setup(self, model):
        self.obj, self.pname = _make(model)
        _supported(self.obj.param.serialize_parameters)
        self.serialized = self.obj.param.serialize_parameters()
        self.value = self.obj.param.serialize_value(self.pname)
        _supported(lambda: type(self.obj).param.deserialize_parameters(self.serialized))
        _supported(lambda: type(self.obj).param.deserialize_value(self.pname, self.value))

    def time_deserialize_parameters(self, model):
        type(self.obj).param.deserialize_parameters(self.serialized)

    def peakmem_deserialize_parameters(self, model):
        type(self.obj).param.deserialize_parameters(self.serialized)

    def time_deserialize_value(self, model):
        type(self.obj).param.deserialize_value(self.pname, self.value)


class SchemaSuite(_Base):

    def setup(self, model):
        self.cls = type(_make(model)[0])
        _supported(self.cls.param.schema)

    def time_schema(self, model):
        self.cls.param.schema()

    def time_schema_dumps(self, model):
        json.dumps(self.cls.param.schema())


class DictSuite(_Base):
    """to_dict/from_dict and the dict-mode schema (only on commits that have them)."""

    def setup(self, model):
        self.obj, _ = _make(model)
        if not hasattr(self.obj.param, 'to_dict'):
            raise NotImplementedError('to_dict/from_dict not available')
        self.cls = type(self.obj)
        # DataFrame is not a safe type, so the data model uses safe=False.
        self.kwargs = {'safe': model != 'data'}
        if model == 'nested':
            self.kwargs['registry'] = {'Leaf': Leaf, 'Mid': Mid}
        self.data = self.obj.param.to_dict(**self.kwargs)

    def time_to_dict(self, model):
        self.obj.param.to_dict(**self.kwargs)

    def peakmem_to_dict(self, model):
        self.obj.param.to_dict(**self.kwargs)

    def time_from_dict(self, model):
        self.cls.param.from_dict(self.data, **self.kwargs)

    def peakmem_from_dict(self, model):
        self.cls.param.from_dict(self.data, **self.kwargs)

    def time_schema_dict(self, model):
        self.cls.param.schema(mode='dict', **self.kwargs)
