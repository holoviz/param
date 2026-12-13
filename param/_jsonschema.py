"""
The mapping between Parameter types and settings and Draft 2020-12 JSON
Schema keywords, in both directions.

``parameter_schema`` turns a Parameter into the keywords describing its
values and ``parameter_from_schema`` turns such keywords back into a
Parameter class and its keyword arguments. Both are built from the same
per-keyword helpers so the two directions cannot drift apart. Secrets
map to ``writeOnly`` (and ``format: password`` on the way in).
"""
from __future__ import annotations

import copy
import datetime as dt
import functools
import math
import re
import typing as t

if t.TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from .parameterized import Parameter

DRAFT_2020_12 = 'https://json-schema.org/draft/2020-12/schema'

REDACTED = '***'

JSON_TYPES: dict[type, str] = {
    bool: 'boolean',
    int: 'integer',
    float: 'number',
    str: 'string',
    list: 'array',
    dict: 'object',
    type(None): 'null',
}

PYTHON_TYPES: dict[str, type] = {v: k for k, v in JSON_TYPES.items()}

# datetime.isoformat() of a naive datetime has no offset, which RFC 3339
# ``date-time`` rejects, so naive datetimes get their own pattern.
NAIVE_DATETIME_PATTERN = (
    r'^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])'
    r'[T ]([01]\d|2[0-3]):[0-5]\d(:[0-5]\d(\.\d+)?)?$'
)

DATE_OR_DATETIME: dict[str, t.Any] = {
    'anyOf': [
        {'type': 'string', 'format': 'date-time'},
        {'type': 'string', 'pattern': NAIVE_DATETIME_PATTERN},
        {'type': 'string', 'format': 'date'},
    ]
}



def _null() -> dict[str, t.Any]:
    return {'type': 'null'}


def _is_null(schema: t.Any) -> bool:
    return schema == {'type': 'null'}


# Per-keyword helpers, both directions

def numeric_bounds(
    schema: dict[str, t.Any],
    bounds: tuple[t.Any, t.Any] | None,
    inclusive_bounds: tuple[bool, bool] = (True, True),
) -> dict[str, t.Any]:
    """Add ``minimum``/``maximum`` (or their exclusive forms) for Parameter bounds."""
    if bounds is not None:
        low, high = bounds
        if low is not None:
            schema['minimum' if inclusive_bounds[0] else 'exclusiveMinimum'] = low
        if high is not None:
            schema['maximum' if inclusive_bounds[1] else 'exclusiveMaximum'] = high
    return schema


def numeric_bounds_from_schema(schema: t.Mapping[str, t.Any]) -> dict[str, t.Any]:
    """Return the ``bounds``/``inclusive_bounds`` (and ``step``) keywords for a numeric schema."""
    kwargs: dict[str, t.Any] = {}
    # Draft 2020-12 applies both forms of a bound independently, so the
    # tighter one wins; on a tie the exclusive form is the tighter.
    low, low_inclusive = _tighter_bound(schema.get('minimum'), schema.get('exclusiveMinimum'), max)
    high, high_inclusive = _tighter_bound(schema.get('maximum'), schema.get('exclusiveMaximum'), min)
    if low is not None or high is not None:
        kwargs['bounds'] = (low, high)
        kwargs['inclusive_bounds'] = (low_inclusive, high_inclusive)
    if 'multipleOf' in schema:
        kwargs['step'] = schema['multipleOf']
    return kwargs


def _tighter_bound(inclusive: t.Any, exclusive: t.Any, pick: Callable[[t.Any, t.Any], t.Any]) -> tuple[t.Any, bool]:
    if exclusive is None:
        return inclusive, True
    if inclusive is None or exclusive == inclusive or pick(inclusive, exclusive) == exclusive:
        return exclusive, False
    return inclusive, True


def fixed_length(schema: dict[str, t.Any], length: int | None) -> dict[str, t.Any]:
    """Pin an array schema to the length of a Tuple."""
    if length is not None:
        schema['minItems'] = length
        schema['maxItems'] = length
    return schema


