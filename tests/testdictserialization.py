"""Tests for safe dict-native (de)serialization, Parameter traits, and Draft 2020-12 schemas."""
from __future__ import annotations

import datetime as dt
import json
import pickle
import re
import tempfile
import traceback
from pathlib import Path

import numbergen
import param
import pytest

from param.serializer import (
    DRAFT_2020_12_SCHEMA,
    REDACTED,
    UnsafeserializableException,
    UnserializableException,
)

try:
    import jsonschema
    from jsonschema import Draft202012Validator, FormatChecker
except ModuleNotFoundError:
    jsonschema = None
    Draft202012Validator = None
    FormatChecker = None

# The legacy schema (mode='json') is deprecated; testjsonserialization checks the warning.
pytestmark = pytest.mark.filterwarnings("ignore:The legacy JSON schema:DeprecationWarning")

try:
    import numpy as np
except ModuleNotFoundError:
    np = None

try:
    import pandas as pd
except ModuleNotFoundError:
    pd = None


needs_jsonschema = pytest.mark.skipif(
    Draft202012Validator is None, reason='jsonschema is not available'
)
needs_numpy = pytest.mark.skipif(np is None, reason='numpy is not available')
needs_pandas = pytest.mark.skipif(pd is None, reason='pandas is not available')


# ---------------------------------------------------------------------------
# Sample config classes used across tests
# ---------------------------------------------------------------------------


class FullPrimitives(param.Parameterized):
    """A configuration covering all safe primitive parameter types."""

    text = param.String(default='hello', regex=r'^[a-zA-Z0-9_-]+$', doc='Identifier text')
    opt_text = param.String(default=None, allow_None=True, label='Optional Text')
    num = param.Number(default=2.5, bounds=(0.0, 10.0), inclusive_bounds=(True, False))
    mag = param.Magnitude(default=0.5)
    count = param.Integer(default=3, bounds=(0, 100), inclusive_bounds=(False, True))
    flag = param.Boolean(default=True)
    opt_flag = param.Boolean(default=None, allow_None=True)
    color = param.Color(default='#336699')
    created = param.Date(default=dt.datetime(2025, 1, 15, 10, 30, 0))
    day = param.CalendarDate(default=dt.date(2025, 1, 15))
    window = param.DateRange(
        default=(dt.datetime(2025, 1, 1, 0, 0), dt.datetime(2025, 1, 31, 23, 59))
    )
    day_window = param.CalendarDateRange(
        default=(dt.date(2025, 1, 1), dt.date(2025, 1, 31))
    )
    span = param.Range(default=(1.0, 5.0), bounds=(0.0, 10.0))
    coords = param.XYCoordinates(default=(1.5, 2.5))
    nums = param.NumericTuple(default=(1, 2, 3), length=3)
    pair = param.Tuple(default=('a', 1), length=2)
    choice = param.Selector(default='fast', objects=['fast', 'accurate', 'balanced'])
    labeled_choice = param.Selector(default=1, objects={'One': 1, 'Two': 2})
    obj_choice = param.ObjectSelector(default='x', objects=['x', 'y'])
    multi = param.ListSelector(default=['a'], objects=['a', 'b', 'c'])
    typed_list = param.List(default=[1, 2], item_type=int, bounds=(1, 5))
    free_list = param.List(default=['a', 1, {'k': True}])
    mapping = param.Dict(default={'nested': [1, 2, {'ok': True}]})
    prim_cls = param.ClassSelector(default='hi', class_=(str, int))


class BaseFilter(param.Parameterized):
    field = param.String(default='')


class RangeFilter(BaseFilter):
    low = param.Number(default=0.0)
    high = param.Number(default=1.0)


class ValuesFilter(BaseFilter):
    values = param.List(default=[], item_type=str)


class UnregisteredFilter(BaseFilter):
    extra = param.Integer(default=0)


class ChartConfig(param.Parameterized):
    title = param.String(default='Untitled')
    primary_filter = param.ClassSelector(class_=BaseFilter, default=None, allow_None=True)
    filters = param.List(default=[], item_type=BaseFilter)


class TreeNode(param.Parameterized):
    label = param.String(default='root')
    children = param.List(default=[], item_type=None)


# Wire recursive item_type after class definition
TreeNode.param.children.item_type = TreeNode


class SingleChild(param.Parameterized):
    x = param.Integer(default=1, bounds=(0, 10))


class SingleParent(param.Parameterized):
    child = param.ClassSelector(class_=SingleChild, default=None, allow_None=True)


class StrictModel(param.Model):
    host: str
    port: int = param.Field(default=8080, bounds=(1, 65535))
    api_key: str = param.Field(default='', secret=True)
    runtime_cache: dict = param.Field(default_factory=dict, serializable=False)


class CustomObject:
    pass


# ---------------------------------------------------------------------------
# 1. Parameter traits: serializable & secret
# ---------------------------------------------------------------------------


class TestParameterTraits:
    def test_defaults(self):
        class C(param.Parameterized):
            a = param.String(default='x')
            b = param.String(default='y', serializable=False)
            c = param.String(default='z', secret=True)

        assert C.param.a.serializable is True
        assert C.param.a.secret is False
        assert C.param.b.serializable is False
        assert C.param.b.secret is False
        assert C.param.c.serializable is True
        assert C.param.c.secret is True

    def test_trait_inheritance(self):
        class Base(param.Parameterized):
            token = param.String(default='', secret=True)
            cache = param.Dict(default={}, serializable=False)

        class Sub(Base):
            token = param.String(default='override')
            cache = param.Dict(default={'a': 1})

        assert Sub.param.token.secret is True
        assert Sub.param.cache.serializable is False

    def test_serializable_false_opts_out_of_dict_and_schema(self):
        class Node(param.Parameterized):
            title = param.String(default='Chart')
            data = param.Parameter(default=CustomObject(), serializable=False)
            callback = param.Callable(default=lambda x: x, serializable=False)
            trigger = param.Event(serializable=False)

        node = Node(title='Sales')
        d = node.param.to_dict(exclude_defaults=True)
        assert d == {'title': 'Sales'}

        full = node.param.to_dict()
        assert 'title' in full
        assert 'data' not in full
        assert 'callback' not in full
        assert 'trigger' not in full

        schema = Node.param.schema(mode='dict', properties_only=False)
        assert 'title' in schema['properties']
        assert 'data' not in schema['properties']
        assert 'callback' not in schema['properties']
        assert 'trigger' not in schema['properties']

    def test_serializable_false_rejected_in_from_dict_by_default(self):
        class Node(param.Parameterized):
            title = param.String(default='Chart')
            data = param.Parameter(default=None, serializable=False)

        with pytest.raises(param.ValidationError) as exc_info:
            Node.param.from_dict({'title': 'Sales', 'data': '/etc/passwd'})
        assert len(exc_info.value.errors) == 1
        assert exc_info.value.errors[0]['path'] == 'data'
        assert exc_info.value.errors[0]['code'] == 'unknown_field'

        # With unknown="ignore", runtime attribute remains untouched
        node = Node.param.from_dict({'title': 'Sales', 'data': 'ignored'}, unknown='ignore')
        assert node.title == 'Sales'
        assert node.data is None

    def test_secret_redaction_and_hooks(self):
        class Conn(param.Parameterized):
            host = param.String(default='localhost')
            api_key = param.String(default='', secret=True)
            opt_secret = param.String(default=None, allow_None=True, secret=True)

        conn = Conn(host='db.local', api_key='sk-live-secret-123')
        d = conn.param.to_dict()
        assert d['host'] == 'db.local'
        assert d['api_key'] == REDACTED
        assert 'sk-live-secret-123' not in str(d)
        assert d['opt_secret'] is None

        # Custom hook returning secret reference
        seen = []

        def ref_hook(name, value, p):
            seen.append((name, value, p.secret))
            if value is None:
                return param.Skip
            return f'${{{name.upper()}}}'

        d_ref = conn.param.to_dict(secret_handler=ref_hook)
        assert d_ref['api_key'] == '${API_KEY}'
        assert 'opt_secret' not in d_ref
        assert ('api_key', 'sk-live-secret-123', True) in seen

        # Resolve secret reference back on from_dict
        vault = {'${API_KEY}': 'sk-resolved-999'}
        loaded = Conn.param.from_dict(
            {'host': 'db.local', 'api_key': '${API_KEY}'},
            secret_resolver=lambda name, val, p: vault[val],
        )
        assert loaded.api_key == 'sk-resolved-999'

        # Resolver error is aggregated into ValidationError
        with pytest.raises(param.ValidationError) as exc_info:
            Conn.param.from_dict(
                {'host': 123, 'api_key': '${MISSING}'},
                secret_resolver=lambda name, val, p: vault[val],
            )
        paths = {e['path'] for e in exc_info.value.errors}
        assert paths == {'host', 'api_key'}

    def test_secret_schema_write_only_and_no_default_leak(self):
        class Auth(param.Parameterized):
            password = param.String(default='supersecret', secret=True)

        schema = Auth.param.schema(mode='dict', properties_only=False)
        prop = schema['properties']['password']
        assert prop['writeOnly'] is True
        assert 'default' not in prop


# ---------------------------------------------------------------------------
# 2. All allowed types round-trip (class & instance level)
# ---------------------------------------------------------------------------


class TestPrimitiveTypesRoundTrip:
    def test_full_primitives_round_trip(self):
        obj = FullPrimitives(
            name='cfg_1',
            text='updated_1',
            opt_text='present',
            num=7.25,
            mag=0.75,
            count=42,
            flag=False,
            opt_flag=True,
            color='crimson',
            created=dt.datetime(2026, 6, 1, 14, 22, 33, 123456),
            day=dt.date(2026, 6, 1),
            window=(dt.datetime(2026, 1, 1, 8, 0), dt.datetime(2026, 6, 1, 18, 0)),
            day_window=(dt.date(2026, 1, 1), dt.date(2026, 6, 1)),
            span=(2.0, 8.5),
            coords=(10.0, -3.5),
            nums=(4, 5, 6),
            pair=('z', 99),
            choice='accurate',
            labeled_choice=2,
            obj_choice='y',
            multi=['a', 'c'],
            typed_list=[10, 20, 30],
            free_list=[None, True, 3, 4.5, 's', [1], {'a': 'b'}],
            mapping={'a': 1, 'b': [True, None, {'c': 'd'}]},
            prim_cls=123,
        )

        data = obj.param.to_dict()
        # Verify plain native types only
        assert isinstance(data['created'], str)
        assert isinstance(data['day'], str)
        assert isinstance(data['span'], list)
        assert isinstance(data['window'], list)
        assert isinstance(data['day_window'], list)
        assert isinstance(data['coords'], list)
        assert isinstance(data['nums'], list)
        assert isinstance(data['pair'], list)

        restored = FullPrimitives.param.from_dict(data)
        assert restored.name == 'cfg_1'
        assert restored.text == 'updated_1'
        assert restored.opt_text == 'present'
        assert restored.num == 7.25
        assert restored.mag == 0.75
        assert restored.count == 42
        assert restored.flag is False
        assert restored.opt_flag is True
        assert restored.color == 'crimson'
        assert restored.created == dt.datetime(2026, 6, 1, 14, 22, 33, 123456)
        assert restored.day == dt.date(2026, 6, 1)
        assert restored.window == (dt.datetime(2026, 1, 1, 8, 0), dt.datetime(2026, 6, 1, 18, 0))
        assert restored.day_window == (dt.date(2026, 1, 1), dt.date(2026, 6, 1))
        assert restored.span == (2.0, 8.5)
        assert restored.coords == (10.0, -3.5)
        assert restored.nums == (4, 5, 6)
        assert restored.pair == ('z', 99)
        assert restored.choice == 'accurate'
        assert restored.labeled_choice == 2
        assert restored.obj_choice == 'y'
        assert restored.multi == ['a', 'c']
        assert restored.typed_list == [10, 20, 30]
        assert restored.free_list == [None, True, 3, 4.5, 's', [1], {'a': 'b'}]
        assert restored.mapping == {'a': 1, 'b': [True, None, {'c': 'd'}]}
        assert restored.prim_cls == 123

    def test_instance_level_from_dict_updates_in_place(self):
        obj = FullPrimitives(text='initial', count=5)
        returned = obj.param.from_dict({'text': 'updated', 'count': 10, 'flag': False})
        assert returned is obj
        assert obj.text == 'updated'
        assert obj.count == 10
        assert obj.flag is False

    def test_instance_level_round_trip_with_constant_and_readonly(self):
        class Meta(param.Parameterized):
            version = param.Integer(default=1, readonly=True)
            kind = param.String(default='v1', constant=True)
            title = param.String(default='a')

        m = Meta(kind='custom', title='b')
        d = m.param.to_dict()
        # Class-level round-trip succeeds when readonly matches default
        m2 = Meta.param.from_dict(d)
        assert m2.version == 1
        assert m2.kind == 'custom'
        assert m2.title == 'b'

        # Instance-level round-trip succeeds when constant & readonly unchanged
        m.param.from_dict({**d, 'title': 'c'})
        assert m.title == 'c'

        # Mutating constant or readonly reports ValidationError
        with pytest.raises(param.ValidationError) as exc_info:
            m.param.from_dict({'version': 2, 'kind': 'other'})
        codes = {e['path']: e['code'] for e in exc_info.value.errors}
        assert codes == {'version': 'readonly', 'kind': 'constant'}

    def test_strict_bool_vs_int_and_number(self):
        class S(param.Parameterized):
            i = param.Integer(default=1)
            n = param.Number(default=1.0)
            r = param.Range(default=(0.0, 1.0))
            sel = param.Selector(default=1, objects=[1, 2])
            ls = param.ListSelector(default=[1], objects=[1, 2])
            li = param.List(default=[1], item_type=int)
            b = param.Boolean(default=True)

        with pytest.raises(param.ValidationError) as exc_info:
            S.param.from_dict({
                'i': True,
                'n': False,
                'r': [False, True],
                'sel': True,
                'ls': [True],
                'li': [True],
                'b': 1,
            })
        paths = {e['path'] for e in exc_info.value.errors}
        assert paths == {'i', 'n', 'r[0]', 'r[1]', 'sel', 'ls[0]', 'li[0]', 'b'}

    def test_empty_selector_selection_round_trips(self):
        # ListSelector/ObjectSelector default to None (no selection)
        # without allow_None, so to_dict writes None for them; that
        # output must be readable back and allowed by the schema.
        class S(param.Parameterized):
            multi = param.ListSelector(objects=['a', 'b'])
            single = param.ObjectSelector(objects=[1, 2])
            chosen = param.ListSelector(default=['a'], objects=['a', 'b'])

        exported = S().param.to_dict()
        assert exported == {'multi': None, 'single': None, 'chosen': ['a']}
        assert S.param.from_dict(exported).param.to_dict() == exported

        # Applying the empty selection to an instance resets it, and
        # does not leave allow_None set on the instance parameters.
        instance = S(multi=['b'], single=2)
        instance.param.from_dict({'multi': None, 'single': None})
        assert instance.multi is None and instance.single is None
        assert instance.param['multi'].allow_None is None
        assert instance.param['single'].allow_None is None

        props = S.param.schema(mode='dict')
        assert {'type': 'null'} in props['multi']['anyOf']
        assert {'type': 'null'} in props['single']['anyOf']

    def test_yaml_native_dates_accepted(self):
        class D(param.Parameterized):
            d = param.CalendarDate(default=dt.date(2025, 1, 1))
            ts = param.Date(default=dt.datetime(2025, 1, 1, 0, 0))
            dr = param.CalendarDateRange(default=(dt.date(2025, 1, 1), dt.date(2025, 1, 2)))

        # YAML loaders may produce datetime.date/datetime directly
        inst = D.param.from_dict({
            'd': dt.date(2026, 3, 4),
            'ts': dt.datetime(2026, 3, 4, 12, 0),
            'dr': [dt.date(2026, 3, 1), dt.date(2026, 3, 10)],
        })
        assert inst.d == dt.date(2026, 3, 4)
        assert inst.ts == dt.datetime(2026, 3, 4, 12, 0)
        assert inst.dr == (dt.date(2026, 3, 1), dt.date(2026, 3, 10))

        # CalendarDate rejects datetime strings and datetime objects
        with pytest.raises(param.ValidationError):
            D.param.from_dict({'d': '2026-03-04T12:00:00'})
        with pytest.raises(param.ValidationError):
            D.param.from_dict({'d': dt.datetime(2026, 3, 4, 12, 0)})

    @needs_numpy
    def test_numpy_date_and_scalar_serialization(self):
        class NP(param.Parameterized):
            ts = param.Date(default=np.datetime64('2025-05-01T12:30:00'))
            n = param.Number(default=np.float64(3.5))
            i = param.Integer(default=np.int64(7))

        d = NP().param.to_dict()
        assert type(d['ts']) is str
        assert type(d['n']) is float
        assert type(d['i']) is int
        restored = NP.param.from_dict(d)
        assert restored.ts == dt.datetime(2025, 5, 1, 12, 30, 0)
        assert restored.n == 3.5
        assert restored.i == 7

    @needs_pandas
    def test_pandas_timestamp_serialization(self):
        class PD(param.Parameterized):
            ts = param.Date(default=pd.Timestamp('2025-05-01T12:30:00'))

        d = PD().param.to_dict()
        assert type(d['ts']) is str
        assert PD.param.from_dict(d).ts == dt.datetime(2025, 5, 1, 12, 30, 0)

    def test_model_required_fields(self):
        with pytest.raises(param.ValidationError) as exc_info:
            StrictModel.param.from_dict({'port': 9000})
        assert exc_info.value.errors[0]['path'] == 'host'
        assert exc_info.value.errors[0]['code'] == 'missing_field'

        m = StrictModel.param.from_dict({'host': 'example.com', 'api_key': 'secret'})
        assert m.host == 'example.com'
        assert m.port == 8080
        assert m.api_key == 'secret'
        d = m.param.to_dict(exclude_defaults=True)
        assert d == {'host': 'example.com', 'api_key': REDACTED}


