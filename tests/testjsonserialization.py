"""Testing JSON serialization of parameters and the corresponding schemas."""
import datetime
import json
import unittest

from unittest import SkipTest, skipIf

import param
import pytest

from param.serializer import JSONSerialization, UnsafeserializableException

try:
    from jsonschema import validate, ValidationError
except ModuleNotFoundError:
    import os
    if os.getenv('PARAM_TEST_JSONSCHEMA','0') == '1':
        raise ImportError("PARAM_TEST_JSONSCHEMA=1 but jsonschema not available.")
    validate = None

now = datetime.datetime.now()
after_now = now + datetime.timedelta(days=1)

try:
    import numpy as np
    ndarray = np.array([[1,2,3],[4,5,6]])
    npdt1 = np.datetime64(now)
    npdt2 = np.datetime64(after_now)
except ModuleNotFoundError:
    np, ndarray, npdt1, npdt2 = None, None, None, None

np_skip = skipIf(np is None, "NumPy is not available")

# The legacy schema (mode='json') is deprecated; test_legacy_schema_is_deprecated checks the warning.
pytestmark = pytest.mark.filterwarnings("ignore:The legacy JSON schema:DeprecationWarning")

try:
    import pandas as pd
    df1 = pd.DataFrame({'A':[1,2,3], 'B':[1.1,2.2,3.3]})
    df2 = pd.DataFrame({'A':[1.1,2.2,3.3], 'B':[1.1,2.2,3.3]})
    pdts1 = pd.Timestamp(now)
    pdts2 = pd.Timestamp(after_now)
except ModuleNotFoundError:
    pd, df1, df2, pdts1, pdts2 = None, None, None, None, None

pd_skip = skipIf(pd is None, "pandas is not available")

simple_list = [1]

class TestSet(param.Parameterized):

    __test__ = False

    numpy_params = ['r','y']
    pandas_params = ['s','t','u','z']
    conditionally_unsafe = ['f', 'o']

    a = param.Integer(default=5, doc='Example doc', bounds=(2,30), inclusive_bounds=(True, False))
    b = param.Number(default=4.3, allow_None=True)
    c = param.String(default='foo')
    d = param.Boolean(default=False)
    e = param.List([1,2,3], item_type=int)
    f = param.List([1,2,3])
    g = param.Date(default=datetime.datetime.now())
    g2 = None if np is None else param.Date(default=npdt1)
    g3 = None if pd is None else param.Date(default=pdts1)
    h = param.Tuple(default=(1,2,3), length=3)
    i = param.NumericTuple(default=(1,2,3,4))
    j = param.XYCoordinates(default=(32.1, 51.5))
    k = param.Integer(default=1)
    l = param.Range(default=(1.1,2.3), bounds=(1,3))
    m = param.String(default='baz', allow_None=True)
    n = param.ObjectSelector(default=3, objects=[3,'foo'], allow_None=False)
    o = param.ObjectSelector(default=simple_list, objects=[simple_list], allow_None=False)
    p = param.ListSelector(default=[1,4,5], objects=[1,2,3,4,5,6])
    q = param.CalendarDate(default=datetime.date.today())
    r = None if np is None else param.Array(default=ndarray)
    s = None if pd is None else param.DataFrame(default=df1, columns=2)
    t = None if pd is None else param.DataFrame(default=pd.DataFrame(
        {'A':[1,2,3], 'B':[1.1,2.2,3.3]}), columns=(1,4), rows=(2,5))
    u = None if pd is None else param.DataFrame(default=df2, columns=['A', 'B'])
    v = param.Dict({'1':2})
    w = param.Date(default=None, allow_None=True)
    x = param.CalendarDate(default=None, allow_None=True)
    y = None if np is None else param.Array(default=None)
    z = None if pd is None else param.DataFrame(default=None, allow_None=True)
    aa = param.Tuple(default=None, allow_None=True, length=1)
    ab = param.CalendarDateRange(default=(
        datetime.date(2020, 1, 1),
        datetime.date(2021, 1, 1)
    ))
    ac = param.DateRange(default=(
        datetime.date(2020, 1, 1),
        datetime.date(2021, 1, 1)
    ))
    ad = param.DateRange(default=(
        datetime.datetime(2020, 1, 1, 1, 1, 1, 1),
        datetime.datetime(2021, 1, 1, 1, 1, 1, 1)
    ))
    ae = None if np is None else param.DateRange(default=(npdt1, npdt2))
    af = None if pd is None else param.DateRange(default=(pdts1, pdts2))


