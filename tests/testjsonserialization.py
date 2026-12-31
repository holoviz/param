"""Testing JSON serialization of parameters and the corresponding schemas."""
import datetime
import json
import re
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
    conditionally_unsafe = ['o']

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

    a_schema = {
        'type': 'integer', 'minimum': 2, 'exclusiveMaximum': 30, 'title': 'A', 'description': 'Example doc',
    }

    def test_serialize_integer_schema_class(self):
        if validate is None:
            raise SkipTest('jsonschema needed for schema validation testing')
        schema = TestSet.param.schema(safe=True, subset=['a'], mode='json', properties_only=False)
        self.assertEqual(schema['$schema'], 'https://json-schema.org/draft/2020-12/schema')
        self.assertEqual(schema['properties'], {'a': {**self.a_schema, 'default': 5}})
        serialized = json.loads(TestSet.param.serialize_parameters(subset=['a']))
        validate(instance=serialized, schema=schema)

    def test_serialize_integer_schema_class_invalid(self):
        if validate is None:
            raise SkipTest('jsonschema needed for schema validation testing')
        schema = TestSet.param.schema(safe=True, subset=['a'], mode='json', properties_only=False)
        with self.assertRaisesRegex(ValidationError, "1 is not of type 'object'"):
            validate(instance=1, schema=schema)
        with self.assertRaisesRegex(ValidationError, "30 is greater than or equal to the maximum of 30"):
            validate(instance={'a': 30}, schema=schema)

    def test_serialize_integer_schema_instance(self):
        if validate is None:
            raise SkipTest('jsonschema needed for schema validation testing')
        schema = test.param.schema(safe=True, subset=['a'], mode='json', properties_only=False)
        self.assertEqual(schema['properties'], {'a': {**self.a_schema, 'default': 5}})
        serialized = json.loads(test.param.serialize_parameters(subset=['a']))
        self.assertEqual(serialized, {'a': 29})
        validate(instance=serialized, schema=schema)

    @np_skip
    def test_numpy_schemas_always_unsafe(self):
        for param_name in test.numpy_params:
            with self.assertRaisesRegex(param.serializer.UnsafeserializableException,''):
                test.param.schema(safe=True, subset=[param_name], mode='json', properties_only=False)

    @pd_skip
    def test_pandas_schemas_always_unsafe(self):
        for param_name in test.pandas_params:
            with self.assertRaisesRegex(param.serializer.UnsafeserializableException,''):
                test.param.schema(safe=True, subset=[param_name], mode='json', properties_only=False)

    def test_class_instance_schemas_match_and_validate_unsafe(self):
        if validate is None:
            raise SkipTest('jsonschema needed for schema validation testing')

        for param_name in list(test.param):
            if param_name == 'name':
                continue
            class_schema = TestSet.param.schema(safe=False, subset=[param_name], mode='json', properties_only=False)
            instance_schema = test.param.schema(safe=False, subset=[param_name], mode='json', properties_only=False)
            self.assertEqual(class_schema['properties'], instance_schema['properties'])

            instance_serialization_val = json.loads(test.param.serialize_parameters(subset=[param_name]))
            validate(instance=instance_serialization_val, schema=class_schema)

            class_serialization_val = json.loads(TestSet.param.serialize_parameters(subset=[param_name]))
            validate(instance=class_serialization_val, schema=class_schema)

    def test_conditionally_unsafe(self):
        for param_name in test.conditionally_unsafe:
            with self.assertRaisesRegex(param.serializer.UnsafeserializableException,''):
                test.param.schema(safe=True, subset=[param_name], mode='json', properties_only=False)

    @np_skip
    def test_numpy_integer_serialization(self):
        class P(param.Parameterized):
            count = param.Integer()
            ratio = param.Number()
            span = param.Range()
            pair = param.NumericTuple(default=(0, 0))
            items = param.List()

        p = P(
            count=np.int64(3),
            ratio=np.int32(5),
            span=(np.int64(1), np.int64(4)),
            pair=(np.int16(2), np.uint8(7)),
            items=[np.int64(8), np.int32(9)],
        )
        serialized = p.param.serialize_parameters(
            subset=['count', 'ratio', 'span', 'pair', 'items']
        )
        self.assertEqual(
            json.loads(serialized),
            {
                'count': 3,
                'ratio': 5,
                'span': [1, 4],
                'pair': [2, 7],
                'items': [8, 9],
            },
        )
        self.assertEqual(p.param.serialize_value('count'), '3')
        self.assertEqual(param.Number.serialize(np.int64(3)), 3)
        self.assertIs(type(param.Number.serialize(np.int64(3))), int)

    @np_skip
    def test_numpy_timedelta64_not_serialized_as_int(self):
        duration = np.timedelta64(7, 'ns')
        self.assertIs(param.Number.serialize(duration), duration)
        with self.assertRaises(TypeError):
            param.serializer.JSONSerialization._json_default(duration)

    def test_open_selectors_accept_any_scalar(self):
        class OpenSelectors(param.Parameterized):
            sel = param.Selector(default='a', objects=['a', 'b'], check_on_set=False)
            obj_sel = param.ObjectSelector(default='a', objects=['a', 'b'], check_on_set=False)
            list_sel = param.ListSelector(default=['x'], objects=['x', 'y'], check_on_set=False)

        schema = OpenSelectors.param.schema(properties_only=False)
        self.assertEqual(schema, OpenSelectors.param.schema(safe=True, mode='json', properties_only=False))
        props = schema['properties']
        for name in ('sel', 'obj_sel'):
            self.assertNotIn('enum', props[name])
            self.assertEqual(props[name]['anyOf'][0], {'type': 'boolean'})
        self.assertNotIn('enum', props['list_sel']['items'])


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