# ---------------------------------------------------------------------------
# 3. Closed registry & nested polymorphism
# ---------------------------------------------------------------------------


class TestRegistryPolymorphism:
    def test_polymorphic_nested_round_trip(self):
        registry = {'range': RangeFilter, 'values': ValuesFilter}
        cfg = ChartConfig(
            title='Revenue',
            primary_filter=RangeFilter(field='price', low=10.0, high=50.0),
            filters=[
                RangeFilter(field='age', low=18, high=65),
                ValuesFilter(field='region', values=['EU', 'US']),
            ],
        )

        d = cfg.param.to_dict(exclude_defaults=True, registry=registry)
        assert d == {
            'title': 'Revenue',
            'primary_filter': {'type': 'range', 'field': 'price', 'low': 10.0, 'high': 50.0},
            'filters': [
                {'type': 'range', 'field': 'age', 'low': 18, 'high': 65},
                {'type': 'values', 'field': 'region', 'values': ['EU', 'US']},
            ],
        }

        restored = ChartConfig.param.from_dict(d, registry=registry)
        assert restored.title == 'Revenue'
        assert isinstance(restored.primary_filter, RangeFilter)
        assert restored.primary_filter.field == 'price'
        assert restored.primary_filter.low == 10.0
        assert restored.primary_filter.high == 50.0
        assert len(restored.filters) == 2
        assert isinstance(restored.filters[0], RangeFilter)
        assert isinstance(restored.filters[1], ValuesFilter)
        assert restored.filters[1].values == ['EU', 'US']

    def test_top_level_polymorphic_dispatch(self):
        registry = {'range': RangeFilter, 'values': ValuesFilter}
        obj = BaseFilter.param.from_dict(
            {'type': 'values', 'field': 'city', 'values': ['NYC', 'BER']},
            registry=registry,
        )
        assert isinstance(obj, ValuesFilter)
        assert obj.field == 'city'
        assert obj.values == ['NYC', 'BER']

    def test_single_registered_class_allows_omitting_type_key(self):
        registry = {'child': SingleChild}
        p = SingleParent.param.from_dict({'child': {'x': 5}}, registry=registry)
        assert isinstance(p.child, SingleChild)
        assert p.child.x == 5

        # to_dict emits the type_key tag
        d = p.param.to_dict(exclude_defaults=True, registry=registry)
        assert d == {'child': {'type': 'child', 'x': 5}}
        assert SingleParent.param.from_dict(d, registry=registry).child.x == 5

    def test_custom_type_key(self):
        registry = {'range': RangeFilter, 'values': ValuesFilter}
        cfg = ChartConfig(primary_filter=RangeFilter(field='x', low=1, high=2))
        d = cfg.param.to_dict(exclude_defaults=True, registry=registry, type_key='kind')
        assert d['primary_filter']['kind'] == 'range'
        restored = ChartConfig.param.from_dict(d, registry=registry, type_key='kind')
        assert isinstance(restored.primary_filter, RangeFilter)
        assert restored.primary_filter.high == 2

    def test_registry_refusals_and_errors(self):
        registry = {'range': RangeFilter, 'values': ValuesFilter, 'other': SingleChild}

        # Missing registry entirely -> refused
        with pytest.raises(UnsafeserializableException):
            ChartConfig().param.to_dict()
        with pytest.raises(UnsafeserializableException):
            ChartConfig.param.from_dict({'title': 'x'})
        with pytest.raises(UnsafeserializableException):
            ChartConfig.param.schema(mode='dict', properties_only=False)

        # Unregistered subclass instance in to_dict -> refused
        bad_cfg = ChartConfig(primary_filter=UnregisteredFilter(field='x'))
        with pytest.raises(UnsafeserializableException):
            bad_cfg.param.to_dict(registry=registry)

        # Invalid registry entries -> refused
        with pytest.raises(UnsafeserializableException):
            ChartConfig.param.from_dict({}, registry={'bad': CustomObject})  # type: ignore[dict-item]

        # Unknown type tag, wrong subclass tag, missing discriminator -> aggregated ValidationError
        with pytest.raises(param.ValidationError) as exc_info:
            ChartConfig.param.from_dict(
                {
                    'primary_filter': {'type': 'evil'},
                    'filters': [
                        {'type': 'other', 'x': 1},
                        {'field': 'missing_type'},
                        {'type': 'range', 'low': 'not-a-num'},
                    ],
                },
                registry=registry,
            )
        by_path = {e['path']: e['code'] for e in exc_info.value.errors}
        assert by_path['primary_filter.type'] == 'unknown_registry_type'
        assert by_path['filters[0].type'] == 'type_error'
        assert by_path['filters[1].type'] == 'missing_type'
        assert by_path['filters[2].low'] == 'type_error'

    def test_recursive_tree_round_trip(self):
        reg = {'node': TreeNode}
        tree = TreeNode(
            label='root',
            children=[
                TreeNode(label='a', children=[TreeNode(label='a1')]),
                TreeNode(label='b'),
            ],
        )
        d = tree.param.to_dict(exclude_defaults=True, registry=reg)
        restored = TreeNode.param.from_dict(d, registry=reg)
        assert restored.label == 'root'
        assert [c.label for c in restored.children] == ['a', 'b']
        assert restored.children[0].children[0].label == 'a1'


# ---------------------------------------------------------------------------
# 4. Security & Refusal cases under safe=True
# ---------------------------------------------------------------------------


class TestSafetyRefusals:
    @needs_pandas
    def test_refuses_dataframe_and_file_paths(self):
        class WithDF(param.Parameterized):
            df = param.DataFrame(default=None, allow_None=True)

        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / 'secret.csv'
            csv_path.write_text('a,b\n1,2\n')
            pkl_path = Path(tmpdir) / 'secret.pkl'
            pd.DataFrame({'a': [1]}).to_pickle(pkl_path)

            for payload in (str(csv_path), str(pkl_path), 'https://example.com/data.csv', [{'a': 1}]):
                with pytest.raises(UnsafeserializableException):
                    WithDF.param.from_dict({'df': payload})

            with pytest.raises(UnsafeserializableException):
                WithDF().param.to_dict()
            with pytest.raises(UnsafeserializableException):
                WithDF.param.schema(mode='dict', properties_only=False)

        # Unsafe mode (safe=False) allows in-memory dict records
        inst = WithDF.param.from_dict({'df': [{'a': 1, 'b': 2}]}, safe=False)
        assert list(inst.df.columns) == ['a', 'b']
        assert inst.param.to_dict(safe=False)['df'] == [{'a': 1, 'b': 2}]

    @needs_pandas
    def test_refuses_dataframe_like(self):
        class WithDFL(param.Parameterized):
            df = param.DataFrameLike(default=None, allow_None=True)

        with pytest.raises(UnsafeserializableException):
            WithDFL.param.from_dict({'df': '/etc/passwd.csv'})
        with pytest.raises(UnsafeserializableException):
            WithDFL.param.schema(mode='dict', properties_only=False)

    @needs_numpy
    def test_refuses_array_and_npy_paths(self):
        class WithArr(param.Parameterized):
            arr = param.Array(default=None, allow_None=True)

        with tempfile.TemporaryDirectory() as tmpdir:
            npy_path = Path(tmpdir) / 'arr.npy'
            np.save(npy_path, np.array([1, 2, 3]))

            with pytest.raises(UnsafeserializableException):
                WithArr.param.from_dict({'arr': str(npy_path)})
            with pytest.raises(UnsafeserializableException):
                WithArr.param.from_dict({'arr': [1, 2, 3]})
            with pytest.raises(UnsafeserializableException):
                WithArr().param.to_dict()

        # Unsafe mode works for array lists
        inst = WithArr.param.from_dict({'arr': [1, 2, 3]}, safe=False)
        assert np.array_equal(inst.arr, np.array([1, 2, 3]))

    @pytest.mark.parametrize(
        'param_factory',
        [
            lambda: param.Callable(default=None, allow_None=True),
            lambda: param.Action(default=None, allow_None=True),
            lambda: param.Event(),
            lambda: param.HookList(default=[]),
            lambda: param.Path(default=None, allow_None=True, check_exists=False),
            lambda: param.Filename(default=None, allow_None=True, check_exists=False),
            lambda: param.Foldername(default=None, allow_None=True, check_exists=False),
            lambda: param.FileSelector(default=None, allow_None=True),
            lambda: param.MultiFileSelector(default=[]),
            lambda: param.Bytes(default=b''),
            lambda: param.Parameter(default=None),
            lambda: param.Dynamic(default=1),
            lambda: param.ClassSelector(class_=CustomObject, default=None, allow_None=True),
            lambda: param.ClassSelector(class_=SingleChild, is_instance=False, default=SingleChild),
            lambda: param.List(default=[], item_type=CustomObject),
            lambda: param.List(default=[], item_type=int, is_instance=False),
            lambda: param.Selector(default=None, objects=[CustomObject()], allow_None=True),
            lambda: param.ListSelector(default=[], objects=[CustomObject()]),
        ],
    )
    def test_refuses_unsafe_parameter_types(self, param_factory):
        cls = type('UnsafeCls', (param.Parameterized,), {'bad': param_factory()})

        with pytest.raises(UnsafeserializableException):
            cls().param.to_dict()
        with pytest.raises(UnsafeserializableException):
            cls.param.from_dict({})
        with pytest.raises(UnsafeserializableException):
            cls.param.schema(mode='dict', properties_only=False)

    def test_refuses_rx_and_arbitrary_objects_in_containers(self):
        class Container(param.Parameterized):
            items = param.List(default=[])
            cfg = param.Dict(default={})
            txt = param.String(default='ok', allow_refs=True)

        # rx in from_dict
        with pytest.raises(param.ValidationError) as exc_info:
            Container.param.from_dict({
                'items': [param.rx(1), CustomObject(), lambda: 1],
                'cfg': {'a': param.rx('x'), 123: 'non-str-key'},
                'txt': param.rx('hello'),
            })
        paths = {e['path'] for e in exc_info.value.errors}
        assert 'items[0]' in paths
        assert 'items[1]' in paths
        assert 'items[2]' in paths
        assert 'cfg.a' in paths
        assert 'cfg.123' in paths
        assert 'txt' in paths

        # Unsafe object already on instance refused by to_dict
        c = Container(items=[CustomObject()])
        with pytest.raises(UnsafeserializableException):
            c.param.to_dict()

        c2 = Container(cfg={'fn': lambda: 1})
        with pytest.raises(UnsafeserializableException):
            c2.param.to_dict()

        c3 = Container(items=[param.rx(1)])
        with pytest.raises(UnsafeserializableException):
            c3.param.to_dict()


# ---------------------------------------------------------------------------
# 5. exclude_defaults & unknown policies
# ---------------------------------------------------------------------------


class TestExcludeDefaultsAndUnknown:
    def test_exclude_defaults(self):
        default_obj = FullPrimitives()
        assert default_obj.param.to_dict(exclude_defaults=True) == {}

        changed = FullPrimitives(count=42, flag=False)
        d = changed.param.to_dict(exclude_defaults=True)
        assert d == {'count': 42, 'flag': False}

        # Explicit name is preserved when not auto-generated
        named = FullPrimitives(name='my_cfg', count=7)
        assert named.param.to_dict(exclude_defaults=True) == {'name': 'my_cfg', 'count': 7}

        # Round-trip from exclude_defaults dict
        restored = FullPrimitives.param.from_dict(d)
        assert restored.count == 42
        assert restored.flag is False
        assert restored.text == 'hello'

    def test_unknown_policies(self):
        class Cfg(param.Parameterized):
            x = param.Integer(default=1)

        # unknown="error" (default)
        with pytest.raises(param.ValidationError) as exc_info:
            Cfg.param.from_dict({'x': 2, 'extra1': 'a', 'extra2': 3})
        by_path = {e['path']: e['code'] for e in exc_info.value.errors}
        assert by_path == {'extra1': 'unknown_field', 'extra2': 'unknown_field'}

        # unknown="ignore"
        c_ign = Cfg.param.from_dict({'x': 2, 'extra1': 'a'}, unknown='ignore')
        assert c_ign.x == 2
        assert c_ign.param.to_dict(exclude_defaults=True) == {'x': 2}

        # unknown="preserve" round-trips through to_dict (including exclude_defaults=True)
        c_pres = Cfg.param.from_dict(
            {'x': 2, 'future_opt': {'nested': [1, 2]}},
            unknown='preserve',
        )
        assert c_pres.x == 2
        assert c_pres.param.to_dict(exclude_defaults=True) == {
            'x': 2,
            'future_opt': {'nested': [1, 2]},
        }
        assert c_pres.param.to_dict(exclude_defaults=True, include_preserved=False) == {'x': 2}

        # Instance-level update with unknown="preserve" merges preserved keys
        c_pres.param.from_dict({'x': 5, 'another': True}, unknown='preserve')
        assert c_pres.param.to_dict(exclude_defaults=True) == {
            'x': 5,
            'future_opt': {'nested': [1, 2]},
            'another': True,
        }

        # Unsafe object inside preserved unknown value is still rejected under safe=True
        with pytest.raises(param.ValidationError):
            Cfg.param.from_dict({'x': 1, 'bad_extra': CustomObject()}, unknown='preserve')

        # Invalid unknown policy value raises ValueError
        with pytest.raises(ValueError, match='unknown'):
            Cfg.param.from_dict({'x': 1}, unknown='invalid')  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 6. Aggregated ValidationError & atomicity