test = TestSet(a=29)


class TestSerialization(unittest.TestCase):
    """Base class for testing serialization of Parameter values."""

    mode = None

    __test__ = False

    def _test_serialize(self, obj, pname):
        serialized = obj.param.serialize_value(pname, mode=self.mode)
        deserialized = obj.param.deserialize_value(pname, serialized, mode=self.mode)
        self.assertEqual(deserialized, getattr(obj, pname))

    def test_serialize_integer_class(self):
        self._test_serialize(TestSet, 'a')

    def test_serialize_integer_instance(self):
        self._test_serialize(test, 'a')

    def test_serialize_number_class(self):
        self._test_serialize(TestSet, 'b')

    def test_serialize_number_instance(self):
        self._test_serialize(test, 'b')

    def test_serialize_string_class(self):
        self._test_serialize(TestSet, 'c')

    def test_serialize_string_instance(self):
        self._test_serialize(test, 'c')

    def test_serialize_boolean_class(self):
        self._test_serialize(TestSet, 'd')

    def test_serialize_boolean_instance(self):
        self._test_serialize(test, 'd')

    def test_serialize_list_class(self):
        self._test_serialize(TestSet, 'e')

    def test_serialize_list_instance(self):
        self._test_serialize(test, 'e')

    def test_serialize_date_class(self):
        self._test_serialize(TestSet, 'g')

    def test_serialize_date_instance(self):
        self._test_serialize(test, 'g')

    @np_skip
    def test_serialize_date_numpy_class(self):
        self._test_serialize(TestSet, 'g2')

    @np_skip
    def test_serialize_date_numpy_instance(self):
        self._test_serialize(test, 'g2')

    @pd_skip
    def test_serialize_date_pandas_class(self):
        self._test_serialize(TestSet, 'g3')

    @pd_skip
    def test_serialize_date_pandas_instance(self):
        self._test_serialize(test, 'g3')

    def test_serialize_tuple_class(self):
        self._test_serialize(TestSet, 'h')

    def test_serialize_tuple_instance(self):
        self._test_serialize(test, 'h')

    def test_serialize_calendar_date_class(self):
        self._test_serialize(TestSet, 'q')

    def test_serialize_calendar_date_instance(self):
        self._test_serialize(test, 'q')

    @np_skip
    def test_serialize_array_class(self):
        serialized = TestSet.param.serialize_value('r', mode=self.mode)
        deserialized = TestSet.param.deserialize_value('r', serialized, mode=self.mode)
        self.assertTrue(np.array_equal(deserialized, getattr(TestSet, 'r')))

    @np_skip
    def test_serialize_array_instance(self):
        serialized = test.param.serialize_value('r', mode=self.mode)
        deserialized = test.param.deserialize_value('r', serialized, mode=self.mode)
        self.assertTrue(np.array_equal(deserialized, getattr(test, 'r')))

    @pd_skip
    def test_serialize_dataframe_class(self):
        serialized = TestSet.param.serialize_value('s', mode=self.mode)
        deserialized = TestSet.param.deserialize_value('s', serialized, mode=self.mode)
        self.assertTrue(getattr(TestSet, 's').equals(deserialized))

    @pd_skip
    def test_serialize_dataframe_instance(self):
        serialized = test.param.serialize_value('s', mode=self.mode)
        deserialized = test.param.deserialize_value('s', serialized, mode=self.mode)
        self.assertTrue(getattr(test, 's').equals(deserialized))

    def test_serialize_dict_class(self):
        self._test_serialize(TestSet, 'v')

    def test_serialize_dict_instance(self):
        self._test_serialize(test, 'v')

    def test_instance_serialization(self):
        parameters = [p for p in test.param if p not in test.numpy_params + test.pandas_params]
        serialized = test.param.serialize_parameters(subset=parameters, mode=self.mode)
        deserialized = TestSet.param.deserialize_parameters(serialized, mode=self.mode)
        # The auto-generated name is not configuration, so it is not serialized.
        self.assertNotIn('name', deserialized)
        for pname in parameters:
            if pname != 'name':
                self.assertEqual(deserialized[pname], getattr(test, pname))

    def test_explicit_name_round_trips(self):
        named = TestSet(name='custom')
        serialized = named.param.serialize_parameters(subset=['name', 'a'], mode=self.mode)
        deserialized = TestSet.param.deserialize_parameters(serialized, mode=self.mode)
        self.assertEqual(deserialized, {'name': 'custom', 'a': 5})

    @np_skip
    def test_numpy_instance_serialization(self):
        serialized = test.param.serialize_parameters(subset=test.numpy_params, mode=self.mode)
        deserialized = TestSet.param.deserialize_parameters(serialized, mode=self.mode)
        for pname in test.numpy_params:
            self.assertTrue(np.array_equal(deserialized[pname], getattr(test, pname)))

    @pd_skip
    def test_pandas_instance_serialization(self):
        serialized = test.param.serialize_parameters(subset=test.pandas_params, mode=self.mode)
        deserialized = TestSet.param.deserialize_parameters(serialized, mode=self.mode)
        for pname in test.pandas_params:
            if getattr(test, pname) is None:
                self.assertTrue(deserialized[pname] is None)
            else:
                self.assertTrue(getattr(test, pname).equals(deserialized[pname]))

    def test_serialize_calendar_date_range_class(self):
        self._test_serialize(TestSet, 'ab')

    def test_serialize_calendar_date_range_instance(self):
        self._test_serialize(test, 'ab')

    def test_serialize_date_range_class(self):
        self._test_serialize(TestSet, 'ac')

    def test_serialize_date_range_instance(self):
        self._test_serialize(test, 'ac')

    def test_serialize_datetime_range_class(self):
        self._test_serialize(TestSet, 'ad')

    def test_serialize_datetime_range_instance(self):
        self._test_serialize(test, 'ad')

    @np_skip
    def test_serialize_datetime_range_numpy_class(self):
        self._test_serialize(TestSet, 'ae')

    @np_skip
    def test_serialize_datetime_range_numpy_instance(self):
        self._test_serialize(test, 'ae')

    @pd_skip
    def test_serialize_datetime_range_pandas_class(self):
        self._test_serialize(TestSet, 'af')

    @pd_skip
    def test_serialize_datetime_range_pandas_instance(self):
        self._test_serialize(test, 'af')