def test_schema_is_the_draft_2020_12_document():
    schema = TestSet.param.schema(subset=['a'], properties_only=False)
    assert schema == TestSet.param.schema(safe=True, subset=['a'], mode='json', properties_only=False)
    assert schema == TestSet.param.schema(subset=['a'], mode='dict', properties_only=False)
    assert schema['type'] == 'object'
    assert schema['properties']['a'] == {
        'type': 'integer', 'minimum': 2, 'exclusiveMaximum': 30, 'title': 'A',
        'description': 'Example doc', 'default': 5,
    }
    assert TestSet.param.a.schema() == schema['properties']['a']


def test_param_schema_of_a_custom_parameter_type():
    # A Parameter subclass may reuse the schema of another type by name.
    class Multiline(param.String):
        def schema(self, safe=False, subset=None, mode='json'):
            return self._serializers[mode].param_schema('String', self, safe=safe, subset=subset)

    class P(param.Parameterized):
        text = Multiline(default='a', regex='^[a-z]*$', doc='Some text')

    assert P.param.text.schema() == {
        'type': 'string', 'pattern': '^[a-z]*$', 'title': 'Text', 'description': 'Some text', 'default': 'a',
    }
    assert JSONSerialization.param_schema('String', param.String(allow_None=True)) == {
        'anyOf': [{'type': 'string'}, {'type': 'null'}], 'default': '',
    }


def test_custom_parameter_schema_follows_its_param_base_type():
    class Percent(param.Number):
        pass

    class Opaque(param.Parameter):
        pass

    class P(param.Parameterized):
        share = Percent(default=5, bounds=(0, 100))
        blob = Opaque(default=object())

    props = P.param.schema(properties_only=False)['properties']
    assert props['share'] == {'type': 'number', 'minimum': 0, 'maximum': 100, 'title': 'Share', 'default': 5}
    # Any JSON value, and a default JSON cannot encode is left out.
    assert props['blob'] == {'title': 'Blob'}
    with pytest.raises(UnsafeserializableException):
        P.param.schema(safe=True, properties_only=False)


def test_json_schema_describes_unregistered_nested_objects():
    class Child(param.Parameterized):
        x = param.Integer(default=1, bounds=(0, 5))

    class P(param.Parameterized):
        child = param.ClassSelector(class_=Child, default=Child(x=2))
        items = param.List(item_type=Child, default=[Child(x=3)])
        anything = param.ClassSelector(class_=param.Parameterized, default=None, allow_None=True)

    document = P.param.schema(properties_only=False)
    props = document['properties']
    # Child is used by two parameters, so it is defined once in $defs.
    child = _resolve(document, props['child'])
    assert child['properties']['x'] == {
        'type': 'integer', 'minimum': 0, 'maximum': 5, 'title': 'X', 'default': 1,
    }
    assert props['child']['default'] == {'x': 2}
    assert _resolve(document, props['items']['items']) is child
    assert props['anything']['anyOf'][0] == {'type': 'object'}
    if validate is not None:
        validate(instance=json.loads(P().param.serialize_parameters()), schema=P.param.schema(properties_only=False))
        with pytest.raises(ValidationError):
            validate(instance={'child': {'x': 9}}, schema=P.param.schema(properties_only=False))
    with pytest.raises(UnsafeserializableException):
        P.param.schema(safe=True, properties_only=False)