# ---------------------------------------------------------------------------


class TestAggregatedValidationError:
    def test_collects_all_errors_across_fields_and_nested_objects(self):
        registry = {'range': RangeFilter, 'values': ValuesFilter}

        class Report(param.Parameterized):
            name_slug = param.String(default='ok', regex=r'^[a-z]+$')
            count = param.Integer(default=5, bounds=(1, 10))
            color = param.Color(default='#ffffff', allow_named=False)
            flt = param.ClassSelector(class_=BaseFilter, default=None, allow_None=True)

        with pytest.raises(param.ValidationError) as exc_info:
            Report.param.from_dict(
                {
                    'name_slug': 'BAD 123',
                    'count': 999,
                    'color': 'red',
                    'flt': {'type': 'range', 'low': 'oops', 'high': True, 'bogus': 1},
                    'unknown_top': 42,
                },
                registry=registry,
            )

        err = exc_info.value
        assert isinstance(err, ValueError)
        assert err.cls_name == 'Report'
        paths = {e['path'] for e in err.errors}
        assert paths == {
            'name_slug',
            'count',
            'color',
            'flt.low',
            'flt.high',
            'flt.bogus',
            'unknown_top',
        }
        msg = str(err)
        assert 'Report' in msg
        assert 'flt.low' in msg
        assert 'unknown_top' in msg

    def test_instance_update_is_atomic_on_error(self):
        obj = FullPrimitives(text='before', count=5, flag=True)
        with pytest.raises(param.ValidationError):
            obj.param.from_dict({'text': 'after', 'count': 9999, 'flag': False})
        assert obj.text == 'before'
        assert obj.count == 5
        assert obj.flag is True

    def test_non_mapping_input_raises_validation_error(self):
        with pytest.raises(param.ValidationError) as exc_info:
            FullPrimitives.param.from_dict(['not', 'a', 'dict'])  # type: ignore[arg-type]
        assert exc_info.value.errors[0]['path'] == ''
        assert exc_info.value.errors[0]['code'] == 'type_error'


# ---------------------------------------------------------------------------
# 7. Draft 2020-12 JSON Schema & backwards compatibility
# ---------------------------------------------------------------------------


class TestDraft202012Schema:
    def test_schema_structure_and_keywords(self):
        schema = FullPrimitives.param.schema(mode='dict', properties_only=False)
        assert schema['$schema'] == DRAFT_2020_12_SCHEMA
        assert schema['type'] == 'object'
        assert schema['title'] == 'FullPrimitives'
        assert 'safe primitive parameter types' in schema['description']
        assert schema['additionalProperties'] is False

        props = schema['properties']
        # String with regex, doc, default
        assert props['text']['type'] == 'string'
        assert props['text']['pattern'] == r'^[a-zA-Z0-9_-]+$'
        assert props['text']['description'] == 'Identifier text'
        assert props['text']['default'] == 'hello'

        # allow_None -> anyOf + title
        assert props['opt_text']['anyOf'] == [{'type': 'string'}, {'type': 'null'}]
        assert props['opt_text']['title'] == 'Optional Text'
        assert props['opt_text']['default'] is None

        # Bounds + inclusive_bounds
        assert props['num']['type'] == 'number'
        assert props['num']['minimum'] == 0.0
        assert props['num']['exclusiveMaximum'] == 10.0

        assert props['count']['type'] == 'integer'
        assert props['count']['exclusiveMinimum'] == 0
        assert props['count']['maximum'] == 100

        # Selector enum
        assert props['choice']['enum'] == ['fast', 'accurate', 'balanced']
        assert props['choice']['type'] == 'string'
        assert props['labeled_choice']['enum'] == [1, 2]
        assert props['labeled_choice']['type'] == 'integer'

        # ListSelector
        assert props['multi']['type'] == 'array'
        assert props['multi']['items']['enum'] == ['a', 'b', 'c']

        # List with item_type & bounds
        assert props['typed_list']['type'] == 'array'
        assert props['typed_list']['items'] == {'type': 'integer'}
        assert props['typed_list']['minItems'] == 1
        assert props['typed_list']['maxItems'] == 5

        # Range uses Draft 2020-12 `items`, NOT deprecated `additionalItems`
        assert props['span']['type'] == 'array'
        assert props['span']['items'] == {'type': 'number', 'minimum': 0.0, 'maximum': 10.0}
        assert 'additionalItems' not in props['span']
        assert props['span']['minItems'] == 2
        assert props['span']['maxItems'] == 2

        # Date accepts aware RFC 3339 date-time, naive ISO datetime, and date-only strings
        assert len(props['created']['anyOf']) == 3
        assert props['created']['anyOf'][0] == {'type': 'string', 'format': 'date-time'}
        assert props['created']['anyOf'][1]['type'] == 'string'
        assert 'pattern' in props['created']['anyOf'][1]
        assert props['created']['anyOf'][2] == {'type': 'string', 'format': 'date'}
        assert props['day']['format'] == 'date'

    def test_model_required_and_secret_in_schema(self):
        schema = StrictModel.param.schema(mode='dict', properties_only=False)
        assert schema['required'] == ['host']
        assert 'runtime_cache' not in schema['properties']
        assert schema['properties']['api_key']['writeOnly'] is True
        assert 'default' not in schema['properties']['api_key']
        assert 'default' not in schema['properties']['host']
        assert schema['properties']['port']['default'] == 8080

    @needs_jsonschema
    def test_validates_against_draft_2020_12_metaschema_and_instances(self):
        schema = FullPrimitives.param.schema(mode='dict', properties_only=False)
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)

        obj = FullPrimitives(count=10, opt_text='abc')
        validator.validate(obj.param.to_dict())
        validator.validate(obj.param.to_dict(exclude_defaults=True))

        # Invalid instance fails validation
        bad = obj.param.to_dict()
        bad['count'] = 0  # exclusiveMinimum=0
        with pytest.raises(jsonschema.ValidationError):
            validator.validate(bad)

        bad_extra = obj.param.to_dict()
        bad_extra['unexpected'] = 1
        with pytest.raises(jsonschema.ValidationError):
            validator.validate(bad_extra)

    @needs_jsonschema
    def test_polymorphic_and_recursive_schemas_validate_draft_2020_12(self):
        registry = {'range': RangeFilter, 'values': ValuesFilter}
        schema = ChartConfig.param.schema(mode='dict', registry=registry, properties_only=False)
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)

        cfg = ChartConfig(
            title='Sales',
            primary_filter=RangeFilter(field='x', low=0.0, high=5.0),
            filters=[ValuesFilter(field='y', values=['a', 'b'])],
        )
        validator.validate(cfg.param.to_dict(registry=registry))
        validator.validate(cfg.param.to_dict(exclude_defaults=True, registry=registry))

        # Recursive TreeNode schema uses $defs and validates against Draft 2020-12
        tree_reg = {'node': TreeNode}
        tree_schema = TreeNode.param.schema(mode='dict', registry=tree_reg, properties_only=False)
        Draft202012Validator.check_schema(tree_schema)
        assert '$defs' in tree_schema
        tree_validator = Draft202012Validator(tree_schema)
        tree = TreeNode(label='root', children=[TreeNode(label='leaf')])
        tree_validator.validate(tree.param.to_dict(registry=tree_reg))

    def test_default_schema_is_the_draft_2020_12_schema(self):
        schema = FullPrimitives.param.schema(subset=['count'], properties_only=False)
        assert schema['$schema'] == DRAFT_2020_12_SCHEMA
        assert list(schema['properties']) == ['count']
        assert schema['properties']['count']['type'] == 'integer'
        assert schema == FullPrimitives.param.schema(safe=True, subset=['count'], properties_only=False)

        # mode='dict' defaults to safe=True
        dict_schema = FullPrimitives.param.schema(mode='dict', subset=['count'], properties_only=False)
        assert dict_schema['$schema'] == DRAFT_2020_12_SCHEMA
        assert dict_schema['properties']['count']['default'] == 3


# ---------------------------------------------------------------------------
# Secrets, names, legacy entry points and discriminator clashes
# ---------------------------------------------------------------------------


class SecretConfig(param.Parameterized):
    host = param.String(default='localhost')
    api_key = param.String(default='sk-default', secret=True, regex=r'^sk-[a-z]+$')
    mode = param.Selector(default='a', objects=['a', 'b'], secret=True)


class TestSecretRoundTrip:
    def test_redacted_secret_keeps_instance_value(self):
        cfg = SecretConfig(api_key='sk-real')
        data = cfg.param.to_dict()
        assert data['api_key'] == REDACTED
        cfg.param.from_dict(data)
        assert cfg.api_key == 'sk-real'

    def test_redacted_secret_uses_default_on_construction(self):
        data = SecretConfig(api_key='sk-real', host='h').param.to_dict()
        restored = SecretConfig.param.from_dict(data)
        assert restored.host == 'h'
        assert restored.api_key == 'sk-default'

    def test_resolver_can_replace_redaction_marker(self):
        restored = SecretConfig.param.from_dict(
            {'api_key': REDACTED}, secret_resolver=lambda name, value, p: 'sk-resolved'
        )
        assert restored.api_key == 'sk-resolved'

    def test_validation_errors_do_not_echo_secret_values(self):
        with pytest.raises(param.ValidationError) as excinfo:
            SecretConfig.param.from_dict({'api_key': 'SUPERSECRET123', 'mode': 'hunter2'})
        message = str(excinfo.value)
        assert 'SUPERSECRET123' not in message
        assert 'hunter2' not in message
        assert {e['code'] for e in excinfo.value.errors} == {'value_error'}
        assert {e['path'] for e in excinfo.value.errors} == {'api_key', 'mode'}

    def test_resolver_exception_does_not_echo_value(self):
        def resolver(name, value, p):
            raise KeyError(f'no secret for {value}')

        with pytest.raises(param.ValidationError) as excinfo:
            SecretConfig.param.from_dict({'api_key': '${SUPERSECRET}'}, secret_resolver=resolver)
        assert 'SUPERSECRET' not in str(excinfo.value)
        assert excinfo.value.errors[0]['code'] == 'secret_error'

    def test_deserialize_value_does_not_echo_secret(self):
        with pytest.raises(param.ValidationError) as excinfo:
            SecretConfig.param.deserialize_value('api_key', 'SUPERSECRET123', mode='dict')
        assert 'SUPERSECRET123' not in str(excinfo.value)

    def test_legacy_json_serializer_redacts_secrets(self):
        cfg = SecretConfig(api_key='sk-abc')
        assert 'sk-abc' not in cfg.param.serialize_parameters()
        assert 'sk-abc' not in cfg.param.serialize_parameters(subset=['api_key'])
        assert cfg.param.serialize_value('api_key') == f'"{REDACTED}"'

    def test_legacy_json_serializer_skips_non_serializable(self):
        class C(param.Parameterized):
            a = param.Integer(default=1)
            cache = param.Integer(default=2, serializable=False)

        assert 'cache' not in C().param.serialize_parameters()
        assert C().param.serialize_parameters(subset=['cache']) == '{}'


class TestAutoNames:
    def test_to_dict_omits_auto_generated_name(self):
        assert 'name' not in SecretConfig().param.to_dict()
        assert SecretConfig(name='mine').param.to_dict()['name'] == 'mine'

    def test_from_dict_across_instances(self):
        source = SecretConfig(host='other')
        target = SecretConfig()
        target.param.from_dict(source.param.to_dict())
        assert target.host == 'other'

    def test_from_dict_ignores_auto_name_from_another_instance(self):
        source, target = SecretConfig(), SecretConfig()
        target_name = target.name
        target.param.from_dict({'name': source.name, 'host': 'x'})
        assert target.name == target_name
        assert target.host == 'x'


class TestLegacyEntryPointsDictMode:
    def test_deserialize_parameters_has_no_side_effects(self):
        cfg = FullPrimitives()
        values = cfg.param.deserialize_parameters({'count': 5, 'day': '2021-02-03'}, mode='dict')
        assert values == {'count': 5, 'day': dt.date(2021, 2, 3)}
        assert cfg.count == 3
        assert FullPrimitives(**values).day == dt.date(2021, 2, 3)

    def test_deserialize_parameters_raises_validation_error(self):
        with pytest.raises(param.ValidationError):
            FullPrimitives.param.deserialize_parameters({'count': 'x'}, mode='dict')

    def test_serialize_parameters_dict_mode(self):
        cfg = FullPrimitives(count=7)
        data = cfg.param.serialize_parameters(subset=['count', 'day'], mode='dict')
        assert data == {'count': 7, 'day': '2025-01-15'}


class TestTypeKeyClash:
    def test_registered_class_with_type_key_parameter_is_refused(self):
        class N(param.Parameterized):
            type = param.String(default='a')

        class H(param.Parameterized):
            child = param.ClassSelector(class_=N, default=None, allow_None=True)

        h = H(child=N(type='zzz'))
        with pytest.raises(UnsafeserializableException, match="type_key"):
            h.param.to_dict(registry={'n': N})
        with pytest.raises(UnsafeserializableException, match="type_key"):
            H.param.from_dict({'child': {'type': 'n'}}, registry={'n': N})
        with pytest.raises(UnsafeserializableException, match="type_key"):
            H.param.schema(mode='dict', registry={'n': N}, properties_only=False)

        data = h.param.to_dict(registry={'n': N}, type_key='kind')
        assert data['child'] == {'kind': 'n', 'type': 'zzz'}
        restored = H.param.from_dict(data, registry={'n': N}, type_key='kind')
        assert restored.child.type == 'zzz'

    def test_top_level_type_parameter_is_not_a_discriminator(self):
        class WithType(param.Parameterized):
            type = param.String(default='a')

        restored = WithType.param.from_dict({'type': 'b'}, registry={'s': SingleChild})
        assert restored.type == 'b'


class TestIsoFormats:
    @pytest.mark.parametrize('value', ['20200101', '2020-W01-1', '2020-001'])
    def test_calendar_date_rejects_non_extended_forms(self, value):
        with pytest.raises(param.ValidationError):
            FullPrimitives.param.from_dict({'day': value})

    @pytest.mark.parametrize('value', ['20200101T101010', '2020-W01-1', '2020-01-01t10:00'])
    def test_date_rejects_non_extended_forms(self, value):
        with pytest.raises(param.ValidationError):
            FullPrimitives.param.from_dict({'created': value})

    def test_date_accepts_date_and_datetime(self):
        assert FullPrimitives.param.from_dict({'created': '2020-01-02'}).created == dt.date(2020, 1, 2)
        assert FullPrimitives.param.from_dict(
            {'created': '2020-01-02T03:04:05'}
        ).created == dt.datetime(2020, 1, 2, 3, 4, 5)

    @needs_jsonschema
    def test_date_default_validates_against_schema(self):
        class D(param.Parameterized):
            when = param.Date(default=dt.date(2020, 1, 1))

        schema = D.param.schema(mode='dict', properties_only=False)
        validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
        validator.validate(D().param.to_dict())