class TestJSONSerialization(TestSerialization):

    mode = 'json'

    __test__ = True


class TestJSONSchema(unittest.TestCase):

    def test_serialize_integer_schema_class(self):
        if validate is None:
            raise SkipTest('jsonschema needed for schema validation testing')
        param_schema = TestSet.param.schema(safe=True, subset=['a'], mode='json')
        schema = {"type" : "object", "properties" : param_schema}
        serialized = json.loads(TestSet.param.serialize_parameters(subset=['a']))
        self.assertEqual({'a':
                          {'type': 'integer', 'minimum': 2, 'exclusiveMaximum': 30,
                           'description': 'Example doc', 'title': 'A'}},
                         param_schema)
        validate(instance=serialized, schema=schema)

    def test_serialize_integer_schema_class_invalid(self):
        if validate is None:
            raise SkipTest('jsonschema needed for schema validation testing')
        param_schema = TestSet.param.schema(safe=True, subset=['a'], mode='json')
        schema = {"type" : "object", "properties" : param_schema}
        self.assertEqual({'a':
                          {'type': 'integer', 'minimum': 2, 'exclusiveMaximum': 30,
                           'description': 'Example doc', 'title': 'A'}},
                         param_schema)

        exception = "1 is not of type 'object'"
        with self.assertRaisesRegex(ValidationError, exception):
            validate(instance=1, schema=schema)

    def test_serialize_integer_schema_instance(self):
        if validate is None:
            raise SkipTest('jsonschema needed for schema validation testing')
        param_schema = test.param.schema(safe=True, subset=['a'], mode='json')
        schema = {"type" : "object", "properties" : param_schema}
        serialized = json.loads(test.param.serialize_parameters(subset=['a']))
        self.assertEqual({'a':
                          {'type': 'integer', 'minimum': 2, 'exclusiveMaximum': 30,
                           'description': 'Example doc', 'title': 'A'}},
                         param_schema)
        validate(instance=serialized, schema=schema)

    @np_skip
    def test_numpy_schemas_always_unsafe(self):
        for param_name in test.numpy_params:
            with self.assertRaisesRegex(param.serializer.UnsafeserializableException,''):
                test.param.schema(safe=True, subset=[param_name], mode='json')

    @pd_skip
    def test_pandas_schemas_always_unsafe(self):
        for param_name in test.pandas_params:
            with self.assertRaisesRegex(param.serializer.UnsafeserializableException,''):
                test.param.schema(safe=True, subset=[param_name], mode='json')

    def test_class_instance_schemas_match_and_validate_unsafe(self):
        if validate is None:
            raise SkipTest('jsonschema needed for schema validation testing')

        for param_name in list(test.param):
            class_schema = TestSet.param.schema(safe=False, subset=[param_name], mode='json')
            instance_schema = test.param.schema(safe=False, subset=[param_name], mode='json')
            self.assertEqual(class_schema, instance_schema)

            instance_serialization_val = test.param.serialize_parameters(subset=[param_name])
            validate(instance=instance_serialization_val, schema=class_schema)

            class_serialization_val = TestSet.param.serialize_parameters(subset=[param_name])
            validate(instance=class_serialization_val, schema=class_schema)

    def test_conditionally_unsafe(self):
        for param_name in test.conditionally_unsafe:
            with self.assertRaisesRegex(param.serializer.UnsafeserializableException,''):
                test.param.schema(safe=True, subset=[param_name], mode='json')

    def test_open_non_secret_selector_keeps_enum_in_legacy_json_schema(self):
        class OpenSelectors(param.Parameterized):
            sel = param.Selector(default='a', objects=['a', 'b'], check_on_set=False)
            obj_sel = param.ObjectSelector(default='a', objects=['a', 'b'], check_on_set=False)
            list_sel = param.ListSelector(default=['x'], objects=['x', 'y'], check_on_set=False)

        for schema in (
            OpenSelectors.param.schema(),
            OpenSelectors.param.schema(safe=True, mode='json'),
        ):
            self.assertEqual(schema['sel']['enum'], ['a', 'b'])
            self.assertEqual(schema['obj_sel']['enum'], ['a', 'b'])
            self.assertEqual(schema['list_sel']['items'], {'enum': ['x', 'y']})