def test_json_schema_validates_every_parameter_type(tmp_path):
    if validate is None:
        pytest.skip('jsonschema needed for schema validation testing')
    path = tmp_path / 'a.txt'
    path.write_text('')
    AllTypes = _all_types(str(path), str(tmp_path))
    schema = AllTypes.param.schema(properties_only=False)
    validate(instance=json.loads(AllTypes().param.serialize_parameters()), schema=schema)
    assert schema['properties']['date']['default'] == '2020-01-02T03:04:05.000006'


@np_skip
@pd_skip
def test_dataframe_and_array_dict_schema_match_their_wire_format():
    class P(param.Parameterized):
        array = param.Array(default=np.array([[1, 2], [3, 4]]))
        frame = param.DataFrame(default=pd.DataFrame({'a': [1, 2], 'b': ['x', 'y']}), rows=(1, 5))
        cols = param.DataFrame(default=pd.DataFrame({'a': [1], 'b': [2]}), columns=2, allow_None=True)
        named = param.DataFrame(default=pd.DataFrame({'a': [1], 'b': [2]}), columns=['a', 'b'])

    props = P.param.schema(mode='dict', safe=False, properties_only=False)['properties']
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
        schema = P.param.schema(mode='dict', safe=False, properties_only=False)
        validate(instance=P().param.to_dict(safe=False), schema=schema)
    with pytest.raises(UnsafeserializableException):
        P.param.schema(mode='dict', subset=['array'], properties_only=False)
    with pytest.raises(UnsafeserializableException):
        P.param.schema(mode='dict', subset=['frame'], properties_only=False)


class _A(param.Parameterized):
    x = param.Integer(default=1)


class _SubA(_A):
    pass


class _SubZ(_A):
    z = param.Integer(default=0)


class _B(param.Parameterized):
    y = param.Integer(default=0)


def _resolve(document, node):
    ref = node.get('$ref')
    if ref is None:
        return node
    return document['$defs'][ref.removeprefix('#/$defs/')]


class _Holder(param.Parameterized):
    child = param.ClassSelector(class_=_A, default=None)
    either = param.ClassSelector(class_=(_A, _B), default=None)
    rec = param.ClassSelector(class_=param.Parameterized, default=None)
    withdict = param.ClassSelector(class_=(_A, dict), default=None)
    items = param.List(default=[], item_type=_A)
    mixed_items = param.List(default=[], item_type=(_A, dict))


def test_nested_exact_declared_class_round_trips_in_json_mode():
    h = _Holder(child=_A(x=2), items=[_A(x=3)])
    out = _Holder.param.deserialize_parameters(h.param.serialize_parameters())
    assert type(out['child']) is _A and out['child'].x == 2
    assert [type(i) for i in out['items']] == [_A]


@pytest.mark.parametrize('kwargs', [
    {'child': _SubA(x=2)},
    {'child': _SubZ(x=2, z=5)},
    {'either': _A(x=2)},
    {'rec': _A(x=4)},
    {'withdict': _A(x=2)},
    {'mixed_items': [_A(x=3)]},
    {'items': [_SubA(x=2)]},
])
def test_nested_unresolvable_instance_is_refused_in_json_mode(kwargs):
    h = _Holder(**kwargs)
    with pytest.raises(param.serializer.UnserializableException):
        h.param.serialize_parameters()
    with pytest.raises(param.serializer.UnserializableException):
        h.param.to_dict(safe=False)


@pytest.mark.parametrize('registry', [{'a': _A}, {'b': _B}])
def test_nested_unregistered_subclass_is_refused_with_registry(registry):
    with pytest.raises(param.serializer.UnserializableException):
        _Holder(child=_SubA(x=2)).param.to_dict(safe=False, registry=registry)


def test_nested_schema_describes_only_a_single_declared_class():
    document = _Holder.param.schema(safe=False, properties_only=False)
    props = document['properties']
    assert props['either']['anyOf'][0] == {'type': 'object'}
    assert props['rec']['anyOf'][0] == {'type': 'object'}
    assert 'properties' in _resolve(document, props['child']['anyOf'][0])


class _PropsInner(param.Parameterized):
    x = param.Integer(1)


class _PropsOuter(param.Parameterized):
    n = param.Integer(0, bounds=(0, 10), doc="A number")
    child = param.ClassSelector(class_=_PropsInner, default=None)
    kids = param.List(item_type=_PropsInner)