class TestUnsafeMode:
    def test_unsafe_round_trip_of_unregistered_nested_and_raw_parameter(self):
        class Child(param.Parameterized):
            x = param.Integer(default=1)

        class Holder(param.Parameterized):
            raw = param.Parameter(default=None)
            child = param.ClassSelector(class_=Child, default=None, allow_None=True)
            items = param.List(default=[], item_type=Child)

        h = Holder(raw=(1, 2), child=Child(x=3), items=[Child(x=4)])
        with pytest.raises(UnsafeserializableException):
            h.param.to_dict()
        data = h.param.to_dict(safe=False)
        assert data['child'] == {'x': 3}
        assert data['items'] == [{'x': 4}]
        restored = Holder.param.from_dict(data, safe=False)
        assert restored.child.x == 3
        assert restored.items[0].x == 4
        document = Holder.param.schema(safe=False, mode='dict', properties_only=False)
        child, null = document['properties']['child']['anyOf']
        assert null == {'type': 'null'}
        # Child is used by both `child` and `items`, so it is defined in $defs.
        assert child == {'$ref': '#/$defs/Child'}
        child = document['$defs']['Child']
        assert child['properties']['x'] == {'type': 'integer', 'title': 'X', 'default': 1}
        assert 'type' not in child['properties']

    @needs_pandas
    def test_unsafe_dataframe_uses_legacy_deserialize(self):
        class Frame(param.Parameterized):
            df = param.DataFrame(default=None, allow_None=True)

        f = Frame(df=pd.DataFrame({'a': [1, 2]}))
        data = f.param.to_dict(safe=False)
        restored = Frame.param.from_dict(data, safe=False)
        assert list(restored.df['a']) == [1, 2]


# ---------------------------------------------------------------------------
# Hardening regression tests (preservation, selectors, secrets, schema, JSON)
# ---------------------------------------------------------------------------


def _make_active_rfc3339_checker():
    """Return a FormatChecker that actively enforces RFC 3339 date-time and date."""
    checker = FormatChecker()

    @checker.checks('date-time', ValueError)
    def _check_rfc3339_datetime(value):
        if not isinstance(value, str):
            return True
        # RFC 3339 requires a timezone designator (Z or +/-HH:MM).
        if not re.fullmatch(
            r'\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})',
            value,
        ):
            raise ValueError(f'Not an RFC 3339 date-time: {value!r}')
        dt.datetime.fromisoformat(value.replace('Z', '+00:00').replace('z', '+00:00'))
        return True

    @checker.checks('date', ValueError)
    def _check_rfc3339_date(value):
        if not isinstance(value, str):
            return True
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            raise ValueError(f'Not an RFC 3339 date: {value!r}')
        dt.date.fromisoformat(value)
        return True

    return checker


class _PickleLegacyTarget(param.Parameterized):
    a = param.Integer(default=1)
    s = param.String(default='ok')


class TestPreservationSecurity:
    def test_unknown_preserve_does_not_store_non_serializable_or_subset_excluded_secrets(self):
        class C(param.Parameterized):
            public = param.String(default='ok')
            hidden_secret = param.String(default='', secret=True, serializable=False)
            normal_secret = param.String(default='default-val', secret=True)

        # serializable=False + secret=True must never be preserved or echoed back
        inst = C.param.from_dict(
            {'public': 'x', 'hidden_secret': 'SUPER-SECRET-1', 'future': 1},
            unknown='preserve',
        )
        exported = inst.param.to_dict()
        assert 'hidden_secret' not in exported
        assert 'SUPER-SECRET-1' not in str(exported)
        assert exported['future'] == 1

        # Secret excluded by subset must not be preserved even when its actual value equals default
        inst2 = C.param.from_dict(
            {'public': 'y', 'normal_secret': 'SUPER-SECRET-2', 'future': 2},
            subset=['public'],
            unknown='preserve',
        )
        exported_min = inst2.param.to_dict(exclude_defaults=True)
        assert 'normal_secret' not in exported_min
        assert 'SUPER-SECRET-2' not in str(exported_min)
        assert exported_min == {'public': 'y', 'future': 2}

    def test_preserved_type_cannot_override_registry_discriminator_when_nested(self):
        class Base(param.Parameterized):
            x = param.Integer(default=1)

        class A(Base):
            pass

        class B(Base):
            pass

        class Holder(param.Parameterized):
            item = param.ClassSelector(class_=Base, default=None, allow_None=True)

        # Loaded without registry, so 'type' is preserved as an unknown key
        a = A.param.from_dict({'x': 2, 'type': 'b'}, unknown='preserve')
        assert a.param.to_dict(exclude_defaults=True) == {'x': 2, 'type': 'b'}

        # Exporting with an active registry where 'type' is the discriminator must fail
        reg = {'a': A, 'b': B}
        with pytest.raises(UnsafeserializableException, match='discriminator'):
            a.param.to_dict(registry=reg)

        h = Holder(item=a)
        with pytest.raises(UnsafeserializableException, match='discriminator'):
            h.param.to_dict(registry=reg)

        # Using a non-colliding type_key succeeds and reloads the right class
        d = h.param.to_dict(registry=reg, type_key='kind')
        assert d['item']['kind'] == 'a'
        reloaded = Holder.param.from_dict(d, registry=reg, type_key='kind', unknown='preserve')
        assert type(reloaded.item) is A

        # Changing registry and type_key between load and save must also catch discriminator collisions
        with pytest.raises(UnsafeserializableException, match='discriminator'):
            reloaded.param.to_dict(registry=reg, type_key='type')

    def test_export_rejects_preserved_collision_with_declared_field_and_revalidates_safe(self):
        class C(param.Parameterized):
            secret_tok = param.String(default='d', secret=True)
            x = param.Integer(default=1)

        c = C()
        c._param__private.unknown_values = {'secret_tok': 'leaked'}
        with pytest.raises(UnsafeserializableException, match='collides with declared'):
            c.param.to_dict(exclude_defaults=True)

        # Unsafe object preserved under safe=False must be rejected by to_dict(safe=True)
        c2 = C.param.from_dict({'extra': CustomObject()}, safe=False, unknown='preserve')
        with pytest.raises(UnsafeserializableException):
            c2.param.to_dict(safe=True)

        # Non-finite float preserved under safe=False must be rejected by to_dict(safe=True)
        c3 = C.param.from_dict({'extra': float('nan')}, safe=False, unknown='preserve')
        with pytest.raises(UnsafeserializableException):
            c3.param.to_dict(safe=True)


class TestSelectorMetadataAndSchema:
    def test_failed_and_validate_only_calls_do_not_mutate_open_selectors(self):
        class OpenSel(param.Parameterized):
            tok = param.Selector(default='init', objects=['init'], check_on_set=False, secret=True)
            tags = param.ListSelector(default=['a'], objects=['a'], check_on_set=False, secret=True)
            num = param.Integer(default=1, bounds=(0, 10))

        # Rejected class load must not append submitted secret to class objects
        with pytest.raises(param.ValidationError):
            OpenSel.param.from_dict({'tok': 'SECRET-OPT', 'tags': ['SECRET-TAG'], 'num': 999})
        assert list(OpenSel.param.tok.objects) == ['init']
        assert list(OpenSel.param.tags.objects) == ['a']

        # Rejected instance load must not mutate class or instance objects
        inst = OpenSel()
        with pytest.raises(param.ValidationError):
            inst.param.from_dict({'tok': 'SECRET-OPT-2', 'tags': ['SECRET-TAG-2'], 'num': 999})
        assert list(OpenSel.param.tok.objects) == ['init']
        assert list(inst.param.tok.objects) == ['init']
        assert list(OpenSel.param.tags.objects) == ['a']
        assert list(inst.param.tags.objects) == ['a']

        # Validate-only deserialize_parameters and deserialize_value must not mutate objects
        res = inst.param.deserialize_parameters({'tok': 'SECRET-OPT-3', 'tags': ['SECRET-TAG-3']}, mode='dict')
        assert res == {'tok': 'SECRET-OPT-3', 'tags': ['SECRET-TAG-3']}
        assert list(OpenSel.param.tok.objects) == ['init']
        assert list(inst.param.tok.objects) == ['init']
        assert list(OpenSel.param.tags.objects) == ['a']
        assert list(inst.param.tags.objects) == ['a']

        val = inst.param.deserialize_value('tok', 'SECRET-OPT-4', mode='dict')
        assert val == 'SECRET-OPT-4'
        assert list(OpenSel.param.tok.objects) == ['init']
        assert list(inst.param.tok.objects) == ['init']

    def test_secret_and_open_selector_schemas_never_leak_options_or_constrain_open(self):
        class SelSchema(param.Parameterized):
            closed_pub = param.Selector(default='a', objects=['a', 'b'])
            open_pub = param.Selector(default='a', objects=['a', 'b'], check_on_set=False)
            closed_secret = param.Selector(default='s1', objects=['s1', 's2'], secret=True)
            open_secret = param.Selector(default='s1', objects=['s1'], check_on_set=False, secret=True)
            obj_secret = param.ObjectSelector(default='o1', objects=['o1', 'o2'], secret=True)
            list_open = param.ListSelector(default=['x'], objects=['x', 'y'], check_on_set=False)
            list_secret = param.ListSelector(default=['k1'], objects=['k1', 'k2'], secret=True)

        # Even after successful assignment adds a value to open_secret.objects,
        # neither safe nor legacy schemas may export it.
        _ = SelSchema(open_secret='LIVE-CRED')

        safe_schema = SelSchema.param.schema(mode='dict', properties_only=False)
        props = safe_schema['properties']
        assert props['closed_pub']['enum'] == ['a', 'b']
        assert 'enum' not in props['open_pub']
        assert 'enum' not in props['closed_secret']
        assert 'enum' not in props['open_secret']
        assert 'enum' not in props['obj_secret']
        assert 'enum' not in props['list_open']['items']
        assert 'items' not in props['list_secret']
        assert 'LIVE-CRED' not in json.dumps(safe_schema)
        assert 's1' not in json.dumps(safe_schema)
        assert 'o1' not in json.dumps(safe_schema)
        assert 'k1' not in json.dumps(safe_schema)

        assert SelSchema.param.schema(mode='json', properties_only=False) == safe_schema


class TestSecretDiagnostics:
    def test_secret_dict_collapses_nested_error_loc(self):
        class WithSecretDict(param.Parameterized):
            creds = param.Dict(default={}, secret=True)

        with pytest.raises(param.ValidationError) as excinfo:
            WithSecretDict.param.from_dict({'creds': {'fixture_secret_key': CustomObject()}})

        err = excinfo.value
        assert len(err.errors) == 1
        assert err.errors[0]['loc'] == ('creds',)
        assert err.errors[0]['path'] == 'creds'
        assert 'fixture_secret_key' not in str(err)
        assert 'fixture_secret_key' not in repr(err.errors)

    def test_constructor_error_with_secret_is_generic_and_unchained(self):
        class RaisingCtor(param.Parameterized):
            token = param.String(default='', secret=True)
            host = param.String(default='localhost')

            def __init__(self, **params):
                super().__init__(**params)
                raise ValueError(f'rejecting kwargs: {params}')

        synthetic = 'SYNTHETIC-RESOLVED-TOKEN-999'
        formatted_tb = ''
        caught = None
        try:
            RaisingCtor.param.from_dict(
                {'token': '${TOKEN}', 'host': 'db'},
                secret_resolver=lambda name, val, p: synthetic,
            )
        except param.ValidationError as exc:
            caught = exc
            formatted_tb = traceback.format_exc()

        assert caught is not None
        assert caught.__cause__ is None
        assert caught.__context__ is None
        assert synthetic not in str(caught)
        assert synthetic not in repr(caught.errors)
        assert synthetic not in formatted_tb

    def test_instance_update_watcher_error_with_secret_is_generic_and_unchained(self):
        class RaisingWatch(param.Parameterized):
            token = param.String(default='', secret=True)

            @param.depends('token', watch=True)
            def _on_token(self):
                raise ValueError(f'watcher failed for {self.token}')

        obj = RaisingWatch()
        synthetic = 'SYNTHETIC-WATCH-TOKEN-888'
        formatted_tb = ''
        caught = None
        try:
            obj.param.from_dict({'token': synthetic})
        except param.ValidationError as exc:
            caught = exc
            formatted_tb = traceback.format_exc()

        assert caught is not None
        assert caught.__cause__ is None
        assert caught.__context__ is None
        assert synthetic not in str(caught)
        assert synthetic not in repr(caught.errors)
        assert synthetic not in formatted_tb

    def test_nested_grandchild_secret_constructor_error_is_generic_and_unchained(self):
        class GrandChild(param.Parameterized):
            token = param.String(default='', secret=True)

        class Child(param.Parameterized):
            gc = param.ClassSelector(class_=GrandChild, default=None, allow_None=True)

        class Parent(param.Parameterized):
            child = param.ClassSelector(class_=Child, default=None, allow_None=True)

            def __init__(self, **params):
                super().__init__(**params)
                raise ValueError(f'parent failed with {self.child.gc.token}')

        reg = {'child': Child, 'gc': GrandChild}
        synthetic = 'SYNTHETIC-GRANDCHILD-TOKEN-777'
        formatted_tb = ''
        caught = None
        try:
            Parent.param.from_dict(
                {'child': {'type': 'child', 'gc': {'type': 'gc', 'token': '${GC_TOK}'}}},
                registry=reg,
                secret_resolver=lambda name, val, p: synthetic,
            )
        except param.ValidationError as exc:
            caught = exc
            formatted_tb = traceback.format_exc()

        assert caught is not None
        assert caught.__cause__ is None
        assert caught.__context__ is None
        assert synthetic not in str(caught)
        assert synthetic not in repr(caught.errors)
        assert synthetic not in formatted_tb

    @pytest.mark.parametrize('exc_cls', [RuntimeError, KeyError])
    def test_constructor_non_value_error_with_secret_is_generic_and_unchained(self, exc_cls):
        """Constructor errors beyond ValueError/TypeError must not leak resolved secrets."""
        class RaisingCtor(param.Parameterized):
            token = param.String(default='', secret=True)
            host = param.String(default='localhost')

            def __init__(self, **params):
                super().__init__(**params)
                if exc_cls is KeyError:
                    raise KeyError(params['token'])
                raise RuntimeError(f"cannot connect with {params['token']}")

        synthetic = 'LEAKME-CTOR-999'
        caught = None
        try:
            RaisingCtor.param.from_dict(
                {'token': '${TOKEN}', 'host': 'db'},
                secret_resolver=lambda name, val, p: synthetic,
            )
        except param.ValidationError as exc:
            caught = exc

        assert caught is not None
        assert caught.__cause__ is None
        assert caught.__context__ is None
        assert caught.errors[0]['code'] == 'apply_error'
        assert exc_cls.__name__ in caught.errors[0]['reason']
        formatted_tb = ''.join(traceback.format_exception(caught))
        assert synthetic not in str(caught)
        assert synthetic not in repr(caught.errors)
        assert synthetic not in formatted_tb

    @pytest.mark.parametrize('exc_cls', [RuntimeError, KeyError])
    def test_instance_update_watcher_non_value_error_with_secret_is_generic_and_unchained(self, exc_cls):
        """Watcher errors beyond ValueError/TypeError must not leak resolved secrets."""
        class RaisingWatch(param.Parameterized):
            token = param.String(default='', secret=True)

            @param.depends('token', watch=True)
            def _on_token(self):
                if exc_cls is KeyError:
                    raise KeyError(self.token)
                raise RuntimeError(f'cannot connect with {self.token}')

        obj = RaisingWatch()
        synthetic = 'LEAKME-WATCH-888'
        caught = None
        try:
            obj.param.from_dict({'token': synthetic})
        except param.ValidationError as exc:
            caught = exc

        assert caught is not None
        assert caught.__cause__ is None
        assert caught.__context__ is None
        assert caught.errors[0]['code'] == 'apply_error'
        assert exc_cls.__name__ in caught.errors[0]['reason']
        formatted_tb = ''.join(traceback.format_exception(caught))
        assert synthetic not in str(caught)
        assert synthetic not in repr(caught.errors)
        assert synthetic not in formatted_tb

    @pytest.mark.parametrize('exc_cls', [RuntimeError, KeyError])
    def test_non_sensitive_non_value_error_propagates_unchanged(self, exc_cls):
        """Non-sensitive constructor/watcher errors outside ValueError/TypeError keep propagating."""
        class PlainCtor(param.Parameterized):
            a = param.Integer(default=1)

            def __init__(self, **params):
                super().__init__(**params)
                raise exc_cls('plain failure')

        class PlainWatch(param.Parameterized):
            a = param.Integer(default=1)

            @param.depends('a', watch=True)
            def _on_a(self):
                raise exc_cls('plain watch failure')

        with pytest.raises(exc_cls):
            PlainCtor.param.from_dict({'a': 2})

        obj = PlainWatch()
        with pytest.raises(exc_cls):
            obj.param.from_dict({'a': 2})

    def test_from_dict_instance_does_not_evaluate_dynamic_generator(self):
        """from_dict on an instance must not evaluate Dynamic generators on unrelated params."""
        calls: list[int] = []

        class CountingGenerator(numbergen.NumberGenerator):
            def __call__(self):
                calls.append(1)
                return float(len(calls))

        class D(param.Parameterized):
            a = param.Integer(default=1)
            r = param.Number(default=CountingGenerator(), serializable=False)

            @param.depends('a', watch=True)
            def _check_a(self):
                if self.a < 0:
                    raise ValueError('a must be non-negative')

        d = D()
        d.param.from_dict({'a': 2})
        assert d.a == 2
        assert len(calls) == 0

        with pytest.raises(param.ValidationError):
            d.param.from_dict({'a': -1})
        assert len(calls) == 0


