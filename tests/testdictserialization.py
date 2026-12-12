"""Tests for safe dict-native (de)serialization, Parameter traits, and Draft 2020-12 schemas."""
from __future__ import annotations

import datetime as dt
import tempfile
from pathlib import Path

import param
import pytest

from param.serializer import (
    DRAFT_2020_12_SCHEMA,
    REDACTED,
    UnsafeserializableException,
)

try:
    import jsonschema
    from jsonschema import Draft202012Validator
except ModuleNotFoundError:
    jsonschema = None
    Draft202012Validator = None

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

        schema = Node.param.schema(safe=True)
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

        schema = Auth.param.schema(safe=True)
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
            ChartConfig.param.schema(safe=True)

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
                WithDF.param.schema(safe=True)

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
            WithDFL.param.schema(safe=True)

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
            cls.param.schema(safe=True)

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
        schema = FullPrimitives.param.schema(safe=True)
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

        # Date accepts both forms since a dt.date value serializes as YYYY-MM-DD
        assert props['created']['anyOf'] == [
            {'type': 'string', 'format': 'date-time'},
            {'type': 'string', 'format': 'date'},
        ]
        assert props['day']['format'] == 'date'

    def test_model_required_and_secret_in_schema(self):
        schema = StrictModel.param.schema(safe=True)
        assert schema['required'] == ['host']
        assert 'runtime_cache' not in schema['properties']
        assert schema['properties']['api_key']['writeOnly'] is True
        assert 'default' not in schema['properties']['api_key']
        assert 'default' not in schema['properties']['host']
        assert schema['properties']['port']['default'] == 8080

    @needs_jsonschema
    def test_validates_against_draft_2020_12_metaschema_and_instances(self):
        schema = FullPrimitives.param.schema(safe=True)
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
        schema = ChartConfig.param.schema(safe=True, registry=registry)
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
        tree_schema = TreeNode.param.schema(safe=True, registry=tree_reg)
        Draft202012Validator.check_schema(tree_schema)
        assert '$defs' in tree_schema
        tree_validator = Draft202012Validator(tree_schema)
        tree = TreeNode(label='root', children=[TreeNode(label='leaf')])
        tree_validator.validate(tree.param.to_dict(registry=tree_reg))

    def test_legacy_json_schema_and_serializer_unchanged(self):
        # Default schema() still returns legacy flat mapping
        legacy = FullPrimitives.param.schema(subset=['count'])
        assert list(legacy.keys()) == ['count']
        assert '$schema' not in legacy
        assert legacy['count']['type'] == 'integer'

        # Explicit mode='json' with safe=True still returns legacy flat mapping
        legacy_safe = FullPrimitives.param.schema(safe=True, subset=['count'], mode='json')
        assert list(legacy_safe.keys()) == ['count']
        assert '$schema' not in legacy_safe
        assert 'default' not in legacy_safe['count']

        # mode='dict' defaults to safe=True
        dict_schema = FullPrimitives.param.schema(mode='dict', subset=['count'])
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
        assert '"cache": 2' in C().param.serialize_parameters(subset=['cache'])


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
            H.param.schema(safe=True, registry={'n': N})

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

        schema = D.param.schema(safe=True)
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
        assert Holder.param.schema(safe=False, mode='dict')['properties']['child']['anyOf'] == [
            {'type': 'object'}, {'type': 'null'}
        ]

    @needs_pandas
    def test_unsafe_dataframe_uses_legacy_deserialize(self):
        class Frame(param.Parameterized):
            df = param.DataFrame(default=None, allow_None=True)

        f = Frame(df=pd.DataFrame({'a': [1, 2]}))
        data = f.param.to_dict(safe=False)
        restored = Frame.param.from_dict(data, safe=False)
        assert list(restored.df['a']) == [1, 2]