def length_bounds(schema: dict[str, t.Any], bounds: tuple[int | None, int | None] | None) -> dict[str, t.Any]:
    """Add ``minItems``/``maxItems`` for List bounds."""
    if bounds is not None:
        low, high = bounds
        if low is not None and low > 0:
            schema['minItems'] = low
        if high is not None:
            schema['maxItems'] = high
    return schema


def length_bounds_from_schema(schema: t.Mapping[str, t.Any]) -> tuple[int, int | None] | None:
    if 'minItems' not in schema and 'maxItems' not in schema:
        return None
    return (schema.get('minItems', 0), schema.get('maxItems'))


def regex_pattern(regex: t.Any) -> str:
    return regex.pattern if isinstance(regex, re.Pattern) else regex


def nullable(schema: dict[str, t.Any]) -> dict[str, t.Any]:
    """Allow ``null`` in a schema (Parameter ``allow_None``)."""
    if 'anyOf' in schema and len(schema) == 1:
        options = list(schema['anyOf'])
        if not any(_is_null(o) for o in options):
            options.append(_null())
        return {'anyOf': options}
    return {'anyOf': [schema, _null()]}


def split_nullable(schema: t.Mapping[str, t.Any]) -> tuple[dict[str, t.Any], bool]:
    """Remove a ``null`` branch from ``anyOf``/``oneOf``/``type`` and report whether there was one."""
    schema = dict(schema)
    allow_None = False
    for key in ('anyOf', 'oneOf'):
        if key not in schema:
            continue
        options = [o for o in schema[key] if not _is_null(o)]
        if len(options) < len(schema[key]):
            allow_None = True
            outer = {k: v for k, v in schema.items() if k != key}
            schema = {**options[0], **outer} if len(options) == 1 else {**outer, key: options}
    jtype = schema.get('type')
    if isinstance(jtype, list) and 'null' in jtype:
        allow_None = True
        rest = [tp for tp in jtype if tp != 'null']
        schema['type'] = rest[0] if len(rest) == 1 else rest
    return schema, allow_None


def allow_redacted(schema: dict[str, t.Any]) -> dict[str, t.Any]:
    """
    Also accept the ``'***'`` redaction marker that ``to_dict`` emits for a
    secret. ``hide_options`` drops a secret's options and ``writeOnly`` is
    added with the other annotations.
    """
    if not schema or schema == {'type': 'string'}:
        return schema
    redacted = {'const': REDACTED}
    if 'anyOf' in schema and len(schema) == 1:
        options = list(schema['anyOf'])
        if redacted not in options:
            options.append(redacted)
        return {'anyOf': options}
    return {'anyOf': [schema, redacted]}


def hide_options(schema: dict[str, t.Any]) -> dict[str, t.Any]:
    """Drop ``enum`` (and the type that goes with it) so a secret's options do not leak."""
    if 'enum' in schema:
        return {k: v for k, v in schema.items() if k not in ('enum', 'type')}
    if isinstance(schema.get('items'), dict) and 'enum' in schema['items']:
        items = hide_options(schema['items'])
        schema = {k: v for k, v in schema.items() if k != 'items'}
        if items:
            schema['items'] = items
    return schema


def split_secret(schema: t.Mapping[str, t.Any]) -> tuple[dict[str, t.Any], bool]:
    """Inverse of ``allow_redacted`` and ``writeOnly``; ``format: password`` is also a secret."""
    schema = dict(schema)
    is_secret = bool(schema.pop('writeOnly', False)) or schema.get('format') == 'password'
    if schema.get('format') == 'password':
        del schema['format']
    if 'anyOf' in schema:
        options = [o for o in schema['anyOf'] if o != {'const': REDACTED}]
        if len(options) < len(schema['anyOf']):
            is_secret = True
            outer = {k: v for k, v in schema.items() if k != 'anyOf'}
            schema = {**options[0], **outer} if len(options) == 1 else {**outer, 'anyOf': options}
    return schema, is_secret