class TestMinimalExportsAndNestedPreservation:
    @needs_jsonschema
    def test_model_required_fields_kept_even_when_equal_to_default(self):
        class M(param.Model):
            n: int
            message: str
            opt: int = 5

        m = M(n=0, message='')
        d = m.param.to_dict(exclude_defaults=True)
        assert d == {'n': 0, 'message': ''}
        Draft202012Validator(M.param.schema(mode='dict', properties_only=False)).validate(d)
        reloaded = M.param.from_dict(d)
        assert reloaded.n == 0
        assert reloaded.message == ''
        assert reloaded.opt == 5

    def test_nested_preserved_fields_respect_include_preserved_and_exclude_defaults(self):
        class Child(param.Parameterized):
            x = param.Integer(default=1)

        class Parent(param.Parameterized):
            child = param.ClassSelector(class_=Child, default=Child())

        reg = {'c': Child}
        child_with_extra = Child.param.from_dict({'x': 1, 'future': 'v2'}, unknown='preserve')
        parent = Parent(child=child_with_extra)

        # include_preserved=True: child differs because of 'future', so it is NOT dropped
        exported = parent.param.to_dict(exclude_defaults=True, include_preserved=True, registry=reg)
        assert exported == {'child': {'type': 'c', 'future': 'v2'}}

        # include_preserved=False: child's preserved field is excluded and child equals default -> dropped
        assert parent.param.to_dict(exclude_defaults=True, include_preserved=False, registry=reg) == {}

        # Non-default child with include_preserved=False must also omit child's preserved field
        child_changed = Child.param.from_dict({'x': 2, 'future': 'v2'}, unknown='preserve')
        parent2 = Parent(child=child_changed)
        assert parent2.param.to_dict(include_preserved=False, registry=reg) == {
            'child': {'type': 'c', 'x': 2}
        }
        assert parent2.param.to_dict(include_preserved=True, registry=reg) == {
            'child': {'type': 'c', 'x': 2, 'future': 'v2'}
        }


class TestNestedRedactedUpdates:
    def test_nested_child_redacted_update_preserves_live_secret(self):
        class CredChild(param.Parameterized):
            host = param.String(default='localhost')
            token = param.String(default='default-tok', secret=True)

        class Parent(param.Parameterized):
            title = param.String(default='v1')
            child = param.ClassSelector(class_=CredChild, default=None, allow_None=True)
            children = param.List(default=[], item_type=CredChild)

        reg = {'cred': CredChild}
        p = Parent(
            title='v1',
            child=CredChild(host='prod', token='live-token-1'),
            children=[
                CredChild(host='eu', token='live-eu'),
                CredChild(host='us', token='live-us'),
            ],
        )

        # Updating sibling fields on parent and single child preserves live secrets
        d = p.param.to_dict(registry=reg)
        assert d['child']['token'] == REDACTED
        d['title'] = 'v2'
        d['child']['host'] = 'staging'
        p.param.from_dict(d, registry=reg)
        assert p.title == 'v2'
        assert p.child.host == 'staging'
        assert p.child.token == 'live-token-1'
        assert [c.token for c in p.children] == ['live-eu', 'live-us']

        # Reordering a list moves each redacted secret with the child whose state it matches
        d_reordered = p.param.to_dict(registry=reg)
        d_reordered['children'] = list(reversed(d_reordered['children']))
        p.param.from_dict(d_reordered, registry=reg)
        assert [(c.host, c.token) for c in p.children] == [('us', 'live-us'), ('eu', 'live-eu')]

        # Shortening a list keeps the remaining child's secret
        d_resized = p.param.to_dict(registry=reg)
        d_resized['children'] = d_resized['children'][1:]
        p.param.from_dict(d_resized, registry=reg)
        assert [(c.host, c.token) for c in p.children] == [('eu', 'live-eu')]

        # Children whose public state is identical are ambiguous: rejected, nothing changes
        p.children = [CredChild(host='x', token='t1'), CredChild(host='x', token='t2')]
        d_ambiguous = p.param.to_dict(registry=reg)
        with pytest.raises(param.ValidationError) as excinfo:
            p.param.from_dict(d_ambiguous, registry=reg)
        assert any(e['code'] == 'secret_error' for e in excinfo.value.errors)
        assert [c.token for c in p.children] == ['t1', 't2']

        # Replacing child=None with a redacted payload must be rejected
        empty_p = Parent(child=None)
        with pytest.raises(param.ValidationError) as excinfo:
            empty_p.param.from_dict(
                {'child': {'type': 'cred', 'host': 'x', 'token': REDACTED}},
                registry=reg,
            )
        assert excinfo.value.errors[0]['code'] == 'secret_error'
        assert empty_p.child is None

        # Replacing an existing child with a different subclass carrying REDACTED must be rejected
        class OtherCredChild(CredChild):
            pass

        reg_multi = {'cred': CredChild, 'other': OtherCredChild}
        with pytest.raises(param.ValidationError) as excinfo:
            p.param.from_dict(
                {'child': {'type': 'other', 'host': 'other', 'token': REDACTED}},
                registry=reg_multi,
            )
        assert excinfo.value.errors[0]['code'] == 'secret_error'
        assert type(p.child) is CredChild
        assert p.child.token == 'live-token-1'

        # Reordering with explicit non-redacted secrets succeeds
        p.param.from_dict(
            {
                'children': [
                    {'type': 'cred', 'host': 'us', 'token': 'new-us'},
                    {'type': 'cred', 'host': 'eu', 'token': 'new-eu'},
                ]
            },
            registry=reg,
        )
        assert [(c.host, c.token) for c in p.children] == [('us', 'new-us'), ('eu', 'new-eu')]

    def test_nested_list_partial_edit_only_reports_changed_redacted_item(self):
        class Tok(param.Parameterized):
            x = param.Integer(default=0)
            token = param.String(default='', secret=True)

        class Holder(param.Parameterized):
            items = param.List(default=[], item_type=Tok)

        reg = {'tok': Tok}
        h = Holder(items=[Tok(token='L1', x=1), Tok(token='L2', x=5)])

        # Changing items[0].x while leaving items[1] unchanged only flags items[0].token
        d = h.param.to_dict(registry=reg)
        d['items'][0]['x'] = 9
        with pytest.raises(param.ValidationError) as excinfo:
            h.param.from_dict(d, registry=reg)
        assert [e['loc'] for e in excinfo.value.errors] == [('items', 0, 'token')]
        assert excinfo.value.errors[0]['code'] == 'secret_error'
        assert [(it.x, it.token) for it in h.items] == [(1, 'L1'), (5, 'L2')]

        # Updating items[0] with an explicit token preserves unchanged items[1]'s secret
        d['items'][0]['token'] = 'L1-new'
        h.param.from_dict(d, registry=reg)
        assert [(it.x, it.token) for it in h.items] == [(9, 'L1-new'), (5, 'L2')]


class TestLegacyPickleMigration:
    def test_pre_change_parameter_pickle_state_migrates_cleanly(self):
        obj = _PickleLegacyTarget(a=7, s='hi')
        # Force an instance-specific parameter copy so it is pickled on the instance
        obj.param.name.doc = 'custom instance doc'

        # Simulate a Parameter pickled before 'serializable' and 'secret' slots existed
        inst_name_param = obj.param.name
        legacy_param_state = inst_name_param.__getstate__()
        legacy_param_state.pop('serializable')
        legacy_param_state.pop('secret')
        restored_param = type(inst_name_param).__new__(type(inst_name_param))
        restored_param.__setstate__(legacy_param_state)
        assert restored_param.serializable is True
        assert restored_param.secret is False

        # Also simulate legacy _InstancePrivate state without 'unknown_values'
        legacy_priv_state = obj._param__private.__getstate__()
        legacy_priv_state.pop('unknown_values')
        restored_priv = type(obj._param__private).__new__(type(obj._param__private))
        restored_priv.__setstate__(legacy_priv_state)
        assert restored_priv.unknown_values is None

        # Attach migrated state onto a fresh object and verify JSON, to_dict, and re-pickle
        obj._param__private = restored_priv
        obj._param__private.params['name'] = restored_param
        json_out = obj.param.serialize_parameters()
        assert '"a": 7' in json_out
        dict_out = obj.param.to_dict()
        assert dict_out['a'] == 7
        repickled = pickle.loads(pickle.dumps(obj))
        assert repickled.a == 7
        assert repickled.param.name.serializable is True
        assert repickled.param.name.secret is False


class TestSchemaDatesAndRedactions:
    @needs_jsonschema
    def test_date_and_daterange_validate_naive_aware_and_date_only_with_active_checker(self):
        class Dates(param.Parameterized):
            when = param.Date(default=dt.datetime(2025, 1, 15, 10, 30, 0))
            span = param.DateRange(
                default=(dt.datetime(2025, 1, 1, 0, 0), dt.datetime(2025, 1, 2, 12, 30))
            )

        schema = Dates.param.schema(mode='dict', properties_only=False)
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, format_checker=_make_active_rfc3339_checker())

        # Naive datetimes (default)
        validator.validate(Dates().param.to_dict())

        # Aware datetimes (RFC 3339 with offset)
        aware = Dates(
            when=dt.datetime(2025, 6, 1, 8, 15, 30, tzinfo=dt.timezone.utc),
            span=(
                dt.datetime(2025, 6, 1, 0, 0, tzinfo=dt.timezone.utc),
                dt.datetime(2025, 6, 2, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=2))),
            ),
        )
        validator.validate(aware.param.to_dict())

        # Date-only values
        date_only = Dates(
            when=dt.date(2025, 6, 1),
            span=(dt.date(2025, 6, 1), dt.date(2025, 6, 2)),
        )
        validator.validate(date_only.param.to_dict())

        # Invalid strings still fail
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({'when': 'not-a-date', 'span': ['2025-01-01', '2025-01-02']})

    @needs_jsonschema
    def test_secret_config_export_validates_against_schema(self):
        schema = SecretConfig.param.schema(mode='dict', properties_only=False)
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)

        cfg = SecretConfig(host='api.example.com', api_key='sk-live')
        exported = cfg.param.to_dict()
        assert exported['api_key'] == REDACTED
        assert exported['mode'] == REDACTED
        validator.validate(exported)

        # Valid explicit secret still passes, invalid non-redacted secret still fails regex
        validator.validate({'host': 'api.example.com', 'api_key': 'sk-valid', 'mode': 'a'})
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({'host': 'api.example.com', 'api_key': 'invalid-key', 'mode': 'a'})


class TestMixedDictAndRegistered:
    @needs_jsonschema
    def test_mixed_dict_and_registered_round_trip_and_schema(self):
        reg_single = {'range': RangeFilter}
        reg_multi = {'range': RangeFilter, 'values': ValuesFilter}

        class Mixed(param.Parameterized):
            scalar = param.ClassSelector(class_=(dict, BaseFilter), default=None, allow_None=True)
            items = param.List(default=[], item_type=(dict, BaseFilter))

        for reg in (reg_single, reg_multi):
            schema = Mixed.param.schema(mode='dict', registry=reg, properties_only=False)
            Draft202012Validator.check_schema(schema)
            validator = Draft202012Validator(schema)

            # Plain dict + registered object round-trip cleanly
            m = Mixed(
                scalar={'plain': 1, 'nested': {'ok': True}},
                items=[{'k': 'v'}, RangeFilter(field='x', low=1.0, high=2.0)],
            )
            d = m.param.to_dict(registry=reg)
            validator.validate(d)
            restored = Mixed.param.from_dict(d, registry=reg)
            assert restored.scalar == {'plain': 1, 'nested': {'ok': True}}
            assert restored.items[0] == {'k': 'v'}
            assert isinstance(restored.items[1], RangeFilter)
            assert restored.items[1].field == 'x'

            # Registered scalar also round-trips cleanly
            m2 = Mixed(scalar=RangeFilter(field='y', low=0.0, high=5.0))
            d2 = m2.param.to_dict(registry=reg)
            validator.validate(d2)
            assert isinstance(Mixed.param.from_dict(d2, registry=reg).scalar, RangeFilter)

            # Ambiguous / unknown tagged mapping is rejected by BOTH from_dict and schema
            bad_payload = {'scalar': {'type': 'unknown_tag', 'k': 1}, 'items': []}
            with pytest.raises(param.ValidationError) as excinfo:
                Mixed.param.from_dict(bad_payload, registry=reg)
            assert excinfo.value.errors[0]['code'] == 'unknown_registry_type'
            with pytest.raises(jsonschema.ValidationError):
                validator.validate(bad_payload)

            bad_list = {'scalar': None, 'items': [{'type': 'unknown_tag', 'k': 1}]}
            with pytest.raises(param.ValidationError):
                Mixed.param.from_dict(bad_list, registry=reg)
            with pytest.raises(jsonschema.ValidationError):
                validator.validate(bad_list)

            # Plain dict containing active type_key is refused on safe to_dict
            m_ambig = Mixed(scalar={'type': 'not-a-filter'})
            with pytest.raises(UnsafeserializableException, match='discriminator'):
                m_ambig.param.to_dict(registry=reg)