# JSON values go through the dict serialization core with safe=False.

def _all_types(path, folder):
    class AllTypes(param.Parameterized):
        boolean = param.Boolean(default=True)
        bytes_ = param.Bytes(default=None, allow_None=True)
        calendardate = param.CalendarDate(default=datetime.date(2020, 1, 2))
        calendardaterange = param.CalendarDateRange(
            default=(datetime.date(2020, 1, 2), datetime.date(2020, 2, 3)))
        classselector = param.ClassSelector(default=3, class_=int)
        color = param.Color(default='#ff0000')
        date = param.Date(default=datetime.datetime(2020, 1, 2, 3, 4, 5, 6))
        daterange = param.DateRange(
            default=(datetime.datetime(2020, 1, 2, 3), datetime.datetime(2020, 2, 3, 4)))
        dict_ = param.Dict(default={'a': [1, 2], 'b': {'c': None}})
        dynamic = param.Dynamic(default=5)
        event = param.Event()
        filename = param.Filename(default=path)
        foldername = param.Foldername(default=folder)
        hooklist = param.HookList(default=[])
        integer = param.Integer(default=3, bounds=(0, 10))
        list_ = param.List(default=[1, 'a', None])
        listselector = param.ListSelector(default=[1, 3], objects=[1, 2, 3])
        magnitude = param.Magnitude(default=0.5)
        number = param.Number(default=1.5)
        numerictuple = param.NumericTuple(default=(1, 2.5))
        objectselector = param.ObjectSelector(default='a', objects=['a', 'b'])
        parameter = param.Parameter(default=[1, {'a': 2}])
        path_ = param.Path(default=path)
        range_ = param.Range(default=(1, 2))
        selector = param.Selector(default=2, objects=[1, 2])
        string = param.String(default='s', allow_None=True)
        tuple_ = param.Tuple(default=(1, 'a'))
        xycoordinates = param.XYCoordinates(default=(1.0, 2.0))
        none_date = param.Date(default=None, allow_None=True)

    return AllTypes