def enum(objects: Iterable[t.Any], schema: dict[str, t.Any] | None = None) -> dict[str, t.Any]:
    """Selector options as ``enum``, with ``type`` when all options share one."""
    objs = list(objects)
    schema = {} if schema is None else schema
    schema['enum'] = objs
    types = {JSON_TYPES[type(o)] for o in objs if type(o) in JSON_TYPES}
    if len(types) == 1:
        schema['type'] = next(iter(types))
    return schema


def types_schema(types: Iterable[type], exclude_key: str | None = None) -> dict[str, t.Any]:
    """Return the schema for values of any of the given primitive Python types."""
    seen: list[str] = []
    for tp in types:
        jtype = JSON_TYPES[tp]
        if jtype not in seen:
            seen.append(jtype)

    def branch(jtype: str) -> dict[str, t.Any]:
        if jtype == 'object' and exclude_key is not None:
            return {'type': 'object', 'not': {'required': [exclude_key]}}
        return {'type': jtype}

    if len(seen) == 1:
        return branch(seen[0])
    return {'anyOf': [branch(jt) for jt in seen]}


def matches_type(value: t.Any, jtype: str) -> bool:
    """JSON Schema ``type`` check, where booleans are not numbers and tuples are arrays."""
    if jtype == 'boolean':
        return isinstance(value, bool)
    if jtype == 'integer':
        return isinstance(value, int) and not isinstance(value, bool)
    if jtype == 'number':
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if jtype == 'string':
        return isinstance(value, str)
    if jtype == 'array':
        return isinstance(value, (list, tuple))
    if jtype == 'object':
        return isinstance(value, dict)
    if jtype == 'null':
        return value is None
    return True


_TYPE_PREDICATES: dict[str, Callable[[t.Any], bool]] = {
    'boolean': lambda v: type(v) is bool,
    'integer': lambda v: type(v) is int,
    'number': lambda v: type(v) is int or type(v) is float,
    'string': lambda v: type(v) is str,
    'array': lambda v: type(v) is list,
    'object': lambda v: type(v) is dict,
    'null': lambda v: v is None,
}


def in_enum(value: t.Any, options: Iterable[t.Any]) -> bool:
    """JSON Schema ``enum`` membership, where ``True`` does not equal ``1``."""
    for option in options:
        if isinstance(value, bool) or isinstance(option, bool):
            if type(value) is type(option) and value == option:
                return True
        elif value == option:
            return True
    return False


def check(schema: t.Mapping[str, t.Any], value: t.Any, loc: tuple[t.Any, ...] = ()) -> list[tuple[tuple[t.Any, ...], str, str]]:
    """
    Check a value against the ``type``, ``enum``, ``anyOf`` of types and
    ``items`` keywords of a schema and return ``(loc, reason, code)`` errors.

    Ranges, lengths and patterns are left to the Parameter's own validation.
    """
    if 'anyOf' in schema and all(set(o) == {'type'} for o in schema['anyOf']):
        jtypes = [o['type'] for o in schema['anyOf']]
        if not any(matches_type(value, jt) for jt in jtypes):
            return [(loc, f'Expected a value of type {" or ".join(jtypes)}, got {type(value).__name__}.', 'type_error')]
        return []
    if 'enum' in schema:
        if not in_enum(value, schema['enum']):
            return [(loc, f'Value {value!r} is not in allowed options {schema["enum"]!r}.', 'value_error')]
        return []
    jtype = schema.get('type')
    if isinstance(jtype, str) and not matches_type(value, jtype):
        article = 'an' if jtype[0] in 'aeiou' else 'a'
        return [(loc, f'Expected {article} {jtype}, got {type(value).__name__}.', 'type_error')]
    items = schema.get('items')
    if isinstance(items, dict) and isinstance(value, (list, tuple)):
        # Fast path for plain items of the exact built-in type, e.g. a long
        # list of numbers or records; anything else takes the full check.
        item_type = items.get('type')
        if len(items) == 1 and type(item_type) is str and item_type in _TYPE_PREDICATES:
            if all(map(_TYPE_PREDICATES[item_type], value)):
                return []
        errors = []
        for i, item in enumerate(value):
            errors.extend(check(items, item, (*loc, i)))
        return errors
    return []