class TestRecursiveSchemaSpecialTags:
    @needs_jsonschema
    def test_recursive_schema_validates_payloads_with_slash_and_tilde_tags(self):
        for reg in (
            {'foo/bar': TreeNode},
            {'a~b': TreeNode},
            {'foo/bar': TreeNode, 'foo~bar': TreeNode},
        ):
            schema = TreeNode.param.schema(mode='dict', registry=reg, properties_only=False)
            Draft202012Validator.check_schema(schema)
            assert '$defs' in schema
            validator = Draft202012Validator(schema)

            tree = TreeNode(
                label='root',
                children=[TreeNode(label='mid', children=[TreeNode(label='leaf')])],
            )
            payload = tree.param.to_dict(registry=reg)
            validator.validate(payload)

            # Also ensure invalid nested payload is caught through $ref
            bad = {'label': 'root', 'children': [{'type': next(iter(reg)), 'label': 123}]}
            with pytest.raises(jsonschema.ValidationError):
                validator.validate(bad)


class TestJsonCompatibility:
    @pytest.mark.parametrize('unknown_policy', ['error', 'ignore', 'preserve'])
    def test_non_string_keys_rejected_cleanly(self, unknown_policy):
        class C(param.Parameterized):
            x = param.Integer(default=1)

        with pytest.raises(param.ValidationError) as excinfo:
            C.param.from_dict({None: 'null_key', 123: 'int_key'}, unknown=unknown_policy)  # type: ignore[dict-item]
        by_path = {e['path']: e['code'] for e in excinfo.value.errors}
        assert by_path == {'None': 'type_error', '123': 'type_error'}

    @pytest.mark.parametrize('bad_float', [float('nan'), float('inf'), float('-inf')])
    def test_non_finite_floats_rejected_on_input_and_output(self, bad_float):
        class NumCfg(param.Parameterized):
            n = param.Number(default=1.0)
            r = param.Range(default=(0.0, 1.0))
            t = param.NumericTuple(default=(1.0, 2.0), length=2)
            d = param.Dict(default={})
            items = param.List(default=[])

        # Input rejection under safe=True
        with pytest.raises(param.ValidationError) as excinfo:
            NumCfg.param.from_dict(
                {
                    'n': bad_float,
                    'r': [0.0, bad_float],
                    't': [bad_float, 1.0],
                    'd': {'v': bad_float},
                    'items': [bad_float],
                }
            )
        paths = {e['path'] for e in excinfo.value.errors}
        assert paths == {'n', 'r[1]', 't[0]', 'd.v', 'items[0]'}

        # Output rejection under safe=True
        with pytest.raises(UnsafeserializableException):
            NumCfg(n=bad_float).param.to_dict()
        with pytest.raises(UnsafeserializableException):
            NumCfg(d={'v': bad_float}).param.to_dict()
        with pytest.raises(UnsafeserializableException):
            NumCfg(items=[bad_float]).param.to_dict()

        # Valid export is strictly JSON-serializable with allow_nan=False
        dumped = json.dumps(NumCfg().param.to_dict(), allow_nan=False)
        assert '"n": 1.0' in dumped


class TestEntryPointConsistency:
    def test_json_bulk_deserialize_skips_redacted_secrets_and_non_serializable(self):
        class C(param.Parameterized):
            host = param.String(default='localhost')
            api_key = param.String(default='sk-default', secret=True)
            cache = param.Integer(default=1, serializable=False)

        c = C(host='prod', api_key='sk-live', cache=99)
        raw_json = c.param.serialize_parameters()
        assert 'sk-live' not in raw_json
        assert 'cache' not in raw_json

        # Deserializing skips redacted secret so applying does not overwrite live credential
        parsed = c.param.deserialize_parameters(raw_json)
        assert 'api_key' not in parsed
        assert parsed['host'] == 'prod'
        c.param.update({k: v for k, v in parsed.items() if k != 'name'})
        assert c.api_key == 'sk-live'

        # Subset-based JSON bulk deserialization also skips redacted secret
        parsed_sub = c.param.deserialize_parameters(raw_json, subset=['host', 'api_key'])
        assert parsed_sub == {'host': 'prod'}
        c.param.update(parsed_sub)
        assert c.api_key == 'sk-live'

        # Dict-mode bulk deserialization skips redacted secret too
        raw_dict = c.param.serialize_parameters(mode='dict')
        parsed_dict = c.param.deserialize_parameters(raw_dict, mode='dict')
        assert parsed_dict == {'host': 'prod'}
        c.param.update(parsed_dict)
        assert c.api_key == 'sk-live'

        # Non-redacted secret value still deserializes normally
        parsed_new = c.param.deserialize_parameters(json.dumps({'host': 'dev', 'api_key': 'sk-new'}))
        assert parsed_new == {'host': 'dev', 'api_key': 'sk-new'}

        # serializable=False in incoming JSON is rejected as in dict mode
        with pytest.raises(param.ValidationError, match="'cache' is not serializable"):
            c.param.deserialize_parameters(json.dumps({'host': 'dev', 'cache': 5}))

    def test_single_value_entry_points_handle_redactions_exclusions_and_auto_names(self):
        class C(param.Parameterized):
            host = param.String(default='localhost')
            api_key = param.String(default='sk-default', secret=True)
            cache = param.Integer(default=1, serializable=False)

        c = C(host='prod', api_key='sk-live')

        # Dict mode serialize_value('name') succeeds on auto-named instance (no KeyError)
        assert c.param.serialize_value('name', mode='dict') == c.name

        # Both modes reject serializable=False on single-value serialize and deserialize
        with pytest.raises(UnserializableException):
            c.param.serialize_value('cache', mode='dict')
        with pytest.raises(UnserializableException):
            c.param.serialize_value('cache', mode='json')

        with pytest.raises(param.ValidationError):
            c.param.deserialize_value('cache', 5, mode='dict')
        with pytest.raises(ValueError, match='not serializable'):
            c.param.deserialize_value('cache', '5', mode='json')

        # Both modes reject redacted '***' on single-value deserialize
        with pytest.raises(param.ValidationError) as excinfo:
            c.param.deserialize_value('api_key', REDACTED, mode='dict')
        assert excinfo.value.errors[0]['code'] == 'secret_error'
        with pytest.raises(ValueError, match='redacted'):
            c.param.deserialize_value('api_key', json.dumps(REDACTED), mode='json')


class TestCustomParameterPolicy:
    def test_custom_parameter_subclass_validator_never_runs_in_safe_mode(self):
        calls: list[object] = []

        class RecordingNumber(param.Number):
            def _validate(self, val):
                calls.append(val)
                super()._validate(val)

        class WithCustom(param.Parameterized):
            val = RecordingNumber(default=1.0)

        calls.clear()
        with pytest.raises(UnsafeserializableException):
            WithCustom.param.from_dict({'val': 2.5})
        with pytest.raises(UnsafeserializableException):
            WithCustom().param.to_dict()
        with pytest.raises(UnsafeserializableException):
            WithCustom.param.schema(mode='dict', properties_only=False)
        assert calls == []

        # Explicit safe=False allows custom descriptors for trusted data
        inst = WithCustom.param.from_dict({'val': 2.5}, safe=False)
        assert inst.val == 2.5
        assert 2.5 in calls


class TestJSONSchemaMapping:
    """The Parameter <-> JSON Schema mapping in param._jsonschema, both directions."""

    PARAMETERS = {
        'boolean': (param.Boolean, dict(default=True, doc='A flag.')),
        'integer': (param.Integer, dict(default=2, bounds=(0, 10), label='Count')),
        'number': (param.Number, dict(default=0.5, bounds=(0, 1), inclusive_bounds=(False, True))),
        'number_open': (param.Number, dict(default=None, allow_None=True)),
        'string': (param.String, dict(default='ab', regex='^a')),
        'date': (param.Date, dict(default=dt.datetime(2020, 1, 2, 3, 4))),
        'calendar_date': (param.CalendarDate, dict(default=dt.date(2020, 1, 2))),
        'date_range': (param.DateRange, dict(default=(dt.datetime(2020, 1, 1), dt.datetime(2020, 1, 2)))),
        'calendar_date_range': (param.CalendarDateRange, dict(default=(dt.date(2020, 1, 1), dt.date(2020, 1, 2)))),
        'range': (param.Range, dict(default=(0, 1), bounds=(0, 5))),
        'numeric_tuple': (param.NumericTuple, dict(default=(1, 2, 3))),
        'tuple': (param.Tuple, dict(default=('a', 1))),
        'dict': (param.Dict, dict(default={'a': 1})),
        'list': (param.List, dict(default=[1], item_type=int, bounds=(1, 3))),
        'list_untyped': (param.List, dict(default=['a', 1])),
        'selector': (param.Selector, dict(default='a', objects=['a', 'b'])),
        'list_selector': (param.ListSelector, dict(default=['a'], objects=['a', 'b'])),
        'secret': (param.String, dict(default='s', secret=True)),
        'secret_number': (param.Number, dict(default=1.0, bounds=(0, 2), secret=True, allow_None=True)),
        'readonly': (param.Integer, dict(default=1, readonly=True)),
    }

    @staticmethod
    def _schema(ptype, kwargs):
        cls = type('P', (param.Parameterized,), {'x': ptype(**kwargs)})
        return cls.param.schema(mode='dict', properties_only=False)['properties']['x']

    @pytest.mark.parametrize('key', list(PARAMETERS))
    def test_schema_round_trip(self, key):
        from param._jsonschema import parameter_from_schema

        ptype, kwargs = self.PARAMETERS[key]
        schema = self._schema(ptype, kwargs)
        new_type, new_kwargs = parameter_from_schema(schema)
        assert self._schema(new_type, new_kwargs) == schema
        if key not in ('numeric_tuple',):
            assert issubclass(new_type, ptype)
        assert new_kwargs.get('secret', False) == kwargs.get('secret', False)

    @pytest.mark.parametrize('schema', [
        {'type': 'string', 'writeOnly': True},
        {'type': 'string', 'format': 'password'},
        {'anyOf': [{'type': 'integer'}, {'const': '***'}], 'writeOnly': True},
    ])
    def test_secret_keywords_map_to_secret(self, schema):
        from param._jsonschema import parameter_from_schema

        _, kwargs = parameter_from_schema(schema)
        assert kwargs['secret'] is True

    def test_inverse_keywords(self):
        from param._jsonschema import parameter_from_schema

        ptype, kwargs = parameter_from_schema({
            'anyOf': [{'type': 'number', 'exclusiveMinimum': 0, 'maximum': 5, 'multipleOf': 0.5}, {'type': 'null'}],
        })
        assert ptype is param.Number
        assert kwargs == {
            'allow_None': True, 'bounds': (0, 5), 'inclusive_bounds': (False, True),
            'step': 0.5, 'default': None,
        }
        assert parameter_from_schema({'const': 'x'}) == (param.Selector, {'objects': ['x']})
        assert parameter_from_schema({'type': 'array', 'items': {'type': 'string'}, 'maxItems': 3}) == (
            param.List, {'item_type': str, 'bounds': (0, 3)}
        )

    def test_json_and_dict_schemas_share_numeric_bounds(self):
        class P(param.Parameterized):
            x = param.Number(default=1, bounds=(0, 2), inclusive_bounds=(True, False))

        json_mode = P.param.schema(properties_only=False)['properties']['x']
        assert json_mode == P.param.schema(mode='dict', properties_only=False)['properties']['x']
        assert (json_mode['minimum'], json_mode['exclusiveMaximum']) == (0, 2)


class TestSecretSelectorOptions:

    def _classes(self):
        class Child(param.Parameterized):
            token = param.Selector(objects=['init'], check_on_set=False, secret=True)

        class Parent(param.Parameterized):
            child = param.ClassSelector(class_=Child, default=None, allow_None=True)
            n = param.Integer(default=0)

        return Child, Parent

    def test_rejected_nested_load_does_not_add_secret_to_options(self):
        Child, Parent = self._classes()
        with pytest.raises(param.ValidationError):
            Parent.param.from_dict(
                {'child': {'type': 'c', 'token': 'leak-1'}, 'n': 'bad'}, registry={'c': Child},
            )
        assert 'leak-1' not in Child().param.token.get_range().values()
        assert 'leak-1' not in Child.param.token.objects

    def test_successful_nested_load_does_not_add_secret_to_options(self):
        Child, Parent = self._classes()
        p = Parent.param.from_dict({'child': {'type': 'c', 'token': 'leak-2'}}, registry={'c': Child})
        assert p.child.token == 'leak-2'
        assert 'leak-2' not in Child().param.token.get_range().values()

    def test_open_secret_list_selector_does_not_add_to_options(self):
        class C(param.Parameterized):
            tokens = param.ListSelector(default=[], objects=[], check_on_set=False, secret=True)

        c = C.param.from_dict({'tokens': ['s1']})
        assert c.tokens == ['s1']
        assert 's1' not in C.param.tokens.objects

    def test_nested_objects_are_not_constructed_when_the_input_is_invalid(self):
        constructed = []

        class Child(param.Parameterized):
            x = param.Integer(default=0)

            def __init__(self, **params):
                constructed.append(params)
                super().__init__(**params)

        class Parent(param.Parameterized):
            child = param.ClassSelector(class_=Child, default=None, allow_None=True)
            n = param.Integer(default=0)

        with pytest.raises(param.ValidationError):
            Parent.param.from_dict({'child': {'x': 1}, 'n': 'bad'}, registry={'c': Child})
        assert constructed == []
        Parent.param.from_dict({'child': {'x': 1}}, registry={'c': Child})
        assert constructed == [{'x': 1}]


class TestStrictValueEquality:

    def test_reordered_children_keep_their_own_secrets_when_values_differ_by_bool(self):
        class Tenant(param.Parameterized):
            cfg = param.Dict(default={})
            token = param.String(default='', secret=True)

        class Holder(param.Parameterized):
            children = param.List(default=[], item_type=Tenant)

        reg = {'t': Tenant}
        h = Holder(children=[Tenant(cfg={'tenant': True}, token='t-true'), Tenant(cfg={'tenant': 1}, token='t-one')])
        d = h.param.to_dict(registry=reg)
        d['children'].reverse()
        h.param.from_dict(d, registry=reg)
        assert [(c.cfg, c.token) for c in h.children] == [({'tenant': 1}, 't-one'), ({'tenant': True}, 't-true')]
        assert type(h.children[0].cfg['tenant']) is int
        assert type(h.children[1].cfg['tenant']) is bool

    def test_exclude_defaults_keeps_bool_that_equals_numeric_default(self):
        class D(param.Parameterized):
            cfg = param.Dict(default={'a': 1})
            flag = param.Parameter(default=1, serializable=False)

        assert D(cfg={'a': True}).param.to_dict(exclude_defaults=True) == {'cfg': {'a': True}}
        assert D(cfg={'a': 1}).param.to_dict(exclude_defaults=True) == {}