def test_json_round_trip_every_parameter_type(tmp_path):
    path = tmp_path / 'a.txt'
    path.write_text('')
    AllTypes = _all_types(str(path), str(tmp_path))
    # The wire format of every type, including the legacy date format.
    expected = {
        'boolean': True, 'bytes_': None, 'calendardate': '2020-01-02',
        'calendardaterange': ['2020-01-02', '2020-02-03'], 'classselector': 3, 'color': '#ff0000',
        'date': '2020-01-02T03:04:05.000006',
        'daterange': ['2020-01-02T03:00:00.000000', '2020-02-03T04:00:00.000000'],
        'dict_': {'a': [1, 2], 'b': {'c': None}}, 'dynamic': 5, 'event': False,
        'filename': str(path), 'foldername': str(tmp_path), 'hooklist': [], 'integer': 3,
        'list_': [1, 'a', None], 'listselector': [1, 3], 'magnitude': 0.5, 'number': 1.5,
        'numerictuple': [1, 2.5], 'objectselector': 'a', 'parameter': [1, {'a': 2}],
        'path_': str(path), 'range_': [1, 2], 'selector': 2, 'string': 's', 'tuple_': [1, 'a'],
        'xycoordinates': [1.0, 2.0], 'none_date': None,
    }
    obj = AllTypes()
    serialized = obj.param.serialize_parameters()
    assert json.loads(serialized) == expected
    assert list(json.loads(serialized)) == list(expected)
    for name, value in expected.items():
        assert obj.param.serialize_value(name) == json.dumps(value)

    deserialized = AllTypes.param.deserialize_parameters(serialized)
    assert set(deserialized) == set(expected)
    for name in expected:
        assert deserialized[name] == getattr(obj, name), name
        assert AllTypes.param.deserialize_value(name, json.dumps(expected[name])) == getattr(obj, name), name

    named = AllTypes(name='explicit')
    assert json.loads(named.param.serialize_parameters())['name'] == 'explicit'


@pytest.mark.parametrize('ptype', [param.Path, param.Filename, param.Foldername])
def test_json_invalid_path_is_a_field_error(ptype):
    class P(param.Parameterized):
        target = ptype(default=None, allow_None=True)
        n = param.Integer(default=0)

    missing = json.dumps('/does/not/exist/anywhere')
    with pytest.raises(param.ValidationError) as excinfo:
        P.param.deserialize_parameters(f'{{"target": {missing}, "n": "x"}}')
    assert [e['loc'] for e in excinfo.value.errors] == [('target',), ('n',)]
    with pytest.raises(param.ValidationError) as excinfo:
        P.param.deserialize_value('target', missing)
    assert excinfo.value.errors[0]['loc'] == ('target',)