# Per Parameter type

def _boolean(p, nested):
    return {'type': 'boolean'}

def _integer(p, nested):
    return numeric_bounds({'type': 'integer'}, p.bounds, p.inclusive_bounds)

def _number(p, nested):
    return numeric_bounds({'type': 'number'}, p.bounds, p.inclusive_bounds)

def _calendardate(p, nested):
    return {'type': 'string', 'format': 'date'}

def _date(p, nested):
    return copy.deepcopy(DATE_OR_DATETIME)

def _string_value(p, nested):
    return {'type': 'string'}

def _string(p, nested):
    schema: dict[str, t.Any] = {'type': 'string'}
    if p.regex is not None:
        schema['pattern'] = regex_pattern(p.regex)
    return schema

def _calendardaterange(p, nested):
    return fixed_length({'type': 'array', 'items': _calendardate(p, nested)}, 2)

def _daterange(p, nested):
    return fixed_length({'type': 'array', 'items': _date(p, nested)}, 2)

def _range(p, nested):
    return fixed_length({'type': 'array', 'items': _number(p, nested)}, 2)

def _numerictuple(p, nested):
    return fixed_length({'type': 'array', 'items': {'type': 'number'}}, p.length)

def _tuple(p, nested):
    return fixed_length({'type': 'array'}, p.length)

def _dict(p, nested):
    return {'type': 'object'}

# An open selector adds new values to its options, so only scalars are accepted.
_OPEN_SCALARS = (bool, int, float, str)

def _listselector(p, nested):
    schema: dict[str, t.Any] = {'type': 'array'}
    if p.check_on_set and p.objects:
        schema['items'] = enum(p.objects)
    elif not p.check_on_set:
        schema['items'] = types_schema((*_OPEN_SCALARS, type(None)))
    return schema

def _selector(p, nested):
    if p.check_on_set and p.objects:
        return enum(p.objects)
    if not p.check_on_set:
        null = (type(None),) if None in p.objects else ()
        return types_schema((*_OPEN_SCALARS, *null))
    return {}

def _list(p, nested):
    schema: dict[str, t.Any] = {'type': 'array'}
    if p.item_type is not None:
        items = nested(type_tuple(p.item_type))
        if items is not None:
            schema['items'] = items
    return length_bounds(schema, p.bounds)

def _classselector(p, nested):
    schema = nested(type_tuple(p.class_))
    return {'type': 'object'} if schema is None else schema


@functools.cache
def _builders() -> dict[type, Callable[[t.Any, t.Any], dict[str, t.Any]]]:
    from . import parameters as ps
    from .parameterized import String
    return {
        ps.Boolean: _boolean, ps.Integer: _integer, ps.Number: _number,
        ps.CalendarDate: _calendardate, ps.Date: _date, ps.Color: _string_value,
        String: _string, ps.CalendarDateRange: _calendardaterange,
        ps.DateRange: _daterange, ps.Range: _range,
        ps.NumericTuple: _numerictuple, ps.Tuple: _tuple, ps.Dict: _dict,
        ps.ListSelector: _listselector, ps.Selector: _selector,
        ps.List: _list, ps.ClassSelector: _classselector,
    }


def _array(p, nested):
    return {'type': 'array'}

def _count_bounds(spec: t.Any) -> tuple[int | None, int | None] | None:
    if isinstance(spec, int):
        return (spec, spec)
    return spec if isinstance(spec, tuple) else None