class TestNestedInstancePolicy:

    def _classes(self):
        class Child(param.Parameterized):
            token = param.String(default='')

        class Root(param.Parameterized):
            child = param.ClassSelector(class_=Child, default=None, allow_None=True)
            children = param.List(default=[], item_type=Child)

        return Child, Root, {'c': Child}

    def test_explicit_replacement_keeps_instance_secret(self):
        Child, Root, reg = self._classes()
        root = Root(child=Child(token='orig'))
        root.child.param.token.secret = True
        assert root.param.to_dict(registry=reg)['child']['token'] == REDACTED
        root.param.from_dict({'child': {'type': 'c', 'token': 'new-sentinel'}}, registry=reg)
        assert root.child.token == 'new-sentinel'
        assert root.param.to_dict(registry=reg)['child']['token'] == REDACTED

    def test_redacted_round_trip_keeps_instance_secret(self):
        Child, Root, reg = self._classes()
        root = Root(child=Child(token='orig'))
        root.child.param.token.secret = True
        root.param.from_dict(root.param.to_dict(registry=reg), registry=reg)
        assert root.child.token == 'orig'
        assert root.child.param.token.secret
        assert root.param.to_dict(registry=reg)['child']['token'] == REDACTED

    def test_instance_serializable_false_still_rejects_the_field(self):
        Child, Root, reg = self._classes()
        root = Root(child=Child(token='orig'))
        root.child.param.token.serializable = False
        with pytest.raises(param.ValidationError) as excinfo:
            root.param.from_dict({'child': {'type': 'c', 'token': 'x'}}, registry=reg)
        assert excinfo.value.errors[0]['loc'] == ('child', 'token')
        assert root.child.token == 'orig'

    def test_list_children_keep_instance_secret(self):
        Child, Root, reg = self._classes()
        root = Root(children=[Child(token='a')])
        root.children[0].param.token.secret = True
        root.param.from_dict(root.param.to_dict(registry=reg), registry=reg)
        assert root.children[0].token == 'a'
        assert root.param.to_dict(registry=reg)['children'][0]['token'] == REDACTED

    def test_unmatched_replacement_of_protected_list_children_is_rejected(self):
        Child, Root, reg = self._classes()
        root = Root(children=[Child(token='a'), Child(token='b')])
        for c in root.children:
            c.param.token.secret = True
        with pytest.raises(param.ValidationError) as excinfo:
            root.param.from_dict(
                {'children': [{'type': 'c', 'token': 'sentinel-x'}, {'type': 'c', 'token': 'sentinel-y'}]},
                registry=reg,
            )
        assert {e['code'] for e in excinfo.value.errors} == {'secret_error'}
        assert 'sentinel' not in str(excinfo.value)
        assert [c.token for c in root.children] == ['a', 'b']

    def test_replacing_protected_child_with_other_class_is_rejected(self):
        Child, Root, reg = self._classes()

        class Sub(Child):
            pass

        reg = {**reg, 's': Sub}
        root = Root(child=Child(token='orig'))
        root.child.param.token.secret = True
        with pytest.raises(param.ValidationError) as excinfo:
            root.param.from_dict({'child': {'type': 's', 'token': 'LEAK'}}, registry=reg)
        assert {e['code'] for e in excinfo.value.errors} == {'secret_error'}
        assert 'LEAK' not in str(excinfo.value)
        assert root.child.token == 'orig'
        assert type(root.child) is Child

    def test_replacing_protected_list_child_with_other_class_is_rejected(self):
        Child, Root, reg = self._classes()

        class Sub(Child):
            pass

        reg = {**reg, 's': Sub}
        root = Root(children=[Child(token='k1')])
        root.children[0].param.token.secret = True
        with pytest.raises(param.ValidationError) as excinfo:
            root.param.from_dict({'children': [{'type': 's', 'token': 'LEAK2'}]}, registry=reg)
        assert {e['code'] for e in excinfo.value.errors} == {'secret_error'}
        assert 'LEAK2' not in str(excinfo.value)
        assert [c.token for c in root.children] == ['k1']


class TestLegacyJSONSecretErrors:

    class _Dates(param.Parameterized):
        x = param.Date(default=None, allow_None=True, secret=True)
        y = param.Date(default=None, allow_None=True)

    def _assert_generic(self, exc):
        assert 'sentinel' not in str(exc)
        assert isinstance(exc, param.ValidationError)
        assert [e['reason'] for e in exc.errors] == ["Invalid value for secret parameter 'x'."]
        assert exc.__cause__ is None
        assert exc.__context__ is None
        assert 'sentinel' not in ''.join(traceback.format_exception_only(exc))

    def test_deserialize_value(self):
        with pytest.raises(ValueError) as excinfo:
            self._Dates.param.deserialize_value('x', '"sentinel"')
        self._assert_generic(excinfo.value)

    def test_deserialize_parameters(self):
        with pytest.raises(ValueError) as excinfo:
            self._Dates.param.deserialize_parameters('{"x": "sentinel"}')
        self._assert_generic(excinfo.value)

    def test_ordinary_fields_keep_their_errors(self):
        with pytest.raises(ValueError, match='sentinel'):
            self._Dates.param.deserialize_value('y', '"sentinel"')
        with pytest.raises(ValueError, match='sentinel'):
            self._Dates.param.deserialize_parameters('{"y": "sentinel"}')


class TestFailedUpdateRestoresValues:

    def test_watcher_failure_restores_values_without_replaying_the_watcher(self):
        calls = []

        class W(param.Parameterized):
            v = param.Integer(default=0)
            key = param.String(default='one', secret=True)

            @param.depends('v', watch=True)
            def _check(self):
                calls.append(self.v)
                if self.v == 2:
                    raise RuntimeError('rejected')

        w = W()
        with pytest.raises(param.ValidationError) as excinfo:
            w.param.from_dict({'v': 2, 'key': 'two'})
        assert excinfo.value.errors[0]['code'] == 'apply_error'
        assert 'two' not in str(excinfo.value)
        assert (w.v, w.key) == (0, 'one')
        assert calls == [2]


class TestOpenSelectorOptions:

    class _Open(param.Parameterized):
        tags = param.ListSelector(default=[], objects=[], check_on_set=False)
        choice = param.Selector(default=None, objects=[], check_on_set=False, allow_None=True)

    @pytest.mark.parametrize('bad', [{'x': 1}, ['x'], float('nan')])
    def test_open_list_selector_rejects_non_primitive_items(self, bad):
        with pytest.raises(param.ValidationError) as excinfo:
            self._Open.param.from_dict({'tags': ['ok', bad]})
        assert [e['loc'] for e in excinfo.value.errors] == [('tags', 1)]
        assert self._Open.param.tags.objects == []
        assert self._Open.param.to_dict(subset=['tags', 'choice']) == {'tags': [], 'choice': None}
        assert self._Open().param.to_dict() == {'tags': [], 'choice': None}

    def test_open_selector_rejects_tuples(self):
        with pytest.raises(param.ValidationError) as excinfo:
            self._Open.param.from_dict({'choice': (1, 2)})
        assert excinfo.value.errors[0]['code'] == 'unsafe_value'
        assert self._Open.param.choice.objects == []

    def test_open_selector_accepts_new_primitives(self):
        o = self._Open.param.from_dict({'tags': ['a'], 'choice': 'b'})
        assert (o.tags, o.choice) == (['a'], 'b')

    def test_safe_load_does_not_grow_shared_options(self):
        class Open(param.Parameterized):
            tags = param.ListSelector(default=[], objects=['x'], check_on_set=False)
            choice = param.Selector(default='a', objects=['a'], check_on_set=False)

        for i in range(3):
            o = Open.param.from_dict({'tags': [f't{i}'], 'choice': f'c{i}'})
            assert (o.tags, o.choice) == ([f't{i}'], f'c{i}')
        existing = Open()
        existing.param.from_dict({'tags': ['u'], 'choice': 'u'})
        assert (existing.tags, existing.choice) == (['u'], 'u')
        assert Open.param.tags.objects == ['x']
        assert Open.param.choice.objects == ['a']
        assert existing.param.choice.objects == ['a']
        assert not existing.param.choice.secret and not existing.param.tags.secret

    def test_watchers_see_loaded_open_selector_value_unredacted(self):
        class Open(param.Parameterized):
            choice = param.Selector(default='a', objects=['a'], check_on_set=False)

        o = Open()
        seen = []
        o.param.watch(lambda e: seen.append((o.param.choice.secret, o.param.to_dict()['choice'])), 'choice')
        o.param.from_dict({'choice': 'b'})
        assert seen == [(False, 'b')]
        assert Open.param.choice.objects == ['a']

    def test_unsafe_load_still_adds_options(self):
        class Open(param.Parameterized):
            choice = param.Selector(default='a', objects=['a'], check_on_set=False)

        Open.param.from_dict({'choice': 'trusted'}, safe=False)
        assert Open.param.choice.objects == ['a', 'trusted']


class TestTypedPrimitiveContainers:

    class _Typed(param.Parameterized):
        ints = param.List(default=[], item_type=int)
        one = param.ClassSelector(class_=int, default=0)
        floats = param.List(default=[], item_type=float)
        f = param.ClassSelector(class_=float, default=0.0)

    def test_bool_for_int_is_refused_on_export(self):
        with pytest.raises(UnsafeserializableException, match=r'ints\[0\]'):
            self._Typed(ints=[True]).param.to_dict()
        with pytest.raises(UnsafeserializableException, match='one'):
            self._Typed(one=True).param.to_dict()

    def test_json_integers_load_into_float_types(self):
        t = self._Typed.param.from_dict({'floats': [1, 2.5], 'f': 3})
        assert t.floats == [1.0, 2.5] and all(type(v) is float for v in t.floats)
        assert t.f == 3.0 and type(t.f) is float

    @pytest.mark.skipif(jsonschema is None, reason='jsonschema is not installed')
    def test_export_validates_against_schema_and_loads(self):
        t = self._Typed(ints=[1, 2], one=3, floats=[0.5], f=1.5)
        d = t.param.to_dict()
        Draft202012Validator(self._Typed.param.schema(mode='dict', properties_only=False)).validate(d)
        assert self._Typed.param.from_dict(d).param.to_dict() == d


@pytest.mark.skipif(jsonschema is None, reason='jsonschema is not installed')
class TestRootDispatchSchema:

    def _classes(self):
        class Base(param.Parameterized):
            a0 = param.Integer(default=0)

        class Sub(Base):
            a = param.Integer(default=0)

        return Base, Sub

    @pytest.mark.parametrize('type_key', ['type', 'kind'])
    def test_class_schema_accepts_tagged_subclasses(self, type_key):
        Base, Sub = self._classes()
        reg = {'s': Sub}
        schema = Base.param.schema(mode='dict', registry=reg, type_key=type_key, properties_only=False)
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        for data in ({type_key: 's', 'a': 1}, {'a0': 1}):
            validator.validate(data)
            Base.param.from_dict(data, registry=reg, type_key=type_key)
        assert not validator.is_valid({'a': 1})
        assert not validator.is_valid({type_key: 'other', 'a': 1})

    def test_instance_schema_accepts_its_own_tag(self):
        Base, Sub = self._classes()
        reg = {'s': Sub}
        schema = Sub().param.schema(mode='dict', registry=reg, properties_only=False)
        assert schema['properties']['type'] == {'enum': ['s']}
        Draft202012Validator(schema).validate({'type': 's', 'a': 2})


class TestSchemaIsolation:

    def test_null_branches_are_not_shared(self):
        class A(param.Parameterized):
            x = param.Integer(default=None, allow_None=True)
            y = param.String(default=None, allow_None=True)

        class B(param.Parameterized):
            z = param.Number(default=None, allow_None=True)

        schema = A.param.schema(mode='dict', properties_only=False)
        null = next(o for o in schema['properties']['x']['anyOf'] if o == {'type': 'null'})
        null['description'] = 'mutated'
        assert {'type': 'null'} in schema['properties']['y']['anyOf']
        assert {'type': 'null'} in B.param.schema(mode='dict', properties_only=False)['properties']['z']['anyOf']
        assert {'type': 'null'} in A.param.schema(mode='dict', properties_only=False)['properties']['x']['anyOf']


class TestCyclicAndAliasedInput:

    class _DictHolder(param.Parameterized):
        d = param.Dict(default={})

    def test_cyclic_dict_is_a_field_error(self):
        cyc = {}
        cyc['self'] = cyc
        with pytest.raises(param.ValidationError) as excinfo:
            self._DictHolder.param.from_dict({'d': cyc})
        assert excinfo.value.errors[0]['loc'] == ('d', 'self')
        assert 'cycle' in excinfo.value.errors[0]['reason']

    def test_cyclic_preserved_value_is_a_field_error(self):
        cyc = []
        cyc.append(cyc)
        with pytest.raises(param.ValidationError) as excinfo:
            self._DictHolder.param.from_dict({'extra': cyc}, unknown='preserve')
        assert excinfo.value.errors[0]['loc'] == ('extra', 0)

    def test_cyclic_registered_mapping_is_a_field_error(self):
        class Node(param.Parameterized):
            child = param.ClassSelector(class_=param.Parameterized, default=None, allow_None=True)

        data = {'type': 'n'}
        data['child'] = data
        with pytest.raises(param.ValidationError) as excinfo:
            Node.param.from_dict(data, registry={'n': Node})
        assert any('cycle' in e['reason'] for e in excinfo.value.errors)

    def test_shared_acyclic_value_is_copied(self):
        shared = {'k': [1, 2]}
        c = self._DictHolder.param.from_dict({'d': {'a': shared, 'b': shared}})
        assert c.d == {'a': {'k': [1, 2]}, 'b': {'k': [1, 2]}}
        assert c.d['a'] is not c.d['b']

    def test_alias_expansion_is_bounded(self, monkeypatch):
        import param.serializer as ser
        monkeypatch.setattr(ser, '_MAX_NODES', 1000)
        x = [1] * 10
        for _ in range(6):
            x = [x] * 10
        with pytest.raises(param.ValidationError) as excinfo:
            self._DictHolder.param.from_dict({'d': {'x': x}})
        assert [e['reason'] for e in excinfo.value.errors] == ['Input has more than 1000 values.']

    def test_deep_nesting_is_bounded(self):
        deep = {}
        cur = deep
        for _ in range(500):
            cur['n'] = {}
            cur = cur['n']
        with pytest.raises(param.ValidationError, match='nested more than'):
            self._DictHolder.param.from_dict({'d': deep})


class TestNumericBoundsFromSchema:

    @pytest.mark.parametrize(('schema', 'bounds', 'inclusive'), [
        ({'minimum': 10, 'exclusiveMinimum': 2}, (10, None), (True, True)),
        ({'minimum': 2, 'exclusiveMinimum': 10}, (10, None), (False, True)),
        ({'minimum': 5, 'exclusiveMinimum': 5}, (5, None), (False, True)),
        ({'maximum': 10, 'exclusiveMaximum': 20}, (None, 10), (True, True)),
        ({'maximum': 20, 'exclusiveMaximum': 10}, (None, 10), (True, False)),
        ({'maximum': 7, 'exclusiveMaximum': 7}, (None, 7), (True, False)),
    ])
    def test_tighter_bound_wins(self, schema, bounds, inclusive):
        from param._jsonschema import parameter_from_schema
        ptype, kwargs = parameter_from_schema({'type': 'integer', **schema})
        assert ptype is param.Integer
        assert kwargs['bounds'] == bounds
        assert kwargs['inclusive_bounds'] == inclusive