def test_json_deserialize_aggregates_errors_and_applies_nothing():
    class P(param.Parameterized):
        a = param.Integer(default=1, bounds=(0, 10))
        b = param.String(default='x')
        c = param.Number(default=0.5)

    p = P()
    with pytest.raises(param.ValidationError) as excinfo:
        p.param.deserialize_parameters('{"a": 20, "b": 3, "c": 1.0}')
    assert isinstance(excinfo.value, ValueError)
    assert sorted(e['loc'] for e in excinfo.value.errors) == [('a',), ('b',)]
    assert (p.a, p.b, p.c) == (1, 'x', 0.5)


def test_json_deserialize_skips_keys_outside_subset():
    class P(param.Parameterized):
        a = param.Integer(default=1)
        b = param.Integer(default=2)

    assert P.param.deserialize_parameters('{"a": 3, "b": "not an int"}', subset=['a']) == {'a': 3}


def test_legacy_schema_is_deprecated():
    with pytest.warns(param._utils.ParamDeprecationWarning, match=r"schema\(mode='dict'\)"):
        legacy = TestSet.param.schema(subset=['a'])
    with pytest.warns(param._utils.ParamDeprecationWarning):
        assert TestSet.param.schema(safe=True, subset=['a'], mode='json') == legacy
    assert legacy == {'a': {
        'type': 'integer', 'minimum': 2, 'exclusiveMaximum': 30, 'description': 'Example doc', 'title': 'A',
    }}
    # The per-parameter schema hook used by extensions is not deprecated.
    assert JSONSerialization.param_schema('String', param.String()) == {'type': 'string'}
    assert 'properties' in TestSet.param.schema(subset=['a'], mode='dict')


@np_skip
@pd_skip
def test_dataframe_and_array_dict_schema_match_their_wire_format():
    class P(param.Parameterized):
        array = param.Array(default=np.array([[1, 2], [3, 4]]))
        frame = param.DataFrame(default=pd.DataFrame({'a': [1, 2], 'b': ['x', 'y']}), rows=(1, 5))
        cols = param.DataFrame(default=pd.DataFrame({'a': [1], 'b': [2]}), columns=2, allow_None=True)
        named = param.DataFrame(default=pd.DataFrame({'a': [1], 'b': [2]}), columns=['a', 'b'])

    props = P.param.schema(mode='dict', safe=False)['properties']
    assert props['array']['type'] == 'array'
    assert {k: v for k, v in props['frame'].items() if k not in ('default', 'title')} == {
        'type': 'array', 'items': {'type': 'object'}, 'minItems': 1, 'maxItems': 5,
    }
    assert props['cols']['anyOf'][0]['items'] == {'type': 'object', 'minProperties': 2, 'maxProperties': 2}
    assert props['named']['items'] == {
        'type': 'object', 'properties': {'a': {}, 'b': {}}, 'required': ['a', 'b'],
        'additionalProperties': False,
    }
    if validate is not None:
        schema = P.param.schema(mode='dict', safe=False)
        validate(instance=P().param.to_dict(safe=False), schema=schema)
    with pytest.raises(UnsafeserializableException):
        P.param.schema(mode='dict', subset=['array'])
    with pytest.raises(UnsafeserializableException):
        P.param.schema(mode='dict', subset=['frame'])


def test_custom_schema_hook_on_a_mapped_subclass(monkeypatch):
    class Percent(param.Number):
        pass

    def percent_schema(cls, p, safe=False):
        return {'type': 'number', 'minimum': 0, 'maximum': 100, 'format': 'percent'}

    monkeypatch.setattr(JSONSerialization, 'percent_schema', classmethod(percent_schema), raising=False)

    class P(param.Parameterized):
        share = Percent(default=5)
        plain = param.Number(default=5)

    legacy = P.param.schema(subset=['share'])['share']
    dict_schema = P.param.schema(mode='dict', safe=False)['properties']
    assert legacy['format'] == dict_schema['share']['format'] == 'percent'
    assert 'format' not in dict_schema['plain']