def _dataframe(p, nested):
    row: dict[str, t.Any] = {'type': 'object'}
    if isinstance(p.columns, (list, set)):
        names = sorted(map(str, p.columns))
        row['properties'] = dict.fromkeys(names, {})
        row['required'] = names
        if p.ordered or (p.ordered is None and isinstance(p.columns, list)):
            row['additionalProperties'] = False
    elif (columns := _count_bounds(p.columns)) is not None:
        low, high = columns
        if low is not None and low > 0:
            row['minProperties'] = low
        if high is not None:
            row['maxProperties'] = high
    return length_bounds({'type': 'array', 'items': row}, _count_bounds(p.rows))


@functools.cache
def _described_builders() -> dict[type, Callable[[t.Any, t.Any], dict[str, t.Any]]]:
    # Described in the schema but not enforced on input: Array and DataFrame also
    # accept a file path, and a Path value is validated by the Parameter itself.
    from . import parameters as ps
    return {ps.Array: _array, ps.DataFrame: _dataframe, ps.Path: _string_value}


def type_tuple(spec: t.Any) -> tuple[type, ...]:
    """``List.item_type`` or ``ClassSelector.class_`` as a tuple of types."""
    return spec if isinstance(spec, tuple) else (spec,)


def primitive_types_schema(types: tuple[type, ...]) -> dict[str, t.Any] | None:
    """Default ``nested`` callback: primitive types only, ``None`` when there are none."""
    prims = tuple(tp for tp in types if tp in JSON_TYPES)
    return types_schema(prims) if prims else None


def parameter_schema(
    p: Parameter,
    nested: Callable[[tuple[type, ...]], dict[str, t.Any] | None] = primitive_types_schema,
) -> dict[str, t.Any] | None:
    """
    Return the JSON Schema keywords describing the values of ``p``, or
    ``None`` for Parameter types without a mapping.

    ``nested`` builds the schema for the target types of a ``List.item_type``
    or ``ClassSelector.class_``, which may include Parameterized classes.
    """
    ptype = type(p)
    try:
        builder = _BUILDER_BY_TYPE[ptype]
    except KeyError:
        builders = _builders()
        builder = next((builders[k] for k in ptype.__mro__ if k in builders), None)
        _BUILDER_BY_TYPE[ptype] = builder
    return None if builder is None else builder(p, nested)


# Parameter type -> the builder found along its MRO (None when it has none).
_BUILDER_BY_TYPE: dict[type, Callable[[t.Any, t.Any], dict[str, t.Any]] | None] = {}


def document_schema(
    p: Parameter,
    nested: Callable[[tuple[type, ...]], dict[str, t.Any] | None] = primitive_types_schema,
) -> dict[str, t.Any] | None:
    """
    Like :func:`parameter_schema`, but also describes the ``Array`` (nested
    lists), ``DataFrame`` (records) and ``Path`` (string) wire formats for a
    schema document.
    """
    described = _described_builders()
    builders = _builders()
    for klass in type(p).__mro__:
        if klass in described:
            return described[klass](p, nested)
        if klass in builders:
            return builders[klass](p, nested)
    return None


# Inverse: JSON Schema to Parameter

def _parse_date(value: t.Any, kind: type) -> t.Any:
    if not isinstance(value, str):
        return value
    if kind is dt.date:
        return dt.date.fromisoformat(value)
    return dt.datetime.fromisoformat(value.replace('Z', '+00:00'))


def _is_date_or_datetime(schema: t.Mapping[str, t.Any]) -> bool:
    return schema.get('anyOf') == DATE_OR_DATETIME['anyOf'] or schema.get('format') == 'date-time'