@pytest.mark.parametrize('mode', ['json', 'dict'])
def test_schema_properties_only_matches_document_properties(mode):
    kwargs = {'mode': mode, 'safe': False}
    document = _PropsOuter.param.schema(properties_only=False, **kwargs)
    props = _PropsOuter.param.schema(**kwargs)
    assert props == _PropsOuter.param.schema(properties_only=True, **kwargs)
    assert list(props) == list(document['properties'])
    assert props['n'] == document['properties']['n']
    assert '$schema' not in props


def test_schema_properties_only_entries_are_standalone():
    props = _PropsOuter.param.schema(properties_only=True)
    for name, sub in props.items():
        refs = re.findall(r'"#/\$defs/([^"]+)"', json.dumps(sub))
        assert set(refs) <= set(sub.get('$defs', {})), name
    child = _resolve(props['child'], props['child']['anyOf'][0])
    assert child['properties']['x']['type'] == 'integer'
    kid = _resolve(props['kids'], props['kids']['items'])
    assert kid['properties']['x']['type'] == 'integer'


def test_schema_properties_only_subset_and_instance():
    obj = _PropsOuter(n=3)
    props = obj.param.schema(subset=['n'])
    assert props == {'n': obj.param.schema(subset=['n'], properties_only=False)['properties']['n']}


def test_schema_properties_only_keeps_recursive_reference():
    jsonschema = pytest.importorskip('jsonschema')

    class Rec(param.Parameterized):
        me = param.ClassSelector(class_=param.Parameterized, default=None)
    Rec.param.me.class_ = Rec
    me = Rec.param.schema()['me']
    inner = _resolve(me, me['anyOf'][0])
    assert inner['properties']['me']['anyOf'][0] == me['anyOf'][0]
    jsonschema.Draft202012Validator.check_schema(me)
    jsonschema.Draft202012Validator(me).validate({'me': {'me': None}})


def test_schema_size_is_linear_in_nesting_depth():
    prev = None
    sizes = {}
    for depth in range(13):
        attrs = {'v': param.Integer(depth)}
        if prev is not None:
            attrs['left'] = param.ClassSelector(class_=prev, default=None)
            attrs['right'] = param.ClassSelector(class_=prev, default=None)
        prev = type(f'_Chain{depth}', (param.Parameterized,), attrs)
        if depth in (6, 12):
            sizes[depth] = (
                len(json.dumps(prev.param.schema(properties_only=False))),
                len(json.dumps(prev.param.schema())),
            )
    # Doubling depth roughly doubles size; inlining copies would multiply it by ~64.
    assert sizes[12][0] < 4 * sizes[6][0]
    assert sizes[12][1] < 4 * sizes[6][1]


class _PropsReg(param.Parameterized):
    x = param.Integer(1)


class _PropsRegSub(_PropsReg):
    y = param.Integer(2)


def _props_cases():
    yield _PropsOuter, {}
    yield _PropsOuter, {'mode': 'dict', 'safe': False}
    yield _PropsReg, {'mode': 'dict', 'registry': {'a': _PropsReg, 'b': _PropsRegSub}}
    yield _PropsRegSub(), {'mode': 'dict', 'registry': {'a': _PropsReg, 'b': _PropsRegSub}}


@pytest.mark.parametrize('target, kwargs', list(_props_cases()))
def test_schema_properties_only_entries_are_valid_and_accept_serialized_values(target, kwargs):
    jsonschema = pytest.importorskip('jsonschema')
    props = target.param.schema(**kwargs)
    assert props
    obj = target() if isinstance(target, type) else target
    if kwargs.get('mode') == 'dict':
        data = obj.param.to_dict(safe=kwargs.get('safe', True), registry=kwargs.get('registry'))
    else:
        data = json.loads(obj.param.serialize_parameters())
    for name, sub in props.items():
        jsonschema.Draft202012Validator.check_schema(sub)
        if name in data:
            jsonschema.Draft202012Validator(sub).validate(data[name])


def test_schema_properties_only_registered_class_describes_its_own_form():
    reg = {'a': _PropsReg, 'b': _PropsRegSub}
    props = _PropsReg.param.schema(mode='dict', registry=reg)
    document = _PropsReg.param.schema(mode='dict', registry=reg, properties_only=False)
    own = next(b for b in document['anyOf'] if 'properties' in b)
    assert props == own['properties']