class TestJSONModeSchema:

    def test_safe_schema_is_the_document(self):
        class S(param.Parameterized):
            x = param.Integer(default=1)

        schema = S.param.schema(safe=True, properties_only=False)
        assert schema['$schema'] == DRAFT_2020_12_SCHEMA
        assert schema == S.param.schema(safe=True, mode='json', properties_only=False) == S.param.schema(mode='dict', properties_only=False)
        assert schema['properties']['x']['type'] == 'integer'

    def test_selector_options_keep_their_types(self):
        class S(param.Parameterized):
            x = param.Selector(objects=[1, '1'], default=1)

        assert S.param.schema(properties_only=False)['properties']['x']['enum'] == [1, '1']
        assert 'anyOf' not in S.param.schema(properties_only=False)['properties']['x']


class TestJSONAndDictParity:

    class _Fields(param.Parameterized):
        a = param.Integer(default=1)
        hidden = param.Integer(default=2, serializable=False)
        key = param.String(default='k', secret=True)

    def test_same_fields_and_redaction(self):
        p = self._Fields(name='p')
        from_json = json.loads(p.param.serialize_parameters())
        assert from_json == p.param.to_dict() == p.param.serialize_parameters(mode='dict')
        assert from_json['key'] == REDACTED

    def test_redaction_marker_is_skipped_in_both_modes(self):
        assert self._Fields.param.deserialize_parameters('{"a": 3, "key": "***"}') == {'a': 3}
        assert self._Fields.param.deserialize_parameters({'a': 3, 'key': REDACTED}, mode='dict') == {'a': 3}

    def test_secret_errors_match_in_both_modes(self):
        class D(param.Parameterized):
            x = param.Date(default=None, allow_None=True, secret=True)

        with pytest.raises(param.ValidationError) as json_exc:
            D.param.deserialize_value('x', '"sentinel"')
        with pytest.raises(param.ValidationError) as dict_exc:
            D.param.deserialize_value('x', 'sentinel', mode='dict')
        assert json_exc.value.errors == dict_exc.value.errors

    def test_subset_never_names_opted_out_fields(self):
        p = self._Fields()
        assert json.loads(p.param.serialize_parameters(subset=['hidden'])) == {}
        assert p.param.to_dict(subset=['hidden']) == {}


class TestNestedSecretBoundaries:

    def _open_classes(self, selector=True, secret_parent=False):
        if selector:
            field = param.Selector(default='a', objects=['a'], check_on_set=False)
        else:
            field = param.ListSelector(default=['a'], objects=['a'], check_on_set=False)

        class Child(param.Parameterized):
            token = field

        class Root(param.Parameterized):
            child = param.ClassSelector(class_=Child, default=None, allow_None=True, secret=secret_parent)

        return Child, Root, {'c': Child}

    @pytest.mark.parametrize('selector', [True, False])
    def test_instance_secret_open_selector_options_stay_private(self, selector):
        Child, Root, reg = self._open_classes(selector)
        root = Root(child=Child())
        root.child.param.token.secret = True
        value = 'sentinel' if selector else ['sentinel']
        root.param.from_dict({'child': {'type': 'c', 'token': value}}, registry=reg)
        assert root.child.token == value
        assert 'sentinel' not in str(Child().param.token.get_range())
        assert 'sentinel' not in str(Child.param.token.objects)
        assert root.child.param.token.secret
        assert 'sentinel' not in str(root.param.to_dict(registry=reg))

    @pytest.mark.parametrize('selector', [True, False])
    def test_secret_ancestor_keeps_open_options_private(self, selector):
        Child, Root, reg = self._open_classes(selector, secret_parent=True)
        value = 'sentinel' if selector else ['sentinel']
        root = Root.param.from_dict({'child': {'type': 'c', 'token': value}}, registry=reg)
        assert root.child.token == value
        assert 'sentinel' not in str(Child().param.token.get_range())
        assert not root.child.param.token.secret

    def _list_classes(self):
        class Leaf(param.Parameterized):
            token = param.Selector(default='a', objects=['a', 'b'])

        class Node(param.Parameterized):
            token = param.Selector(default='a', objects=['a', 'b'])
            leaf = param.ClassSelector(class_=Leaf, default=None, allow_None=True)

        class Root(param.Parameterized):
            nodes = param.List(default=[], item_type=Node)

        return Leaf, Node, Root, {'leaf': Leaf, 'node': Node}

    def test_unmatched_protected_item_is_refused_before_parsing(self):
        _, Node, Root, reg = self._list_classes()
        root = Root(nodes=[Node(), Node()])
        for n in root.nodes:
            n.param.token.secret = True
        with pytest.raises(param.ValidationError) as excinfo:
            root.param.from_dict({'nodes': [{'type': 'node', 'token': 'sentinel'}]}, registry=reg)
        assert {e['code'] for e in excinfo.value.errors} == {'secret_error'}
        assert 'sentinel' not in str(excinfo.value)

    def test_unmatched_item_with_protected_grandchild_is_refused(self):
        Leaf, Node, Root, reg = self._list_classes()
        root = Root(nodes=[Node(leaf=Leaf()), Node(leaf=Leaf())])
        for n in root.nodes:
            n.leaf.param.token.secret = True
        with pytest.raises(param.ValidationError) as excinfo:
            root.param.from_dict(
                {'nodes': [{'type': 'node', 'leaf': {'type': 'leaf', 'token': 'b'}}]}, registry=reg,
            )
        assert {e['code'] for e in excinfo.value.errors} == {'secret_error'}
        assert 'b' not in [n.leaf.token for n in root.nodes]
        assert all(n.leaf.param.token.secret for n in root.nodes)

    def test_failed_construction_inside_a_secret_field_is_generic(self):
        class Child(param.Parameterized):
            value = param.String(default='')

            def __init__(self, **kw):
                if kw.get('value'):
                    raise ValueError('rejected ' + kw['value'])
                super().__init__(**kw)

        class Root(param.Parameterized):
            child = param.ClassSelector(class_=Child, default=None, allow_None=True, secret=True)

        with pytest.raises(param.ValidationError) as excinfo:
            Root.param.from_dict({'child': {'type': 'c', 'value': 'sentinel'}}, registry={'c': Child})
        exc = excinfo.value
        assert 'sentinel' not in str(exc)
        assert exc.errors[0]['loc'] == ('child',)
        assert exc.errors[0]['code'] == 'apply_error'
        assert exc.__cause__ is None and exc.__context__ is None

    def test_failed_nested_construction_reports_the_full_path(self):
        class Leaf(param.Parameterized):
            value = param.String(default='')

            def __init__(self, **kw):
                if kw.get('value'):
                    raise ValueError('rejected')
                super().__init__(**kw)

        class Mid(param.Parameterized):
            children = param.List(default=[], item_type=Leaf)

        class Root(param.Parameterized):
            mid = param.ClassSelector(class_=Mid, default=None, allow_None=True)

        data = {'mid': {'type': 'mid', 'children': [{'type': 'leaf', 'value': 'x'}]}}
        with pytest.raises(param.ValidationError) as excinfo:
            Root.param.from_dict(data, registry={'mid': Mid, 'leaf': Leaf})
        assert excinfo.value.errors[0]['path'] == 'mid.children[0]'


class TestRollbackOfBindingsAndFlags:

    def test_watcher_that_freezes_the_parameter_is_rolled_back(self):
        class W(param.Parameterized):
            key = param.String(default='old', secret=True)

            @param.depends('key', watch=True)
            def _freeze(self):
                self.param.key.constant = True
                raise RuntimeError('rejected')

        w = W()
        with pytest.raises(param.ValidationError) as excinfo:
            w.param.from_dict({'key': 'new-credential'})
        assert w.key == 'old'
        assert not w.param.key.constant
        assert 'new-credential' not in str(excinfo.value)
        assert 'could not be restored' not in str(excinfo.value)

    def test_rollback_keeps_the_reference_binding(self):
        class Source(param.Parameterized):
            key = param.String(default='s0')

        class W(param.Parameterized):
            key = param.String(default='old', allow_refs=True)
            v = param.Integer(default=0)

            @param.depends('v', watch=True)
            def _check(self):
                if self.v == 2:
                    raise ValueError('rejected')

        src = Source()
        w = W(key=src.param.key)
        assert w.key == 's0'
        with pytest.raises(param.ValidationError):
            w.param.from_dict({'key': 'other', 'v': 2})
        assert w.key == 's0'
        src.key = 's1'
        assert w.key == 's1'

    def test_unrestorable_values_are_reported_without_leaking(self):
        class Stuck(param.String):
            def _validate(self, val):
                if val == 'old-credential':
                    raise ValueError('cannot restore ' + val)
                super()._validate(val)

        class W(param.Parameterized):
            key = Stuck(default='start')
            v = param.Integer(default=0)

            @param.depends('v', watch=True)
            def _check(self):
                raise ValueError('rejected')

        w = W()
        w._param__private.values['key'] = 'old-credential'
        with pytest.raises(param.ValidationError) as excinfo:
            w.param.from_dict({'key': 'new-credential', 'v': 1}, safe=False)
        message = str(excinfo.value)
        assert "could not be restored" in message and "'key'" in message
        assert 'old-credential' not in message and 'new-credential' not in message


class _TwoInts(param.Parameterized):
    x = param.Integer(default=0)
    y = param.Integer(default=0)


class TestOneShotSubsets:

    B = _TwoInts

    def test_json_deserialize_with_an_iterator_subset(self):
        assert self.B.param.deserialize_parameters('{"x": 1, "y": 2}', subset=iter(['x'])) == {'x': 1}

    def test_json_serialize_and_schema_with_an_iterator_subset(self):
        b = self.B(x=1, y=2)
        assert json.loads(b.param.serialize_parameters(subset=iter(['x']))) == {'x': 1}
        assert set(self.B.param.schema(subset=iter(['x']), properties_only=False)['properties']) == {'x'}

    def test_dict_mode_with_an_iterator_subset(self):
        b = self.B(x=1, y=2)
        assert b.param.to_dict(subset=iter(['x'])) == {'x': 1}
        assert self.B.param.from_dict({'x': 3}, subset=iter(['x'])).x == 3
        assert set(self.B.param.schema(mode='dict', subset=iter(['x']), properties_only=False)['properties']) == {'x'}


@needs_jsonschema
class TestRootSchemaRestrictions:

    def _classes(self):
        class Base(param.Parameterized):
            x = param.Integer(default=0)

        class Sub(Base):
            y = param.Integer(default=0)
            fn = param.Callable(default=None, allow_None=True)

        return Base, Sub, {'b': Base, 'c': Sub}

    def test_tagged_branches_honour_the_subset(self):
        Base, Sub, reg = self._classes()
        schema = Base.param.schema(mode='dict', subset=['x'], registry=reg, properties_only=False)
        validator = Draft202012Validator(schema)
        assert validator.is_valid({'type': 'c', 'x': 1})
        assert not validator.is_valid({'type': 'c', 'y': 1})
        with pytest.raises(param.ValidationError):
            Base.param.from_dict({'type': 'c', 'y': 1}, subset=['x'], registry=reg)

    @pytest.mark.parametrize('unknown', ['error', 'ignore'])
    def test_a_bogus_tag_is_rejected_by_schema_and_loader(self, unknown):
        Base, Sub, reg = self._classes()
        schema = Base.param.schema(mode='dict', registry=reg, unknown=unknown, subset=['x'], properties_only=False)
        assert not Draft202012Validator(schema).is_valid({'type': 'nope', 'x': 1})
        with pytest.raises(param.ValidationError):
            Base.param.from_dict({'type': 'nope', 'x': 1}, registry=reg, unknown=unknown, subset=['x'])
        assert Draft202012Validator(schema).is_valid({'x': 1})


@needs_jsonschema
class TestOpenSelectorContainerSchema:

    class _Open(param.Parameterized):
        choice = param.Selector(default='a', objects=['a'], check_on_set=False)
        opts = param.ListSelector(default=['a'], objects=['a'], check_on_set=False)

    def test_containers_are_rejected_and_primitives_accepted(self):
        validator = Draft202012Validator(self._Open.param.schema(mode='dict', properties_only=False))
        assert not validator.is_valid({'choice': {}})
        assert not validator.is_valid({'choice': ['x']})
        assert not validator.is_valid({'opts': [{}]})
        assert validator.is_valid({'choice': 'new', 'opts': ['new', 1, True]})
        for bad in ({'choice': {}}, {'opts': [{}]}):
            with pytest.raises(param.ValidationError):
                self._Open.param.from_dict(bad)


class TestRegisteredInputLimits:

    def test_deeply_nested_registered_input_is_a_validation_error(self):
        class Node(param.Parameterized):
            child = param.ClassSelector(class_=param.Parameterized, default=None, allow_None=True)

        data: dict = {}
        for _ in range(205):
            data = {'type': 'n', 'child': data}
        with pytest.raises(param.ValidationError, match='nested more than'):
            Node.param.from_dict(data, registry={'n': Node})

    def test_aliases_of_an_invalid_item_stop_at_the_budget(self, monkeypatch):
        from param import serializer

        class Node(param.Parameterized):
            pass

        class Root(param.Parameterized):
            items = param.List(default=[], item_type=Node)

        monkeypatch.setattr(serializer, '_MAX_NODES', 5)
        bad = {'type': 'missing'}
        with pytest.raises(param.ValidationError) as excinfo:
            Root.param.from_dict({'items': [bad] * 20}, registry={'n': Node})
        assert len(excinfo.value.errors) <= 6
        assert any('more than 5 values' in e['reason'] for e in excinfo.value.errors)


class TestIncludeAutoName:

    class Inner(param.Parameterized):
        """Nested class with an auto-generated instance name."""

        x = param.Integer(default=1)

    def test_auto_names_are_omitted_by_default(self):
        obj = self.Inner()
        assert 'name' not in obj.param.to_dict()
        assert 'name' not in json.loads(obj.param.serialize_parameters())

    def test_include_auto_name(self):
        Inner = self.Inner

        class Outer(param.Parameterized):
            child = param.ClassSelector(class_=Inner)

        obj = Outer(child=Inner())
        data = obj.param.to_dict(registry={'inner': Inner}, include_auto_name=True)
        assert data['name'] == obj.name
        assert data['child']['name'] == obj.child.name
        restored = Outer.param.from_dict(data, registry={'inner': Inner})
        assert (restored.name, restored.child.name) == (obj.name, obj.child.name)

    def test_include_auto_name_in_json_mode(self):
        obj = self.Inner()
        data = obj.param.serialize_parameters(include_auto_name=True)
        assert json.loads(data)['name'] == obj.name


def test_registry_built_from_descendents():
    class Shape(param.Parameterized):
        pass

    class Circle(Shape):
        radius = param.Number(default=1.0)

    class Canvas(param.Parameterized):
        shape = param.ClassSelector(class_=Shape)

    registry = {cls.__name__: cls for cls in param.descendents(Shape, concrete=True)}
    data = Canvas(shape=Circle(radius=2.0)).param.to_dict(registry=registry)
    assert data['shape']['type'] == 'Circle'
    assert Canvas.param.from_dict(data, registry=registry).shape.radius == 2.0