def parameter_from_schema(schema: t.Mapping[str, t.Any]) -> tuple[type[Parameter], dict[str, t.Any]]:
    """
    Return the Parameter class and keyword arguments for a property schema
    (``$ref`` and ``allOf`` are expected to be resolved by the caller).

    Nested object schemas with ``properties`` map to ``Dict``; building a
    Parameterized class for them is up to the caller.
    """
    from . import parameters as ps
    from .parameterized import Parameter, String

    schema, is_secret = split_secret(schema)
    schema, allow_None = split_nullable(schema)
    schema, secret_inner = split_secret(schema)
    kwargs: dict[str, t.Any] = {}
    if is_secret or secret_inner:
        kwargs['secret'] = True
    if allow_None:
        kwargs['allow_None'] = True
    if schema.get('title'):
        kwargs['label'] = schema['title']
    if schema.get('description'):
        kwargs['doc'] = schema['description']
    if schema.get('readOnly'):
        kwargs['readonly'] = True

    ptype: type[Parameter]
    jtype = schema.get('type')
    if 'const' in schema and 'enum' not in schema:
        schema = {**schema, 'enum': [schema['const']]}
    if 'enum' in schema:
        ptype = ps.Selector
        kwargs['objects'] = list(schema['enum'])
    elif _is_date_or_datetime(schema):
        ptype = ps.Date
    elif jtype == 'string' and schema.get('format') == 'date':
        ptype = ps.CalendarDate
    elif jtype == 'string':
        ptype = String
        if 'pattern' in schema:
            kwargs['regex'] = schema['pattern']
    elif jtype in ('integer', 'number'):
        ptype = ps.Integer if jtype == 'integer' else ps.Number
        kwargs.update(numeric_bounds_from_schema(schema))
    elif jtype == 'boolean':
        ptype = ps.Boolean
    elif jtype == 'object':
        ptype = ps.Dict
    elif jtype == 'array':
        ptype = _array_parameter(schema, kwargs)
    else:
        ptype = Parameter

    if 'default' in schema:
        kwargs['default'] = _default(ptype, schema['default'])
    elif allow_None:
        kwargs['default'] = None
    return ptype, kwargs


def _array_parameter(schema: t.Mapping[str, t.Any], kwargs: dict[str, t.Any]) -> type[Parameter]:
    from . import parameters as ps

    items = schema.get('items')
    length = schema.get('minItems') if schema.get('minItems') == schema.get('maxItems') else None
    if isinstance(items, t.Mapping):
        if 'enum' in items:
            kwargs['objects'] = list(items['enum'])
            return ps.ListSelector
        if length == 2 and items.get('format') == 'date':
            return ps.CalendarDateRange
        if length == 2 and _is_date_or_datetime(items):
            return ps.DateRange
        if items.get('type') == 'number' and length is not None:
            if length == 2:
                kwargs.update({k: v for k, v in numeric_bounds_from_schema(items).items() if k != 'step'})
                return ps.Range
            kwargs['length'] = length
            return ps.NumericTuple
        item_types = _item_types(items)
        if item_types:
            kwargs['item_type'] = item_types[0] if len(item_types) == 1 else item_types
    elif length is not None:
        kwargs['length'] = length
        return ps.Tuple
    bounds = length_bounds_from_schema(schema)
    if bounds is not None:
        kwargs['bounds'] = bounds
    return ps.List


def _item_types(items: t.Mapping[str, t.Any]) -> tuple[type, ...]:
    options = items.get('anyOf', [items])
    types = []
    for option in options:
        jtype = option.get('type')
        if isinstance(jtype, str) and jtype in PYTHON_TYPES and set(option) <= {'type', 'not'}:
            types.append(PYTHON_TYPES[jtype])
        else:
            return ()
    return tuple(types)


def _default(ptype: type, value: t.Any) -> t.Any:
    from . import parameters as ps

    if value is None:
        return None
    if issubclass(ptype, ps.CalendarDateRange):
        return tuple(_parse_date(v, dt.date) for v in value)
    if issubclass(ptype, ps.DateRange):
        return tuple(_parse_date(v, dt.date if len(v) == 10 else dt.datetime) for v in value)
    if issubclass(ptype, ps.CalendarDate):
        return _parse_date(value, dt.date)
    if issubclass(ptype, ps.Date):
        return _parse_date(value, dt.date if isinstance(value, str) and len(value) == 10 else dt.datetime)
    if issubclass(ptype, ps.Tuple) and isinstance(value, list):
        return tuple(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value
