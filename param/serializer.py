"""
Classes used to support string serialization of Parameters and
Parameterized objects.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import math
import re
import textwrap
import typing as t
from collections.abc import Mapping

if t.TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from .parameterized import Parameter, Parameterized
    from .parameters import Tuple


REDACTED = '***'


class UnserializableException(Exception):
    pass

class UnsafeserializableException(Exception):
    pass


def _format_error_path(loc: tuple[t.Any, ...]) -> str:
    """Format a structured field location tuple into a human-readable path."""
    parts: list[str] = []
    for seg in loc:
        if isinstance(seg, int) and not isinstance(seg, bool):
            if parts:
                parts[-1] = f'{parts[-1]}[{seg}]'
            else:
                parts.append(f'[{seg}]')
        else:
            parts.append(str(seg))
    return '.'.join(parts)


class ValidationError(ValueError):
    """
    Aggregated validation error carrying per-field paths and reasons.

    Raised by ``from_dict`` after validating every field so callers (such as
    forms or AI agents) receive all errors at once rather than stopping at the
    first invalid parameter.
    """

    def __init__(
        self,
        errors: list[dict[str, t.Any]],
        *,
        cls_name: str | None = None,
    ) -> None:
        normalized: list[dict[str, t.Any]] = []
        for err in errors:
            loc = tuple(err.get('loc', ()))
            path = err.get('path')
            if path is None:
                path = _format_error_path(loc)
            normalized.append({
                'path': path,
                'loc': loc,
                'reason': str(err.get('reason', '')),
                'code': str(err.get('code', 'value_error')),
            })
        self.errors: list[dict[str, t.Any]] = normalized
        self.cls_name: str | None = cls_name
        super().__init__(self._format_message())

    def _format_message(self) -> str:
        count = len(self.errors)
        noun = 'error' if count == 1 else 'errors'
        header = (
            f'Validation failed for {self.cls_name} ({count} {noun}):'
            if self.cls_name
            else f'Validation failed ({count} {noun}):'
        )
        lines = [header]
        for err in self.errors:
            prefix = f"{err['path']}: " if err['path'] else ''
            lines.append(f"  - {prefix}{err['reason']}")
        return '\n'.join(lines)


def _add_error(
    errors: list[dict[str, t.Any]],
    loc: tuple[str | int, ...],
    reason: str,
    code: str,
) -> None:
    errors.append({'loc': loc, 'reason': reason, 'code': code})


def _redact_secret_errors(
    errors: list[dict[str, t.Any]], start: int, name: str
) -> None:
    """
    Collapse and redact all errors recorded from ``start`` onward to the secret
    parameter's own field path so neither secret values nor nested secret keys
    can leak into diagnostics.
    """
    if start >= len(errors):
        return
    code = str(errors[start].get('code', 'value_error'))
    errors[start:] = [{
        'loc': (name,),
        'reason': f'Invalid value for secret parameter {name!r}.',
        'code': code,
    }]


def JSONNullable(json_type):
    """Express a JSON schema type as nullable to easily support Parameters that allow_None."""
    return {'anyOf': [ json_type, {'type': 'null'}] }



class Serialization:
    """Base class used to implement different types of serialization."""

    @classmethod
    def schema(
        cls,
        pobj: Parameterized | type[Parameterized],
        subset: Iterable[str] | None = None,
        *,
        safe: bool = False,
    ) -> dict[str, t.Any]:
        raise NotImplementedError

    @classmethod
    def param_schema(
        cls,
        ptype: str,
        p: Parameter,
        safe: bool = False,
        subset: Iterable[str] | None = None,
    ) -> dict[str, t.Any]:
        raise NotImplementedError

    @classmethod
    def serialize_parameters(
        cls, pobj: Parameterized | type[Parameterized], subset: Iterable[str] | None = None
    ) -> t.Any:
        """
        Serialize the parameters on a Parameterized object into a
        single serialized object, e.g. a JSON string or dict.
        """
        raise NotImplementedError

    @classmethod
    def deserialize_parameters(
        cls,
        pobj: Parameterized | type[Parameterized],
        serialized: t.Any,
        subset: Iterable[str] | None = None
    ) -> dict[str, t.Any]:
        """
        Deserialize a serialized object representing one or
        more Parameters into a dictionary of parameter values.
        """
        raise NotImplementedError

    @classmethod
    def serialize_parameter_value(cls, pobj: Parameterized | type[Parameterized], pname: str) -> t.Any:
        """Serialize a single parameter value."""
        raise NotImplementedError

    @classmethod
    def deserialize_parameter_value(
        cls, pobj: Parameterized | type[Parameterized], pname: str, value: t.Any
    ) -> t.Any:
        """Deserialize a single parameter value."""
        raise NotImplementedError


class JSONSerialization(Serialization):
    """
    Class responsible for specifying JSON serialization, deserialization
    and JSON schemas for Parameters and Parameterized classes and
    objects.
    """

    unserializable_parameter_types = ['Callable']

    json_schema_literal_types = {
        int:'integer', float:'number', str:'string',
        type(None): 'null'
    }

    @classmethod
    def loads(cls, serialized: str) -> t.Any:
        return json.loads(serialized)

    @classmethod
    def dumps(cls, obj: t.Any) -> str:
        return json.dumps(obj)

    @classmethod
    def schema(
        cls,
        pobj: Parameterized | type[Parameterized],
        subset: Iterable[str] | None = None,
        *,
        safe: bool = False
    ) -> dict[str, t.Any]:
        schema: dict[str, t.Any] = {}
        params = t.cast('t.Any', pobj).param
        for name, p in params.objects('existing').items():
            if subset is not None and name not in subset:
                continue
            schema[name] = p.schema(safe=safe)
            if p.doc:
                schema[name]['description'] = textwrap.dedent(p.doc).replace('\n', ' ').strip()
            if p.label:
                schema[name]['title'] = p.label
        return schema

    @classmethod
    def serialize_parameters(
        cls, pobj: Parameterized | type[Parameterized], subset: Iterable[str] | None = None
    ) -> str:
        components: dict[str, t.Any] = {}
        params = t.cast('t.Any', pobj).param
        for name, p in params.objects('existing').items():
            if subset is None and not p.serializable:
                continue
            if subset is not None and name not in subset:
                continue
            components[name] = cls._serialize_value(p, params.get_value_generator(name))
        return cls.dumps(components)

    @classmethod
    def _serialize_value(cls, p: Parameter, value: t.Any) -> t.Any:
        if p.secret and value is not None:
            return REDACTED
        return p.serialize(value)

    @classmethod
    def deserialize_parameters(
        cls,
        pobj: Parameterized | type[Parameterized],
        serialized: str,
        subset: Iterable[str] | None = None
    ) -> dict[str, t.Any]:
        deserialized = cls.loads(serialized)
        components: dict[str, t.Any] = {}
        params = t.cast('t.Any', pobj).param
        for name, value in deserialized.items():
            if subset is not None and name not in subset:
                continue
            p = params[name]
            if subset is None and not p.serializable:
                continue
            if p.secret and type(value) is str and value == REDACTED:
                continue
            components[name] = p.deserialize(value)
        return components

    # Parameter level methods

    @classmethod
    def _get_method(cls, ptype: str, suffix: str) -> Callable[..., t.Any] | None:
        """Return specialized method if available, otherwise None."""
        method_name = ptype.lower()+'_' + suffix
        return getattr(cls, method_name, None)

    @classmethod
    def param_schema(
        cls, ptype: str, p: Parameter, safe: bool = False, subset: Iterable[str] | None = None
    ) -> dict[str, t.Any]:
        if ptype in cls.unserializable_parameter_types:
            raise UnserializableException
        dispatch_method = cls._get_method(ptype, 'schema')
        if dispatch_method:
            schema = dispatch_method(p, safe=safe)
        else:
            schema = {'type': ptype.lower()}
        return JSONNullable(schema) if p.allow_None else schema

    @classmethod
    def serialize_parameter_value(cls, pobj: Parameterized | type[Parameterized], pname: str) -> str:
        params = t.cast('t.Any', pobj).param
        p = params[pname]
        if not p.serializable:
            raise UnserializableException(f'Parameter {pname!r} is marked serializable=False.')
        value = params.get_value_generator(pname)
        return cls.dumps(cls._serialize_value(p, value))

    @classmethod
    def deserialize_parameter_value(
        cls, pobj: Parameterized | type[Parameterized], pname: str, value: str
    ) -> t.Any:
        loaded = cls.loads(value)
        params = t.cast('t.Any', pobj).param
        p = params[pname]
        if not p.serializable:
            raise ValueError(f'Parameter {pname!r} is not serializable.')
        if p.secret and type(loaded) is str and loaded == REDACTED:
            raise ValueError(f'Cannot deserialize redacted value for secret parameter {pname!r}.')
        return p.deserialize(loaded)

    # Custom Schemas

    @classmethod
    def class__schema(cls, class_: t.Any, safe: bool = False) -> dict[str, t.Any]:
        from .parameterized import Parameterized
        if isinstance(class_, tuple):
            return {'anyOf': [cls.class__schema(cls_) for cls_ in class_]}
        elif class_ in cls.json_schema_literal_types:
            return {'type': cls.json_schema_literal_types[class_]}
        elif issubclass(class_, Parameterized):
            return {'type': 'object', 'properties': class_.param.schema(safe, mode='json')}
        else:
            return {'type': 'object'}

    @classmethod
    def array_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        if safe is True:
            msg = ('Array is not guaranteed to be safe for '
                   'serialization as the dtype is unknown')
            raise UnsafeserializableException(msg)
        return {'type': 'array'}

    @classmethod
    def classselector_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        return cls.class__schema(p.class_, safe=safe)

    @classmethod
    def dict_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        if safe is True:
            msg = ('Dict is not guaranteed to be safe for '
                   'serialization as the key and value types are unknown')
            raise UnsafeserializableException(msg)
        return {'type': 'object'}

    @classmethod
    def date_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        return {'type': 'string', 'format': 'date-time'}

    @classmethod
    def calendardate_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        return {'type': 'string', 'format': 'date'}

    @classmethod
    def tuple_schema(cls, p: Tuple, safe: bool = False) -> dict[str, t.Any]:
        schema: dict[str, object] = {'type': 'array'}
        if p.length is not None:
            schema['minItems'] =  p.length
            schema['maxItems'] =  p.length
        return schema

    @classmethod
    def number_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        schema: dict[str, object] = {'type': p.__class__.__name__.lower() }
        return cls.declare_numeric_bounds(schema, p.bounds, p.inclusive_bounds)

    @classmethod
    def declare_numeric_bounds(
        cls,
        schema: dict[str, t.Any],
        bounds: tuple[t.Any | None, t.Any | None] | None,
        inclusive_bounds: tuple[bool, bool],
    ) -> dict[str, t.Any]:
        """Given an applicable numeric schema, augment with bounds information."""
        if bounds is not None:
            (low, high) = bounds
            if low is not None:
                key = 'minimum' if inclusive_bounds[0] else 'exclusiveMinimum'
                schema[key] = low
            if high is not None:
                key = 'maximum' if inclusive_bounds[1] else 'exclusiveMaximum'
                schema[key] = high
        return schema

    @classmethod
    def integer_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        return cls.number_schema(p)

    @classmethod
    def numerictuple_schema(cls, p: Tuple, safe: bool = False) -> dict[str, t.Any]:
        schema = cls.tuple_schema(p, safe=safe)
        schema['additionalItems'] = {'type': 'number'}
        return schema

    @classmethod
    def xycoordinates_schema(cls, p: Tuple, safe: bool = False) -> dict[str, t.Any]:
        return cls.numerictuple_schema(p, safe=safe)

    @classmethod
    def range_schema(cls, p: Tuple, safe: bool = False) -> dict[str, t.Any]:
        schema = cls.tuple_schema(p, safe=safe)
        bounded_number = cls.declare_numeric_bounds(
            {'type': 'number'}, p.bounds, p.inclusive_bounds)
        schema['additionalItems'] = bounded_number
        return schema

    @classmethod
    def list_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        schema: dict[str, object] = {'type': 'array'}
        if safe is True and p.item_type is None:
            msg = ('List without a class specified cannot be guaranteed '
                   'to be safe for serialization')
            raise UnsafeserializableException(msg)
        if p.item_type is not None:
            schema['items'] = cls.class__schema(p.item_type, safe=safe)
        return schema

    @classmethod
    def objectselector_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        try:
            allowed_types = [{'type': cls.json_schema_literal_types[type(obj)]}
                             for obj in p.objects]
        except Exception:
            if safe is True:
                msg = ('ObjectSelector cannot be guaranteed to be safe for '
                       'serialization due to unserializable type in objects')
                raise UnsafeserializableException(msg)
            return {}
        if p.secret:
            return {}
        return {'anyOf': allowed_types, 'enum': list(p.objects)}

    @classmethod
    def selector_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        try:
            objs = p.objects.values() if isinstance(p.objects, Mapping) else p.objects
            allowed_types = [{'type': cls.json_schema_literal_types[type(obj)]}
                             for obj in objs]
        except Exception:
            if safe is True:
                msg = ('Selector cannot be guaranteed to be safe for '
                       'serialization due to unserializable type in objects')
                raise UnsafeserializableException(msg)
            return {}
        if p.secret:
            return {}
        return {'anyOf': allowed_types, 'enum': list(objs)}

    @classmethod
    def listselector_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        if p.objects is None:
            if safe is True:
                msg = ('ListSelector cannot be guaranteed to be safe for '
                       'serialization as allowed objects unspecified')
                raise UnsafeserializableException(msg)
            return {'type': 'array'}
        for obj in p.objects:
            if type(obj) not in cls.json_schema_literal_types:
                msg = 'ListSelector cannot serialize type %s' % type(obj)
                raise UnserializableException(msg)
        if p.secret:
            return {'type': 'array'}
        return {'type': 'array', 'items': {'enum': list(p.objects)}}

    @classmethod
    def dataframe_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        schema: dict[str, object] = {'type': 'array'}
        if safe is True:
            msg = ('DataFrame is not guaranteed to be safe for '
                   'serialization as the column dtypes are unknown')
            raise UnsafeserializableException(msg)
        if p.columns is None:
            schema['items'] = {'type': 'object'}
            return schema

        mincols, maxcols = None, None
        if isinstance(p.columns, int):
            mincols, maxcols = p.columns, p.columns
        elif isinstance(p.columns, tuple):
            mincols, maxcols = p.columns

        if isinstance(p.columns, int) or isinstance(p.columns, tuple):
            schema['items'] =  {'type': 'object', 'minItems': mincols,
                                'maxItems': maxcols}

        if isinstance(p.columns, list) or isinstance(p.columns, set):
            literal_types = [{'type':el} for el in cls.json_schema_literal_types.values()]
            allowable_types = {'anyOf': literal_types}
            properties = {name: allowable_types for name in p.columns}
            schema['items'] =  {'type': 'object', 'properties': properties}

        minrows, maxrows = None, None
        if isinstance(p.rows, int):
            minrows, maxrows = p.rows, p.rows
        elif isinstance(p.rows, tuple):
            minrows, maxrows = p.rows

        if minrows is not None:
            schema['minItems'] = minrows
        if maxrows is not None:
            schema['maxItems'] = maxrows

        return schema


_PRIMITIVE_SCHEMA_TYPES: dict[type, str] = {
    bool: 'boolean',
    int: 'integer',
    float: 'number',
    str: 'string',
    list: 'array',
    dict: 'object',
    type(None): 'null',
}

_SAFE_SCALAR_TYPES = (type(None), bool, int, float, str)
_SAFE_PRIMITIVE_TYPE_OBJECTS = (bool, int, float, str, list, dict, type(None))

DRAFT_2020_12_SCHEMA = 'https://json-schema.org/draft/2020-12/schema'

# Naive ISO-8601 datetimes (without a timezone offset) are emitted by
# datetime.isoformat() for naive Python datetimes, which RFC 3339 ``date-time``
# rejects because RFC 3339 requires an offset or ``Z``.
_NAIVE_ISO_DATETIME_PATTERN = (
    r'^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])'
    r'[T ]([01]\d|2[0-3]):[0-5]\d(:[0-5]\d(\.\d+)?)?$'
)

_DATE_OR_DATETIME_SCHEMA: dict[str, t.Any] = {
    'anyOf': [
        {'type': 'string', 'format': 'date-time'},
        {'type': 'string', 'pattern': _NAIVE_ISO_DATETIME_PATTERN},
        {'type': 'string', 'format': 'date'},
    ]
}


def _is_strict_int(val: t.Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_strict_number(val: t.Any, *, allow_nonfinite: bool = False) -> bool:
    if isinstance(val, bool):
        return False
    if isinstance(val, int):
        return True
    if isinstance(val, float):
        return allow_nonfinite or math.isfinite(val)
    return False


def _is_rx(val: t.Any) -> bool:
    from .reactive import rx
    return isinstance(val, rx)


def _coerce_numpy_scalar(val: t.Any) -> t.Any:
    """Convert NumPy scalar values to built-in Python primitives when numpy is loaded."""
    mod = type(val).__module__
    if mod == 'numpy' or mod.startswith('numpy.'):
        item_fn = getattr(val, 'item', None)
        if callable(item_fn):
            item = item_fn()
            if type(item) in _SAFE_SCALAR_TYPES:
                return item
    return val


def _is_safe_scalar(val: t.Any) -> bool:
    if _is_rx(val):
        return False
    if type(val) not in _SAFE_SCALAR_TYPES:
        return False
    if isinstance(val, float) and not math.isfinite(val):
        return False
    return True


def _sanitize_primitive_to_dict(val: t.Any, path: str) -> t.Any:
    """Recursively validate and copy a value as plain JSON-compatible primitives."""
    if _is_rx(val):
        raise UnsafeserializableException(
            f"Reactive expression (rx) at {path!r} cannot be safely serialized."
        )
    val = _coerce_numpy_scalar(val)
    if type(val) in _SAFE_SCALAR_TYPES:
        if isinstance(val, float) and not math.isfinite(val):
            raise UnsafeserializableException(
                f"Non-finite float value {val!r} at {path!r} is not JSON-compatible."
            )
        return val
    if isinstance(val, list):
        return [_sanitize_primitive_to_dict(item, f'{path}[{i}]') for i, item in enumerate(val)]
    if isinstance(val, dict):
        out: dict[str, t.Any] = {}
        for k, v in val.items():
            if type(k) is not str:
                raise UnsafeserializableException(
                    f"Dictionary key {k!r} at {path!r} must be a str for safe serialization, "
                    f"got {type(k).__name__}."
                )
            out[k] = _sanitize_primitive_to_dict(v, f'{path}.{k}' if path else k)
        return out
    raise UnsafeserializableException(
        f"Value of type {type(val).__name__!r} at {path!r} is not safe for serialization."
    )


def _validate_primitive_from_dict(
    val: t.Any, loc: tuple[str | int, ...], errors: list[dict[str, t.Any]]
) -> t.Any:
    """Recursively validate a value from untrusted dict data as plain JSON-compatible primitives."""
    if _is_rx(val):
        _add_error(errors, loc, 'Reactive expression (rx) is not allowed in safe deserialization.', 'unsafe_value')
        return None
    if type(val) in _SAFE_SCALAR_TYPES:
        if isinstance(val, float) and not math.isfinite(val):
            _add_error(
                errors, loc,
                'Non-finite float values (NaN, Infinity) are not allowed in safe deserialization.',
                'value_error',
            )
            return None
        return val
    if isinstance(val, list):
        out_list: list[t.Any] = []
        for i, item in enumerate(val):
            out_list.append(_validate_primitive_from_dict(item, (*loc, i), errors))
        return out_list
    if isinstance(val, dict):
        out_dict: dict[str, t.Any] = {}
        for k, v in val.items():
            if type(k) is not str:
                _add_error(
                    errors, (*loc, str(k)),
                    f'Dictionary key must be a string, got {type(k).__name__}.',
                    'type_error',
                )
                continue
            out_dict[k] = _validate_primitive_from_dict(v, (*loc, k), errors)
        return out_dict
    _add_error(
        errors, loc,
        (
            f'Value of type {type(val).__name__!r} is not a safe primitive '
            '(expected null, bool, int, float, str, list, or dict).'
        ),
        'unsafe_value',
    )
    return None


def _matches_primitive_type(val: t.Any, expected: type | tuple[type, ...]) -> bool:
    """Check isinstance with strict bool vs int/float separation."""
    types = expected if isinstance(expected, tuple) else (expected,)
    for tp in types:
        if tp is type(None):
            if val is None:
                return True
        elif tp is bool:
            if isinstance(val, bool):
                return True
        elif tp is int:
            if _is_strict_int(val):
                return True
        elif tp is float:
            if _is_strict_number(val, allow_nonfinite=True):
                return True
        elif tp is str:
            if type(val) is str:
                return True
        elif tp is list:
            if isinstance(val, list):
                return True
        elif tp is dict:
            if isinstance(val, dict):
                return True
    return False


def _strict_in_objects(val: t.Any, objects: Iterable[t.Any]) -> bool:
    """Check membership in Selector.objects without conflating bool and int."""
    for obj in objects:
        if isinstance(val, bool) or isinstance(obj, bool):
            if type(val) is type(obj) and val == obj:
                return True
        else:
            if val == obj:
                return True
    return False


def _serialize_date_value(value: t.Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (dt.datetime, dt.date)):
        # e.g. numpy.datetime64 or pandas.Timestamp
        to_pydt = getattr(value, 'to_pydatetime', None)
        if callable(to_pydt):
            value = to_pydt()
        elif hasattr(value, 'astype'):
            value = value.astype(dt.datetime)
            if isinstance(value, int):
                # numpy.datetime64[ns] returns int nanoseconds from astype(datetime)
                value = dt.datetime.fromtimestamp(value / 1e9, tz=dt.timezone.utc).replace(tzinfo=None)
        else:
            raise UnsafeserializableException(
                f'Unsupported date value of type {type(value).__name__!r}.'
            )
    if type(value) is dt.date:
        return value.isoformat()
    if isinstance(value, dt.datetime):
        return value.isoformat()
    raise UnsafeserializableException(
        f'Unsupported date value of type {type(value).__name__!r}.'
    )


_ISO_DATE_RE = re.compile(r'\d{4}-\d{2}-\d{2}')
_ISO_DATETIME_RE = re.compile(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}')


def _deserialize_date_value(val: t.Any, *, calendar_only: bool) -> dt.date | dt.datetime:
    # date/datetime.fromisoformat also accept compact (20200101) and week
    # (2020-W01-1) forms on Python 3.11+, so the extended form is checked first.
    if calendar_only:
        if type(val) is dt.date:
            return val
        if isinstance(val, str):
            if not _ISO_DATE_RE.fullmatch(val):
                raise ValueError(f'Invalid ISO-8601 date {val!r}: expected YYYY-MM-DD.')
            try:
                return dt.date.fromisoformat(val)
            except ValueError as e:
                raise ValueError(f'Invalid ISO-8601 date {val!r}: {e}') from e
        raise TypeError(f'Expected an ISO-8601 date string (YYYY-MM-DD), got {type(val).__name__}.')
    if isinstance(val, dt.datetime) or type(val) is dt.date:
        return val
    if isinstance(val, str):
        if _ISO_DATE_RE.fullmatch(val):
            try:
                return dt.date.fromisoformat(val)
            except ValueError as e:
                raise ValueError(f'Invalid ISO-8601 date {val!r}: {e}') from e
        if not _ISO_DATETIME_RE.match(val):
            raise ValueError(
                f'Invalid ISO-8601 datetime {val!r}: expected YYYY-MM-DD or YYYY-MM-DDTHH:MM[:SS...].'
            )
        try:
            return dt.datetime.fromisoformat(val)
        except ValueError as e:
            raise ValueError(f'Invalid ISO-8601 datetime {val!r}: {e}') from e
    raise TypeError(f'Expected an ISO-8601 date/datetime string, got {type(val).__name__}.')


def _validate_registry(
    registry: Mapping[str, type[Parameterized]] | None,
    type_key: str,
) -> dict[str, type[Parameterized]]:
    """
    Validate that registry maps string tags strictly to Parameterized subclasses
    and that no registered class declares a parameter named ``type_key``, which
    would clash with the type discriminator.
    """
    if registry is None:
        return {}
    if not isinstance(registry, Mapping):
        raise TypeError(f'registry must be a mapping of str to Parameterized subclass, got {type(registry).__name__}.')
    from .parameterized import Parameterized
    validated: dict[str, type[Parameterized]] = {}
    for tag, cls in registry.items():
        if type(tag) is not str:
            raise UnsafeserializableException(
                f'Registry key must be a str, got {type(tag).__name__!r}.'
            )
        if not (isinstance(cls, type) and issubclass(cls, Parameterized)):
            raise UnsafeserializableException(
                f'Registry entry {tag!r} must be a Parameterized subclass, got {cls!r}.'
            )
        if type_key in cls.param:
            raise UnsafeserializableException(
                f'Registry entry {tag!r} ({cls.__name__}) declares a parameter named '
                f'{type_key!r}, which clashes with the type discriminator; pass a '
                'different type_key.'
            )
        validated[tag] = cls
    return validated


def _matching_registry_entries(
    target_types: tuple[type, ...],
    registry: Mapping[str, type[Parameterized]],
) -> list[tuple[str, type[Parameterized]]]:
    """Return all (tag, cls) pairs in registry that subclass any type in target_types."""
    from .parameterized import Parameterized
    param_targets = tuple(tp for tp in target_types if isinstance(tp, type) and issubclass(tp, Parameterized))
    if not param_targets:
        return []
    return [
        (tag, cls)
        for tag, cls in registry.items()
        if issubclass(cls, param_targets)
    ]


def _normalize_type_tuple(class_spec: t.Any) -> tuple[type, ...]:
    if isinstance(class_spec, tuple):
        return class_spec
    return (class_spec,)


def _check_safe_type_spec(
    p: Parameter,
    class_spec: t.Any,
    registry: Mapping[str, type[Parameterized]],
    *,
    is_instance: bool,
) -> None:
    """Validate that a ClassSelector.class_ or List.item_type is safe under safe=True."""
    from .parameterized import Parameterized
    if not is_instance:
        raise UnsafeserializableException(
            f"Parameter {p.name!r} ({type(p).__name__}) with is_instance=False "
            "cannot be safely serialized (arbitrary class references are disallowed)."
        )
    types = _normalize_type_tuple(class_spec)
    for tp in types:
        if tp in _SAFE_PRIMITIVE_TYPE_OBJECTS:
            continue
        if isinstance(tp, type) and issubclass(tp, Parameterized):
            if not _matching_registry_entries((tp,), registry):
                raise UnsafeserializableException(
                    f"Parameter {p.name!r} references Parameterized class {tp.__name__!r} "
                    "which is not present in the closed registry."
                )
            continue
        raise UnsafeserializableException(
            f"Parameter {p.name!r} ({type(p).__name__}) targets unsafe type {tp!r}."
        )


def _make_reverse_registry(
    reg: Mapping[str, type[Parameterized]],
) -> dict[type[Parameterized], str]:
    reverse_reg: dict[type[Parameterized], str] = {}
    for tag, subcls in reg.items():
        reverse_reg.setdefault(subcls, tag)
    return reverse_reg


_DEF_NAME_UNSAFE_RE = re.compile(r'[^A-Za-z0-9_-]+')


def _make_def_name(
    subcls: type[Parameterized],
    tag: str,
    require_tag: bool,
    def_names: dict[tuple[type[Parameterized], str, bool], str],
) -> str:
    """Return a unique, stable JSON-Pointer-safe ``$defs`` key for ``(subcls, tag, require_tag)``."""
    key = (subcls, tag, require_tag)
    existing = def_names.get(key)
    if existing is not None:
        return existing
    safe_cls = _DEF_NAME_UNSAFE_RE.sub('_', subcls.__name__).strip('_') or 'Parameterized'
    safe_tag = _DEF_NAME_UNSAFE_RE.sub('_', tag).strip('_') or 'tag'
    base = f'{safe_cls}__{safe_tag}'
    used = set(def_names.values())
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f'{base}_{suffix}'
        suffix += 1
    def_names[key] = candidate
    return candidate


def _contains_secret_parameter(
    pobj: Parameterized | type[Parameterized],
    target_cls: type[Parameterized],
    deserialized: Mapping[str, t.Any],
) -> bool:
    """Return True if ``target_cls``, ``pobj``, or any nested Parameterized declares a secret."""
    from .parameterized import Parameterized
    from .parameters import ClassSelector, List as ParamList

    target_params = target_cls.param.objects('existing')
    if any(p.secret for p in target_params.values()):
        return True

    seen: set[int] = set()

    def _walk(obj: t.Any) -> bool:
        if isinstance(obj, Parameterized):
            obj_id = id(obj)
            if obj_id in seen:
                return False
            seen.add(obj_id)
            params = obj.param.objects('existing')
            if any(p.secret for p in params.values()):
                return True
            for pname, p in params.items():
                if isinstance(p, (ClassSelector, ParamList)) and _walk(
                    obj.param.get_value_generator(pname, params)
                ):
                    return True
        elif isinstance(obj, list):
            return any(_walk(item) for item in obj)
        return False

    if isinstance(pobj, type):
        if any(
            _walk(p.default)
            for p in target_params.values()
            if isinstance(p, (ClassSelector, ParamList))
        ):
            return True
    elif _walk(pobj):
        return True
    return any(_walk(val) for val in deserialized.values())


def _check_safe_parameter(
    p: Parameter,
    registry: Mapping[str, type[Parameterized]],
) -> None:
    """
    Fail fast if a serializable parameter is not in the explicit trusted
    built-in safe parameter allowlist under ``safe=True``.

    Uses exact-type matching so custom ``Parameter`` subclasses (which may run
    arbitrary validation or coercion logic) are refused unless opted out with
    ``serializable=False`` or loaded with ``safe=False``.
    """
    from .parameterized import String
    from .parameters import (
        Boolean,
        CalendarDate,
        CalendarDateRange,
        ClassSelector,
        Color,
        Date,
        DateRange,
        Dict as ParamDict,
        Integer,
        List as ParamList,
        ListSelector,
        Magnitude,
        Number,
        NumericTuple,
        ObjectSelector,
        Range,
        Selector,
        Tuple as ParamTuple,
        XYCoordinates,
    )

    ptype = type(p)

    # 1. Exact built-in safe scalar, tuple/range, and dict parameter types.
    if ptype in (
        ParamDict,
        String,
        Boolean,
        Integer,
        CalendarDate,
        Date,
        Magnitude,
        Number,
        Color,
        CalendarDateRange,
        DateRange,
        Range,
        XYCoordinates,
        NumericTuple,
        ParamTuple,
    ):
        return

    # 2. Built-in Selector / ObjectSelector / ListSelector: objects must all be safe primitives.
    if ptype in (ListSelector, Selector, ObjectSelector):
        objs = p.objects
        if objs is None:
            raise UnsafeserializableException(
                f"Parameter {p.name!r} ({ptype.__name__}) has unspecified objects."
            )
        for obj in objs:
            if not _is_safe_scalar(obj):
                raise UnsafeserializableException(
                    f"Parameter {p.name!r} ({ptype.__name__}) contains non-primitive "
                    f"or non-finite option of type {type(obj).__name__!r}."
                )
        return

    # 3. Built-in List: untyped (recursive primitives) or safe primitive / registered Parameterized item_type.
    if ptype is ParamList:
        if not p.is_instance:
            raise UnsafeserializableException(
                f"Parameter {p.name!r} (List) with is_instance=False cannot be safely serialized."
            )
        if p.item_type is not None:
            _check_safe_type_spec(p, p.item_type, registry, is_instance=p.is_instance)
        return

    # 4. Built-in ClassSelector: safe primitive class_ or registered Parameterized subclass(es).
    if ptype is ClassSelector:
        _check_safe_type_spec(p, p.class_, registry, is_instance=p.is_instance)
        return

    # 5. Everything else (DataFrame, Array, Path, Callable, Event, raw Parameter,
    #    Dynamic, custom subclasses) is refused under safe=True.
    raise UnsafeserializableException(
        f"Parameter {p.name!r} of type {ptype.__name__} is not allowed under safe=True. "
        "Mark runtime/non-config parameters with serializable=False to exclude them."
    )


def _make_nullable_schema(schema: dict[str, t.Any]) -> dict[str, t.Any]:
    """Express a JSON Schema subschema as nullable using Draft 2020-12 anyOf."""
    null_schema: dict[str, t.Any] = {'type': 'null'}
    if 'anyOf' in schema and len(schema) == 1:
        options = list(schema['anyOf'])
        if null_schema not in options:
            options.append(null_schema)
        return {'anyOf': options}
    return {'anyOf': [schema, null_schema]}


def _allow_redacted_schema(schema: dict[str, t.Any]) -> dict[str, t.Any]:
    """Allow the redaction marker (``'***'``) in a secret parameter's wire schema."""
    if not schema or schema == {'type': 'string'}:
        return schema
    redacted_schema: dict[str, t.Any] = {'const': REDACTED}
    if 'anyOf' in schema and len(schema) == 1:
        options = list(schema['anyOf'])
        if redacted_schema not in options:
            options.append(redacted_schema)
        return {'anyOf': options}
    return {'anyOf': [schema, redacted_schema]}


def _primitive_types_schema(
    types: tuple[type, ...],
    *,
    exclude_key: str | None = None,
) -> dict[str, t.Any]:
    seen: list[str] = []
    for tp in types:
        jtype = _PRIMITIVE_SCHEMA_TYPES[tp]
        if jtype not in seen:
            seen.append(jtype)

    def _branch(jtype: str) -> dict[str, t.Any]:
        if jtype == 'object' and exclude_key is not None:
            return {'type': 'object', 'not': {'required': [exclude_key]}}
        return {'type': jtype}

    if len(seen) == 1:
        return _branch(seen[0])
    return {'anyOf': [_branch(jt) for jt in seen]}


class DictSerialization(Serialization):
    """
    Safe, dict-native serializer and Draft 2020-12 JSON Schema generator for
    :class:`Parameterized` objects.

    Unlike :class:`JSONSerialization`, :class:`DictSerialization` operates
    directly on native Python dicts/lists/primitives, defaults to ``safe=True``
    (preventing Param's built-in path/URL coercions, arbitrary imports, and
    custom or unsafe parameter descriptors), honors ``serializable=False`` and
    ``secret=True`` Parameter traits, supports closed-registry nested
    :class:`Parameterized` polymorphism, ``exclude_defaults``, configurable
    ``unknown`` field policies, and aggregated :class:`ValidationError`
    reporting.

    Target classes, registered implementations, constructors,
    ``default_factory`` callables, watchers, and ``secret_handler`` /
    ``secret_resolver`` hooks are application code and must be trusted and
    audited by the caller.
    """

    @classmethod
    def _is_default_value(
        cls,
        pobj: Parameterized | type[Parameterized],
        p: Parameter,
        value: t.Any,
        *,
        safe: bool,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
        secret_handler: Callable[[str, t.Any, Parameter], t.Any] | None,
        include_preserved: bool,
    ) -> bool:
        from .parameterized import Comparator, Parameterized

        if isinstance(pobj, type):
            return True

        if p.default_factory is not None:
            return False

        default = p.default
        if isinstance(value, Parameterized) and isinstance(default, Parameterized):
            if value is default:
                return True
            if type(value) is not type(default):
                return False
            return cls.to_dict(
                value,
                safe=safe,
                exclude_defaults=False,
                registry=registry,
                type_key=type_key,
                secret_handler=secret_handler,
                include_preserved=include_preserved,
                _validated_registry=registry,
                _reverse_registry=reverse_registry,
            ) == cls.to_dict(
                default,
                safe=safe,
                exclude_defaults=False,
                registry=registry,
                type_key=type_key,
                secret_handler=secret_handler,
                include_preserved=include_preserved,
                _validated_registry=registry,
                _reverse_registry=reverse_registry,
            )
        return Comparator.is_equal(value, default)

    @classmethod
    def _serialize_nested_parameterized(
        cls,
        val: Parameterized,
        *,
        safe: bool,
        exclude_defaults: bool,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
        secret_handler: Callable[[str, t.Any, Parameter], t.Any] | None,
        include_preserved: bool,
        path: str,
    ) -> dict[str, t.Any]:
        val_cls = type(val)
        if safe:
            if val_cls not in reverse_registry:
                raise UnsafeserializableException(
                    f"Nested Parameterized instance of {val_cls.__name__!r} at {path!r} "
                    "is not in the closed registry."
                )
        tag = reverse_registry.get(val_cls)
        nested = cls.to_dict(
            val,
            safe=safe,
            exclude_defaults=exclude_defaults,
            registry=registry,
            type_key=type_key,
            secret_handler=secret_handler,
            include_preserved=include_preserved,
            _validated_registry=registry,
            _reverse_registry=reverse_registry,
            _active_type_key=type_key if tag is not None else None,
        )
        if tag is not None:
            if type_key in nested:
                raise UnsafeserializableException(
                    f"Serialized nested object at {path!r} contains key {type_key!r}, "
                    "which collides with the active type discriminator."
                )
            return {type_key: tag, **nested}
        return nested

    @classmethod
    def _serialize_value_for_param(
        cls,
        p: Parameter,
        value: t.Any,
        *,
        safe: bool,
        exclude_defaults: bool,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
        secret_handler: Callable[[str, t.Any, Parameter], t.Any] | None,
        include_preserved: bool,
        path: str,
    ) -> t.Any:
        from .parameterized import Parameterized
        from .parameters import (
            CalendarDate,
            CalendarDateRange,
            ClassSelector,
            Date,
            DateRange,
            Dict as ParamDict,
            List as ParamList,
            ListSelector,
            NumericTuple,
            Range,
            Selector,
            Tuple as ParamTuple,
        )

        if _is_rx(value):
            if safe:
                raise UnsafeserializableException(
                    f"Parameter {path!r} holds a reactive expression (rx) which cannot be safely serialized."
                )
            return value

        if value is None:
            return None

        if isinstance(p, CalendarDate):
            if type(value) is dt.date:
                return value.isoformat()
            return _serialize_date_value(value)

        if isinstance(p, Date):
            return _serialize_date_value(value)

        if isinstance(p, CalendarDateRange):
            return [v.isoformat() if type(v) is dt.date else _serialize_date_value(v) for v in value]

        if isinstance(p, DateRange):
            return [_serialize_date_value(v) for v in value]

        if isinstance(p, (Range, NumericTuple)):
            out_nums = []
            for i, item in enumerate(value):
                item = _coerce_numpy_scalar(item)
                if safe and not _is_strict_number(item):
                    raise UnsafeserializableException(
                        f"Element {i} of {path!r} must be a finite number, got {item!r}."
                    )
                out_nums.append(item)
            return out_nums

        if isinstance(p, ParamTuple):
            if safe:
                return [_sanitize_primitive_to_dict(item, f'{path}[{i}]') for i, item in enumerate(value)]
            return list(value)

        if isinstance(p, ParamDict):
            if safe:
                return _sanitize_primitive_to_dict(value, path)
            return copy.deepcopy(value)

        if isinstance(p, ListSelector):
            if safe:
                return [_sanitize_primitive_to_dict(item, f'{path}[{i}]') for i, item in enumerate(value)]
            return list(value)

        if isinstance(p, Selector):
            if safe:
                return _sanitize_primitive_to_dict(value, path)
            return value

        if isinstance(p, ParamList):
            has_mixed_dict = False
            if p.item_type is not None:
                item_types = _normalize_type_tuple(p.item_type)
                has_mixed_dict = (
                    dict in item_types
                    and bool(_matching_registry_entries(item_types, registry))
                )
            result_list: list[t.Any] = []
            for i, item in enumerate(value):
                item_path = f'{path}[{i}]'
                if isinstance(item, Parameterized):
                    result_list.append(
                        cls._serialize_nested_parameterized(
                            item,
                            safe=safe,
                            exclude_defaults=exclude_defaults,
                            registry=registry,
                            reverse_registry=reverse_registry,
                            type_key=type_key,
                            secret_handler=secret_handler,
                            include_preserved=include_preserved,
                            path=item_path,
                        )
                    )
                elif safe:
                    if has_mixed_dict and isinstance(item, dict) and type_key in item:
                        raise UnsafeserializableException(
                            f"Plain dict at {item_path!r} cannot contain discriminator key "
                            f"{type_key!r} when mixed with registered Parameterized types."
                        )
                    result_list.append(_sanitize_primitive_to_dict(item, item_path))
                else:
                    result_list.append(item)
            return result_list

        if isinstance(p, ClassSelector):
            if isinstance(value, Parameterized):
                return cls._serialize_nested_parameterized(
                    value,
                    safe=safe,
                    exclude_defaults=exclude_defaults,
                    registry=registry,
                    reverse_registry=reverse_registry,
                    type_key=type_key,
                    secret_handler=secret_handler,
                    include_preserved=include_preserved,
                    path=path,
                )
            if safe:
                target_types = _normalize_type_tuple(p.class_)
                has_mixed_dict = (
                    dict in target_types
                    and bool(_matching_registry_entries(target_types, registry))
                )
                if has_mixed_dict and isinstance(value, dict) and type_key in value:
                    raise UnsafeserializableException(
                        f"Plain dict at {path!r} cannot contain discriminator key "
                        f"{type_key!r} when mixed with registered Parameterized types."
                    )
                return _sanitize_primitive_to_dict(value, path)
            return p.serialize(value)

        if safe:
            return _sanitize_primitive_to_dict(value, path)
        return p.serialize(value)

    @classmethod
    def to_dict(
        cls,
        pobj: Parameterized | type[Parameterized],
        *,
        safe: bool = True,
        subset: Iterable[str] | None = None,
        exclude_defaults: bool = False,
        registry: Mapping[str, type[Parameterized]] | None = None,
        type_key: str = 'type',
        secret_handler: Callable[[str, t.Any, Parameter], t.Any] | None = None,
        include_preserved: bool = True,
        _validated_registry: dict[str, type[Parameterized]] | None = None,
        _reverse_registry: dict[type[Parameterized], str] | None = None,
        _active_type_key: str | None = None,
    ) -> dict[str, t.Any]:
        """
        Serialize a Parameterized instance or class to a plain Python dict.

        Auto-generated instance names are omitted since they are not configuration.
        """
        from ._utils import Skip, _is_auto_name

        if _validated_registry is not None:
            reg = _validated_registry
            reverse_reg = (
                _reverse_registry
                if _reverse_registry is not None
                else _make_reverse_registry(reg)
            )
        else:
            reg = _validate_registry(registry, type_key)
            reverse_reg = _make_reverse_registry(reg)

        target_cls = pobj if isinstance(pobj, type) else type(pobj)
        model_required: frozenset[str] = getattr(target_cls, '_model_required', frozenset())
        params = t.cast('t.Any', pobj).param
        all_params = params.objects('existing')
        subset_set = set(subset) if subset is not None else None
        out: dict[str, t.Any] = {}

        for name, p in all_params.items():
            if subset_set is not None and name not in subset_set:
                continue
            if not p.serializable:
                continue
            if safe:
                _check_safe_parameter(p, reg)

            value = params.get_value_generator(name)

            if (
                name == 'name' and not isinstance(pobj, type) and isinstance(value, str)
                and _is_auto_name(type(pobj).__name__, value)
            ):
                continue

            if (
                exclude_defaults
                and name not in model_required
                and cls._is_default_value(
                    pobj,
                    p,
                    value,
                    safe=safe,
                    registry=reg,
                    reverse_registry=reverse_reg,
                    type_key=type_key,
                    secret_handler=secret_handler,
                    include_preserved=include_preserved,
                )
            ):
                continue

            if p.secret:
                if secret_handler is not None:
                    handled = secret_handler(name, value, p)
                    if handled is Skip:
                        continue
                    out[name] = (
                        _sanitize_primitive_to_dict(handled, name)
                        if safe
                        else handled
                    )
                else:
                    out[name] = None if value is None else REDACTED
                continue

            out[name] = cls._serialize_value_for_param(
                p,
                value,
                safe=safe,
                exclude_defaults=exclude_defaults,
                registry=reg,
                reverse_registry=reverse_reg,
                type_key=type_key,
                secret_handler=secret_handler,
                include_preserved=include_preserved,
                path=name,
            )

        if include_preserved and subset_set is None and not isinstance(pobj, type):
            unknown_vals = getattr(pobj._param__private, 'unknown_values', None)
            if unknown_vals:
                for k, v in unknown_vals.items():
                    if type(k) is not str:
                        raise UnsafeserializableException(
                            f"Preserved key {k!r} on {target_cls.__name__} must be a str, "
                            f"got {type(k).__name__}."
                        )
                    if k in all_params:
                        raise UnsafeserializableException(
                            f"Preserved unknown key {k!r} collides with declared parameter "
                            f"{k!r} on {target_cls.__name__}."
                        )
                    if k == _active_type_key or (reg and k == type_key):
                        raise UnsafeserializableException(
                            f"Preserved unknown key {k!r} collides with active type "
                            f"discriminator {type_key!r} on {target_cls.__name__}."
                        )
                    out[k] = _sanitize_primitive_to_dict(v, k) if safe else copy.deepcopy(v)

        return out

    @classmethod
    def _peek_nested_target_class(
        cls,
        raw_val: Mapping[t.Any, t.Any],
        target_types: tuple[type, ...],
        registry: dict[str, type[Parameterized]],
        type_key: str,
        *,
        has_plain_dict: bool,
        safe: bool,
    ) -> type[Parameterized] | None:
        from .parameterized import Parameterized
        if has_plain_dict and type_key not in raw_val:
            return None
        matching = _matching_registry_entries(target_types, registry)
        if not matching:
            if not safe and not has_plain_dict:
                param_targets = [
                    tp for tp in target_types if isinstance(tp, type) and issubclass(tp, Parameterized)
                ]
                if len(param_targets) == 1:
                    return param_targets[0]
            return None
        if type_key in raw_val:
            tag = raw_val[type_key]
            if type(tag) is str and tag in registry:
                candidate = registry[tag]
                if any(issubclass(candidate, tp) for tp in target_types):
                    return candidate
            return None
        if not has_plain_dict and len(matching) == 1:
            return matching[0][1]
        return None

    @classmethod
    def _matches_existing_item_serialized(
        cls,
        existing_item: Parameterized,
        raw_mapping: Mapping[t.Any, t.Any],
        *,
        safe: bool,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
    ) -> bool:
        from ._utils import _is_auto_name
        try:
            full = cls.to_dict(
                existing_item,
                safe=safe,
                exclude_defaults=False,
                registry=registry,
                type_key=type_key,
                secret_handler=None,
                include_preserved=True,
                _validated_registry=registry,
                _reverse_registry=reverse_registry,
            )
            minimal = cls.to_dict(
                existing_item,
                safe=safe,
                exclude_defaults=True,
                registry=registry,
                type_key=type_key,
                secret_handler=None,
                include_preserved=True,
                _validated_registry=registry,
                _reverse_registry=reverse_registry,
            )
        except Exception:
            return False

        item_cls_name = type(existing_item).__name__
        incoming: dict[t.Any, t.Any] = {}
        for k, v in raw_mapping.items():
            if k == type_key:
                continue
            if k == 'name' and isinstance(v, str) and _is_auto_name(item_cls_name, v):
                continue
            incoming[k] = v

        for k, v in incoming.items():
            if k not in full or full[k] != v:
                return False
        for k in minimal:
            if k not in incoming:
                return False
        return True

    @classmethod
    def _resolve_list_existing_candidates(
        cls,
        existing_list: t.Any,
        raw_list: list[t.Any],
        param_types: tuple[type, ...],
        *,
        has_plain_dict: bool,
        safe: bool,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
    ) -> list[Parameterized | None]:
        from .parameterized import Parameterized
        n = len(raw_list)
        if not isinstance(existing_list, list) or len(existing_list) != n:
            return [None] * n

        target_classes: list[type[Parameterized] | None] = [
            cls._peek_nested_target_class(
                elem, param_types, registry, type_key,
                has_plain_dict=has_plain_dict, safe=safe,
            )
            if isinstance(elem, Mapping)
            else None
            for elem in raw_list
        ]

        # Allow positional matching when a class appears uniquely in both
        # lists at the same index, or when an element matches its existing
        # serialized state at the same index.
        existing_counts: dict[type[Parameterized], int] = {}
        for ex in existing_list:
            if isinstance(ex, Parameterized):
                existing_counts[type(ex)] = existing_counts.get(type(ex), 0) + 1
        incoming_counts: dict[type[Parameterized], int] = {}
        for tcls in target_classes:
            if tcls is not None:
                incoming_counts[tcls] = incoming_counts.get(tcls, 0) + 1

        candidates: list[Parameterized | None] = [None] * n
        for i, elem in enumerate(raw_list):
            ex = existing_list[i]
            tcls = target_classes[i]
            if not isinstance(ex, Parameterized) or tcls is not type(ex):
                continue
            if (
                existing_counts.get(tcls, 0) == 1
                and incoming_counts.get(tcls, 0) == 1
            ) or (
                isinstance(elem, Mapping)
                and cls._matches_existing_item_serialized(
                    ex,
                    elem,
                    safe=safe,
                    registry=registry,
                    reverse_registry=reverse_registry,
                    type_key=type_key,
                )
            ):
                candidates[i] = ex
        return candidates

    @classmethod
    def _resolve_nested_parameterized(
        cls,
        raw_val: t.Any,
        target_types: tuple[type, ...],
        *,
        loc: tuple[str | int, ...],
        safe: bool,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        secret_resolver: Callable[[str, t.Any, Parameter], t.Any] | None,
        errors: list[dict[str, t.Any]],
        require_tag: bool = False,
        existing_for_secrets: Parameterized | None = None,
        require_existing_for_redacted: bool = False,
    ) -> Parameterized | None:
        if not isinstance(raw_val, Mapping):
            _add_error(errors, loc, f'Expected a mapping for nested object, got {type(raw_val).__name__}.', 'type_error')
            return None

        matching = _matching_registry_entries(target_types, registry)
        if not matching:
            # In safe=True, _check_safe_type_spec already refused unregistered
            # Parameterized targets; this branch handles safe=False fallback.
            from .parameterized import Parameterized
            param_targets = [tp for tp in target_types if isinstance(tp, type) and issubclass(tp, Parameterized)]
            if len(param_targets) == 1:
                target_cls: type[Parameterized] = param_targets[0]
                nested_data = dict(raw_val)
            else:
                _add_error(errors, loc, 'Cannot resolve nested Parameterized class without registry.', 'unregistered_type')
                return None
        else:
            if type_key in raw_val:
                tag = raw_val[type_key]
                if type(tag) is not str or tag not in registry:
                    _add_error(
                        errors, (*loc, type_key),
                        (
                            f'Unknown registry type {tag!r}. '
                            f'Allowed types: {sorted(tag_ for tag_, _ in matching)!r}.'
                        ),
                        'unknown_registry_type',
                    )
                    return None
                candidate = registry[tag]
                if not any(issubclass(candidate, tp) for tp in target_types):
                    _add_error(
                        errors, (*loc, type_key),
                        (
                            f'Registry type {tag!r} ({candidate.__name__}) is not a valid '
                            f'subclass for this parameter.'
                        ),
                        'type_error',
                    )
                    return None
                target_cls = candidate
                nested_data = dict(raw_val)
                nested_data.pop(type_key, None)
            elif not require_tag and len(matching) == 1:
                target_cls = matching[0][1]
                nested_data = dict(raw_val)
            else:
                _add_error(
                    errors, (*loc, type_key),
                    (
                        f'Missing required type discriminator {type_key!r}. '
                        f'Allowed types: {sorted(tag_ for tag_, _ in matching)!r}.'
                    ),
                    'missing_type',
                )
                return None

        matched_existing = (
            existing_for_secrets
            if existing_for_secrets is not None and type(existing_for_secrets) is target_cls
            else None
        )

        try:
            return cls._from_dict_internal(
                target_cls,
                nested_data,
                safe=safe,
                subset=None,
                registry=registry,
                reverse_registry=reverse_registry,
                type_key=type_key,
                unknown=unknown,
                secret_resolver=secret_resolver,
                existing_for_secrets=matched_existing,
                require_existing_for_redacted=require_existing_for_redacted,
            )
        except ValidationError as exc:
            for sub_err in exc.errors:
                _add_error(errors, (*loc, *sub_err['loc']), sub_err['reason'], sub_err['code'])
            return None

    @classmethod
    def _deserialize_mapping_or_nested(
        cls,
        raw_mapping: Mapping[t.Any, t.Any],
        param_types: tuple[type, ...],
        prim_types: tuple[type, ...],
        *,
        loc: tuple[str | int, ...],
        safe: bool,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        secret_resolver: Callable[[str, t.Any, Parameter], t.Any] | None,
        errors: list[dict[str, t.Any]],
        existing_for_secrets: Parameterized | None = None,
        require_existing_for_redacted: bool = False,
    ) -> tuple[bool, t.Any]:
        """
        Shared rule for mappings in ``ClassSelector`` and ``List(item_type=...)``.

        When a plain ``dict`` branch coexists with registered ``Parameterized``
        types, tagged mappings (containing ``type_key``) are reserved for
        registered objects and untagged mappings deserialize as plain dicts.
        """
        err_before = len(errors)
        has_plain_dict = dict in prim_types
        if has_plain_dict:
            has_registry_entries = bool(_matching_registry_entries(param_types, registry))
            if type_key not in raw_mapping or (not safe and not has_registry_entries):
                if safe:
                    cleaned = _validate_primitive_from_dict(dict(raw_mapping), loc, errors)
                    return (len(errors) == err_before), cleaned
                return True, copy.deepcopy(dict(raw_mapping))

        resolved = cls._resolve_nested_parameterized(
            raw_mapping,
            param_types,
            loc=loc,
            safe=safe,
            registry=registry,
            reverse_registry=reverse_registry,
            type_key=type_key,
            unknown=unknown,
            secret_resolver=secret_resolver,
            errors=errors,
            require_tag=has_plain_dict,
            existing_for_secrets=existing_for_secrets,
            require_existing_for_redacted=require_existing_for_redacted,
        )
        if len(errors) > err_before:
            return False, None
        return True, resolved

    @classmethod
    def _deserialize_value_for_param(
        cls,
        p: Parameter,
        raw_val: t.Any,
        *,
        loc: tuple[str | int, ...],
        safe: bool,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        secret_resolver: Callable[[str, t.Any, Parameter], t.Any] | None,
        errors: list[dict[str, t.Any]],
        existing_value: t.Any = None,
        has_existing_context: bool = False,
    ) -> tuple[bool, t.Any]:
        """
        Deserialize and validate a single parameter value without mutating
        live Parameter descriptors.

        Returns ``(ok, value)``. On failure appends one or more entries to
        ``errors`` and returns ``(False, None)``.
        """
        from .parameterized import Parameterized, String
        from .parameters import (
            Boolean,
            CalendarDate,
            CalendarDateRange,
            ClassSelector,
            Color,
            Date,
            DateRange,
            Dict as ParamDict,
            Integer,
            List as ParamList,
            ListSelector,
            Magnitude,
            Number,
            NumericTuple,
            Range,
            Selector,
            Tuple as ParamTuple,
        )

        if safe and _is_rx(raw_val):
            _add_error(errors, loc, 'Reactive expression (rx) is not allowed in safe deserialization.', 'unsafe_value')
            return False, None

        if raw_val is None:
            if p.allow_None or (isinstance(p, Selector) and not isinstance(p, ListSelector) and None in p.objects):
                return True, None
            _add_error(errors, loc, f"Parameter {p.name!r} does not allow None.", 'value_error')
            return False, None

        err_start = len(errors)

        if isinstance(p, Boolean):
            if not isinstance(raw_val, bool):
                _add_error(errors, loc, f'Expected a boolean, got {type(raw_val).__name__}.', 'type_error')
                return False, None
            parsed: t.Any = raw_val

        elif isinstance(p, Integer):
            if not _is_strict_int(raw_val):
                _add_error(errors, loc, f'Expected an integer, got {type(raw_val).__name__}.', 'type_error')
                return False, None
            parsed = raw_val

        elif isinstance(p, CalendarDate):
            try:
                parsed = _deserialize_date_value(raw_val, calendar_only=True)
            except (TypeError, ValueError) as exc:
                _add_error(errors, loc, str(exc), 'type_error' if isinstance(exc, TypeError) else 'value_error')
                return False, None

        elif isinstance(p, Date):
            try:
                parsed = _deserialize_date_value(raw_val, calendar_only=False)
            except (TypeError, ValueError) as exc:
                _add_error(errors, loc, str(exc), 'type_error' if isinstance(exc, TypeError) else 'value_error')
                return False, None

        elif isinstance(p, (Magnitude, Number)):
            if not _is_strict_number(raw_val, allow_nonfinite=True):
                _add_error(errors, loc, f'Expected a number, got {type(raw_val).__name__}.', 'type_error')
                return False, None
            if safe and isinstance(raw_val, float) and not math.isfinite(raw_val):
                _add_error(
                    errors, loc,
                    'Non-finite float values (NaN, Infinity) are not allowed in safe deserialization.',
                    'value_error',
                )
                return False, None
            parsed = raw_val

        elif isinstance(p, (String, Color)):
            if not isinstance(raw_val, str):
                _add_error(errors, loc, f'Expected a string, got {type(raw_val).__name__}.', 'type_error')
                return False, None
            parsed = raw_val

        elif isinstance(p, CalendarDateRange):
            if not isinstance(raw_val, (list, tuple)) or len(raw_val) != 2:
                _add_error(errors, loc, 'Expected a 2-element list of ISO-8601 date strings.', 'type_error')
                return False, None
            items_cd: list[t.Any] = []
            for i, elem in enumerate(raw_val):
                try:
                    items_cd.append(_deserialize_date_value(elem, calendar_only=True))
                except (TypeError, ValueError) as exc:
                    _add_error(errors, (*loc, i), str(exc), 'type_error' if isinstance(exc, TypeError) else 'value_error')
            if len(errors) > err_start:
                return False, None
            parsed = tuple(items_cd)

        elif isinstance(p, DateRange):
            if not isinstance(raw_val, (list, tuple)) or len(raw_val) != 2:
                _add_error(errors, loc, 'Expected a 2-element list of ISO-8601 date/datetime strings.', 'type_error')
                return False, None
            items_d: list[t.Any] = []
            for i, elem in enumerate(raw_val):
                try:
                    items_d.append(_deserialize_date_value(elem, calendar_only=False))
                except (TypeError, ValueError) as exc:
                    _add_error(errors, (*loc, i), str(exc), 'type_error' if isinstance(exc, TypeError) else 'value_error')
            if len(errors) > err_start:
                return False, None
            parsed = tuple(items_d)

        elif isinstance(p, (Range, NumericTuple)):
            if not isinstance(raw_val, (list, tuple)):
                _add_error(errors, loc, f'Expected a list of numbers, got {type(raw_val).__name__}.', 'type_error')
                return False, None
            for i, elem in enumerate(raw_val):
                if not _is_strict_number(elem, allow_nonfinite=True):
                    _add_error(errors, (*loc, i), f'Expected a number, got {type(elem).__name__}.', 'type_error')
                elif safe and isinstance(elem, float) and not math.isfinite(elem):
                    _add_error(
                        errors, (*loc, i),
                        'Non-finite float values (NaN, Infinity) are not allowed in safe deserialization.',
                        'value_error',
                    )
            if len(errors) > err_start:
                return False, None
            parsed = tuple(raw_val)

        elif isinstance(p, ParamTuple):
            if not isinstance(raw_val, (list, tuple)):
                _add_error(errors, loc, f'Expected a list, got {type(raw_val).__name__}.', 'type_error')
                return False, None
            if safe:
                cleaned_tuple = [
                    _validate_primitive_from_dict(elem, (*loc, i), errors)
                    for i, elem in enumerate(raw_val)
                ]
                if len(errors) > err_start:
                    return False, None
                parsed = tuple(cleaned_tuple)
            else:
                parsed = tuple(raw_val)

        elif isinstance(p, ParamDict):
            if not isinstance(raw_val, dict):
                _add_error(errors, loc, f'Expected a dict, got {type(raw_val).__name__}.', 'type_error')
                return False, None
            if safe:
                parsed = _validate_primitive_from_dict(raw_val, loc, errors)
                if len(errors) > err_start:
                    return False, None
            else:
                parsed = copy.deepcopy(raw_val)

        elif isinstance(p, ListSelector):
            if not isinstance(raw_val, list):
                _add_error(errors, loc, f'Expected a list, got {type(raw_val).__name__}.', 'type_error')
                return False, None
            cleaned_ls: list[t.Any] = []
            for i, elem in enumerate(raw_val):
                if safe and not _is_safe_scalar(elem):
                    if isinstance(elem, float) and not math.isfinite(elem):
                        _add_error(
                            errors, (*loc, i),
                            'Non-finite float values (NaN, Infinity) are not allowed in safe deserialization.',
                            'value_error',
                        )
                    else:
                        _add_error(
                            errors, (*loc, i),
                            f'Expected a primitive value, got {type(elem).__name__}.',
                            'unsafe_value',
                        )
                    continue
                if p.check_on_set and not _strict_in_objects(elem, p.objects):
                    _add_error(
                        errors, (*loc, i),
                        f'Value {elem!r} is not in allowed options {list(p.objects)!r}.',
                        'value_error',
                    )
                    continue
                cleaned_ls.append(elem)
            if len(errors) > err_start:
                return False, None
            parsed = cleaned_ls

        elif isinstance(p, Selector):
            if safe and not _is_safe_scalar(raw_val):
                if isinstance(raw_val, float) and not math.isfinite(raw_val):
                    _add_error(
                        errors, loc,
                        'Non-finite float values (NaN, Infinity) are not allowed in safe deserialization.',
                        'value_error',
                    )
                else:
                    _add_error(
                        errors, loc,
                        f'Expected a primitive value, got {type(raw_val).__name__}.',
                        'unsafe_value',
                    )
                return False, None
            if p.check_on_set and not _strict_in_objects(raw_val, p.objects):
                _add_error(errors, loc, f'Value {raw_val!r} is not in allowed options {list(p.objects)!r}.', 'value_error')
                return False, None
            parsed = raw_val

        elif isinstance(p, ParamList):
            if not isinstance(raw_val, list):
                _add_error(errors, loc, f'Expected a list, got {type(raw_val).__name__}.', 'type_error')
                return False, None
            if p.item_type is None:
                if safe:
                    parsed = _validate_primitive_from_dict(raw_val, loc, errors)
                    if len(errors) > err_start:
                        return False, None
                else:
                    parsed = list(raw_val)
            else:
                item_types = _normalize_type_tuple(p.item_type)
                param_types = tuple(
                    tp for tp in item_types if isinstance(tp, type) and issubclass(tp, Parameterized)
                )
                prim_types = tuple(tp for tp in item_types if tp in _SAFE_PRIMITIVE_TYPE_OBJECTS)
                existing_candidates: list[Parameterized | None] = (
                    cls._resolve_list_existing_candidates(
                        existing_value,
                        raw_val,
                        param_types,
                        has_plain_dict=(dict in prim_types),
                        safe=safe,
                        registry=registry,
                        reverse_registry=reverse_registry,
                        type_key=type_key,
                    )
                    if (has_existing_context and param_types)
                    else [None] * len(raw_val)
                )
                parsed_items: list[t.Any] = []
                for i, elem in enumerate(raw_val):
                    item_loc = (*loc, i)
                    if param_types and isinstance(elem, Mapping):
                        ok_item, resolved_item = cls._deserialize_mapping_or_nested(
                            elem,
                            param_types,
                            prim_types,
                            loc=item_loc,
                            safe=safe,
                            registry=registry,
                            reverse_registry=reverse_registry,
                            type_key=type_key,
                            unknown=unknown,
                            secret_resolver=secret_resolver,
                            errors=errors,
                            existing_for_secrets=existing_candidates[i],
                            require_existing_for_redacted=has_existing_context,
                        )
                        if ok_item:
                            parsed_items.append(resolved_item)
                    elif prim_types:
                        if not _matches_primitive_type(elem, prim_types):
                            _add_error(
                                errors, item_loc,
                                (
                                    f'Expected item of type {tuple(tp.__name__ for tp in item_types)!r}, '
                                    f'got {type(elem).__name__}.'
                                ),
                                'type_error',
                            )
                        elif safe:
                            parsed_items.append(_validate_primitive_from_dict(elem, item_loc, errors))
                        else:
                            parsed_items.append(elem)
                    elif param_types:
                        _add_error(
                            errors, item_loc,
                            f'Expected a mapping for nested object, got {type(elem).__name__}.',
                            'type_error',
                        )
                    else:
                        parsed_items.append(elem)
                if len(errors) > err_start:
                    return False, None
                parsed = parsed_items

        elif isinstance(p, ClassSelector):
            target_types = _normalize_type_tuple(p.class_)
            param_types = tuple(
                tp for tp in target_types if isinstance(tp, type) and issubclass(tp, Parameterized)
            )
            prim_types = tuple(tp for tp in target_types if tp in _SAFE_PRIMITIVE_TYPE_OBJECTS)
            if param_types and isinstance(raw_val, Mapping):
                ok_nested, resolved = cls._deserialize_mapping_or_nested(
                    raw_val,
                    param_types,
                    prim_types,
                    loc=loc,
                    safe=safe,
                    registry=registry,
                    reverse_registry=reverse_registry,
                    type_key=type_key,
                    unknown=unknown,
                    secret_resolver=secret_resolver,
                    errors=errors,
                    existing_for_secrets=(
                        existing_value
                        if has_existing_context and isinstance(existing_value, Parameterized)
                        else None
                    ),
                    require_existing_for_redacted=has_existing_context,
                )
                if not ok_nested or len(errors) > err_start:
                    return False, None
                parsed = resolved
            elif prim_types and _matches_primitive_type(raw_val, prim_types):
                if safe:
                    parsed = _validate_primitive_from_dict(raw_val, loc, errors)
                    if len(errors) > err_start:
                        return False, None
                else:
                    parsed = raw_val
            elif not safe:
                try:
                    parsed = p.deserialize(raw_val)
                except Exception as exc:
                    _add_error(errors, loc, str(exc), 'value_error')
                    return False, None
            else:
                expected_names = ', '.join(tp.__name__ for tp in target_types)
                _add_error(
                    errors, loc,
                    f'Expected value matching ({expected_names}), got {type(raw_val).__name__}.',
                    'type_error',
                )
                return False, None

        else:
            # Unsafe mode fallback for DataFrame, Array, Bytes, etc.
            try:
                parsed = p.deserialize(raw_val)
            except Exception as exc:
                _add_error(errors, loc, str(exc), 'value_error')
                return False, None

        # Validate without invoking mutating Selector._ensure_value_is_in_objects
        # on live descriptors; any option insertion is deferred to assignment.
        try:
            if isinstance(p, ListSelector):
                p._validate_type(parsed)
                if p.check_on_set:
                    p._validate_value(parsed)
            elif isinstance(p, Selector):
                if p.check_on_set:
                    p._validate_value(parsed)
            else:
                p._validate(parsed)
        except (ValueError, TypeError) as exc:
            _add_error(errors, loc, str(exc), 'type_error' if isinstance(exc, TypeError) else 'value_error')
            return False, None

        return True, parsed

    @classmethod
    def _validate_dict(
        cls,
        pobj: Parameterized | type[Parameterized],
        data: Mapping[str, t.Any],
        *,
        safe: bool,
        subset: Iterable[str] | None,
        registry: Mapping[str, type[Parameterized]] | None,
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        secret_resolver: Callable[[str, t.Any, Parameter], t.Any] | None,
        _validated_registry: dict[str, type[Parameterized]] | None = None,
        _reverse_registry: dict[type[Parameterized], str] | None = None,
        _existing_for_secrets: Parameterized | None = None,
        _require_existing_for_redacted: bool = False,
    ) -> tuple[type[Parameterized], dict[str, t.Any], dict[str, t.Any]]:
        """
        Validate ``data`` against ``pobj`` without modifying it.

        Returns ``(target_cls, deserialized, preserved)`` or raises an
        aggregated :class:`ValidationError`.
        """
        from ._utils import _is_auto_name
        from .parameterized import Comparator, Parameterized

        if unknown not in ('error', 'ignore', 'preserve'):
            raise ValueError(
                f"unknown must be one of 'error', 'ignore', or 'preserve', got {unknown!r}."
            )

        if _validated_registry is not None:
            reg = _validated_registry
            reverse_reg = (
                _reverse_registry
                if _reverse_registry is not None
                else _make_reverse_registry(reg)
            )
        else:
            reg = _validate_registry(registry, type_key)
            reverse_reg = _make_reverse_registry(reg)

        if isinstance(pobj, type) and issubclass(pobj, Parameterized):
            is_instance = False
            base_cls: type[Parameterized] = pobj
        else:
            is_instance = True
            base_cls = type(pobj)

        if not isinstance(data, Mapping):
            raise ValidationError(
                [{'loc': (), 'reason': f'Expected a mapping, got {type(data).__name__}.', 'code': 'type_error'}],
                cls_name=base_cls.__name__,
            )

        target_cls = base_cls
        working_data = dict(data)
        errors: list[dict[str, t.Any]] = []

        # Top-level polymorphic dispatch when registry is supplied and type_key is present.
        if reg and type_key in working_data and type_key not in base_cls.param:
            tag = working_data.pop(type_key)
            if not is_instance:
                if type(tag) is not str or tag not in reg:
                    raise ValidationError(
                        [{'loc': (type_key,), 'reason': f'Unknown registry type {tag!r}.', 'code': 'unknown_registry_type'}],
                        cls_name=base_cls.__name__,
                    )
                candidate = reg[tag]
                if not issubclass(candidate, base_cls):
                    raise ValidationError(
                        [{
                            'loc': (type_key,),
                            'reason': (
                                f'Registry type {tag!r} ({candidate.__name__}) is not a '
                                f'subclass of {base_cls.__name__}.'
                            ),
                            'code': 'type_error',
                        }],
                        cls_name=base_cls.__name__,
                    )
                target_cls = candidate
            elif type(tag) is not str or reg.get(tag) is not target_cls:
                _add_error(
                    errors, (type_key,),
                    f'Registry type {tag!r} does not match instance class {target_cls.__name__}.',
                    'type_error',
                )

        params_obj = t.cast('t.Any', pobj).param if is_instance else target_cls.param
        all_params = params_obj.objects('existing')
        subset_set = set(subset) if subset is not None else None

        serializable_params: dict[str, Parameter] = {}
        for name, p in all_params.items():
            if subset_set is not None and name not in subset_set:
                continue
            if not p.serializable:
                continue
            if safe:
                _check_safe_parameter(p, reg)
            serializable_params[name] = p

        # Check required fields on param.Model subclasses when constructing.
        if not is_instance:
            model_required: frozenset[str] = getattr(target_cls, '_model_required', frozenset())
            for req_name in sorted(model_required):
                if req_name in serializable_params and req_name not in working_data:
                    _add_error(errors, (req_name,), f'Missing required parameter {req_name!r}.', 'missing_field')

        deserialized: dict[str, t.Any] = {}
        preserved: dict[str, t.Any] = {}
        existing_source = (
            pobj if is_instance else _existing_for_secrets
        )
        has_existing_context = is_instance or _existing_for_secrets is not None or _require_existing_for_redacted

        for key, raw_val in working_data.items():
            # Validate object keys before unknown handling so non-string keys
            # (e.g. YAML null/int keys) never raise raw TypeError or get preserved.
            if type(key) is not str:
                _add_error(
                    errors, (str(key),),
                    f'Object key must be a string, got {type(key).__name__}.',
                    'type_error',
                )
                continue

            if key not in serializable_params:
                if key in all_params:
                    # Declared parameter excluded by serializable=False or subset:
                    # never preserve it into unknown_values.
                    if unknown == 'error':
                        reason = (
                            f'Parameter {key!r} is not serializable on {target_cls.__name__}.'
                            if not all_params[key].serializable
                            else f'Parameter {key!r} is not in the allowed subset for {target_cls.__name__}.'
                        )
                        _add_error(errors, (key,), reason, 'unknown_field')
                    continue
                if unknown == 'error':
                    _add_error(
                        errors, (key,),
                        f'Unknown parameter {key!r} for {target_cls.__name__}.',
                        'unknown_field',
                    )
                elif unknown == 'preserve':
                    if safe:
                        err_before = len(errors)
                        cleaned_extra = _validate_primitive_from_dict(raw_val, (key,), errors)
                        if len(errors) == err_before:
                            preserved[key] = cleaned_extra
                    else:
                        preserved[key] = copy.deepcopy(raw_val)
                continue

            # Auto-generated names (e.g. from another instance's to_dict) are
            # not configuration; applying them would trip the constant check.
            if (
                is_instance and key == 'name' and isinstance(raw_val, str)
                and _is_auto_name(target_cls.__name__, raw_val)
            ):
                continue

            p = serializable_params[key]

            if p.secret:
                if secret_resolver is not None:
                    try:
                        raw_val = secret_resolver(key, raw_val, p)
                    except Exception as exc:
                        _add_error(
                            errors, (key,),
                            f'Failed to resolve secret {key!r} ({type(exc).__name__}).',
                            'secret_error',
                        )
                        continue
                # The redaction marker from to_dict() carries no value:
                # - on top-level instance update, skip to keep the live value;
                # - on nested update with an unambiguous matching child, carry
                #   over that child's live value;
                # - on nested update without a matching child, reject rather than
                #   silently falling back to the default;
                # - on fresh class construction, skip to use the default.
                if type(raw_val) is str and raw_val == REDACTED:
                    if is_instance:
                        continue
                    if _existing_for_secrets is not None:
                        if not p.readonly:
                            deserialized[key] = getattr(_existing_for_secrets, key)
                        continue
                    if _require_existing_for_redacted:
                        _add_error(
                            errors, (key,),
                            f'Cannot preserve redacted secret {key!r} without an unambiguous matching existing instance.',
                            'secret_error',
                        )
                        continue
                    continue

            err_before = len(errors)
            existing_field_val = (
                getattr(existing_source, key)
                if existing_source is not None and not isinstance(existing_source, type)
                else None
            )
            ok, parsed = cls._deserialize_value_for_param(
                p,
                raw_val,
                loc=(key,),
                safe=safe,
                registry=reg,
                reverse_registry=reverse_reg,
                type_key=type_key,
                unknown=unknown,
                secret_resolver=secret_resolver,
                errors=errors,
                existing_value=existing_field_val,
                has_existing_context=has_existing_context,
            )
            if p.secret:
                _redact_secret_errors(errors, err_before, key)
            if not ok:
                continue

            if p.readonly:
                current = getattr(pobj, key) if is_instance else p.default
                if Comparator.is_equal(parsed, current):
                    continue
                _add_error(errors, (key,), f'Read-only parameter {key!r} cannot be modified.', 'readonly')
                continue

            if is_instance and p.constant:
                current = getattr(pobj, key)
                if Comparator.is_equal(parsed, current):
                    continue
                _add_error(
                    errors, (key,),
                    f'Constant parameter {key!r} cannot be modified on an existing instance.',
                    'constant',
                )
                continue

            deserialized[key] = parsed

        if errors:
            raise ValidationError(errors, cls_name=target_cls.__name__)
        return target_cls, deserialized, preserved

    @classmethod
    def _from_dict_internal(
        cls,
        pobj: Parameterized | type[Parameterized],
        data: Mapping[str, t.Any],
        *,
        safe: bool,
        subset: Iterable[str] | None,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        secret_resolver: Callable[[str, t.Any, Parameter], t.Any] | None,
        existing_for_secrets: Parameterized | None = None,
        require_existing_for_redacted: bool = False,
    ) -> t.Any:
        target_cls, deserialized, preserved = cls._validate_dict(
            pobj,
            data,
            safe=safe,
            subset=subset,
            registry=registry,
            type_key=type_key,
            unknown=unknown,
            secret_resolver=secret_resolver,
            _validated_registry=registry,
            _reverse_registry=reverse_registry,
            _existing_for_secrets=existing_for_secrets,
            _require_existing_for_redacted=require_existing_for_redacted,
        )
        if not isinstance(pobj, type):
            if deserialized:
                sensitive_err: ValidationError | None = None
                try:
                    t.cast('t.Any', pobj).param.update(deserialized)
                except Exception as exc:
                    has_sensitive = (
                        secret_resolver is not None
                        or _contains_secret_parameter(pobj, target_cls, deserialized)
                    )
                    if has_sensitive:
                        sensitive_err = ValidationError(
                            [{
                                'loc': (),
                                'reason': f'Failed to update {target_cls.__name__} ({type(exc).__name__}).',
                                'code': 'type_error' if isinstance(exc, TypeError) else 'value_error',
                            }],
                            cls_name=target_cls.__name__,
                        )
                    elif isinstance(exc, (ValueError, TypeError)):
                        raise ValidationError(
                            [{
                                'loc': (),
                                'reason': str(exc),
                                'code': 'type_error' if isinstance(exc, TypeError) else 'value_error',
                            }],
                            cls_name=target_cls.__name__,
                        ) from exc
                    else:
                        raise
                if sensitive_err is not None:
                    raise sensitive_err
            if preserved:
                priv = t.cast('t.Any', pobj)._param__private
                if priv.unknown_values is None:
                    priv.unknown_values = dict(preserved)
                else:
                    priv.unknown_values.update(preserved)
            return pobj

        sensitive_err = None
        instance: t.Any = None
        try:
            instance = target_cls(**deserialized)
        except Exception as exc:
            has_sensitive = (
                secret_resolver is not None
                or _contains_secret_parameter(pobj, target_cls, deserialized)
            )
            if has_sensitive:
                sensitive_err = ValidationError(
                    [{
                        'loc': (),
                        'reason': f'Failed to construct {target_cls.__name__} ({type(exc).__name__}).',
                        'code': 'type_error' if isinstance(exc, TypeError) else 'value_error',
                    }],
                    cls_name=target_cls.__name__,
                )
            elif isinstance(exc, (ValueError, TypeError)):
                raise ValidationError(
                    [{
                        'loc': (),
                        'reason': str(exc),
                        'code': 'type_error' if isinstance(exc, TypeError) else 'value_error',
                    }],
                    cls_name=target_cls.__name__,
                ) from exc
            else:
                raise
        if sensitive_err is not None:
            raise sensitive_err

        if preserved:
            instance._param__private.unknown_values = dict(preserved)
        return instance

    @classmethod
    def from_dict(
        cls,
        pobj: Parameterized | type[Parameterized],
        data: Mapping[str, t.Any],
        *,
        safe: bool = True,
        subset: Iterable[str] | None = None,
        registry: Mapping[str, type[Parameterized]] | None = None,
        type_key: str = 'type',
        unknown: t.Literal['error', 'ignore', 'preserve'] = 'error',
        secret_resolver: Callable[[str, t.Any, Parameter], t.Any] | None = None,
    ) -> t.Any:
        """
        Deserialize a plain Python dict into a new :class:`Parameterized` instance
        (when called on a class) or update an existing instance in place.

        Raises :class:`ValidationError` listing every invalid field, or
        :class:`UnsafeserializableException` before any field is checked when
        ``safe=True`` and the target class has a ``serializable=True``
        parameter of an unsafe type.
        """
        reg = _validate_registry(registry, type_key)
        reverse_reg = _make_reverse_registry(reg)
        return cls._from_dict_internal(
            pobj,
            data,
            safe=safe,
            subset=subset,
            registry=reg,
            reverse_registry=reverse_reg,
            type_key=type_key,
            unknown=unknown,
            secret_resolver=secret_resolver,
        )

    @classmethod
    def _build_nested_param_schema(
        cls,
        target_types: tuple[type, ...],
        *,
        safe: bool,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        defs: dict[str, dict[str, t.Any]],
        def_names: dict[tuple[type[Parameterized], str, bool], str],
        visiting: set[tuple[type[Parameterized], str, bool]],
        force_require_tag: bool = False,
    ) -> dict[str, t.Any]:
        matching = _matching_registry_entries(target_types, registry)
        if not matching:
            return {'type': 'object'}

        branches: list[dict[str, t.Any]] = []
        require_tag = force_require_tag or len(matching) > 1
        for tag, subcls in matching:
            visit_key = (subcls, tag, require_tag)
            def_name = _make_def_name(subcls, tag, require_tag, def_names)
            if visit_key in visiting:
                defs.setdefault(def_name, {})
                branch_schema: dict[str, t.Any] = {'$ref': f'#/$defs/{def_name}'}
            else:
                visiting.add(visit_key)
                try:
                    sub = cls._build_object_schema(
                        subcls,
                        safe=safe,
                        subset=None,
                        registry=registry,
                        reverse_registry=reverse_registry,
                        type_key=type_key,
                        unknown=unknown,
                        defs=defs,
                        def_names=def_names,
                        visiting=visiting,
                        include_meta_schema=False,
                    )
                finally:
                    visiting.discard(visit_key)
                props = dict(sub.get('properties', {}))
                props[type_key] = {'const': tag}
                sub['properties'] = props
                if require_tag:
                    req = list(sub.get('required', []))
                    if type_key not in req:
                        req = sorted([*req, type_key])
                    sub['required'] = req
                # If a recursive call referenced this def_name, hoist it into $defs.
                if def_name in defs:
                    defs[def_name] = sub
                    branch_schema = {'$ref': f'#/$defs/{def_name}'}
                else:
                    branch_schema = sub
            branches.append(branch_schema)

        if len(branches) == 1:
            return branches[0]
        return {'oneOf': branches}

    @classmethod
    def _build_mixed_type_schema(
        cls,
        types: tuple[type, ...],
        *,
        safe: bool,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        defs: dict[str, dict[str, t.Any]],
        def_names: dict[tuple[type[Parameterized], str, bool], str],
        visiting: set[tuple[type[Parameterized], str, bool]],
    ) -> dict[str, t.Any] | None:
        from .parameterized import Parameterized
        param_types = tuple(
            tp for tp in types if isinstance(tp, type) and issubclass(tp, Parameterized)
        )
        prim_types = tuple(tp for tp in types if tp in _SAFE_PRIMITIVE_TYPE_OBJECTS)
        has_mixed_dict = (
            bool(param_types)
            and (dict in prim_types)
            and bool(_matching_registry_entries(param_types, registry))
        )
        sub_parts: list[dict[str, t.Any]] = []
        if prim_types:
            sub_parts.append(
                _primitive_types_schema(
                    prim_types,
                    exclude_key=type_key if has_mixed_dict else None,
                )
            )
        if param_types:
            sub_parts.append(
                cls._build_nested_param_schema(
                    param_types,
                    safe=safe,
                    registry=registry,
                    reverse_registry=reverse_registry,
                    type_key=type_key,
                    unknown=unknown,
                    defs=defs,
                    def_names=def_names,
                    visiting=visiting,
                    force_require_tag=has_mixed_dict,
                )
            )
        if len(sub_parts) == 1:
            return sub_parts[0]
        if len(sub_parts) > 1:
            return {'anyOf': sub_parts}
        return None

    @classmethod
    def param_schema(
        cls,
        ptype: str,
        p: Parameter,
        safe: bool = True,
        subset: Iterable[str] | None = None,
        *,
        registry: Mapping[str, type[Parameterized]] | None = None,
        type_key: str = 'type',
        unknown: t.Literal['error', 'ignore', 'preserve'] = 'error',
        _defs: dict[str, dict[str, t.Any]] | None = None,
        _def_names: dict[tuple[type[Parameterized], str, bool], str] | None = None,
        _visiting: set[tuple[type[Parameterized], str, bool]] | None = None,
        _is_required: bool = False,
        _validated_registry: dict[str, type[Parameterized]] | None = None,
        _reverse_registry: dict[type[Parameterized], str] | None = None,
    ) -> dict[str, t.Any]:
        """Generate a Draft 2020-12 JSON Schema for a single Parameter."""
        from .parameterized import String, Undefined
        from .parameters import (
            Boolean,
            CalendarDate,
            CalendarDateRange,
            ClassSelector,
            Color,
            Date,
            DateRange,
            Dict as ParamDict,
            Integer,
            List as ParamList,
            ListSelector,
            Magnitude,
            Number,
            NumericTuple,
            Range,
            Selector,
            Tuple as ParamTuple,
        )

        if _validated_registry is not None:
            reg = _validated_registry
            reverse_reg = (
                _reverse_registry
                if _reverse_registry is not None
                else _make_reverse_registry(reg)
            )
        else:
            reg = _validate_registry(registry, type_key)
            reverse_reg = _make_reverse_registry(reg)
        defs = _defs if _defs is not None else {}
        def_names = _def_names if _def_names is not None else {}
        visiting = _visiting if _visiting is not None else set()

        if safe:
            _check_safe_parameter(p, reg)

        type_schema: dict[str, t.Any]

        if isinstance(p, Boolean):
            type_schema = {'type': 'boolean'}
        elif isinstance(p, Integer):
            type_schema = JSONSerialization.declare_numeric_bounds(
                {'type': 'integer'}, p.bounds, p.inclusive_bounds
            )
        elif isinstance(p, CalendarDate):
            type_schema = {'type': 'string', 'format': 'date'}
        elif isinstance(p, Date):
            type_schema = copy.deepcopy(_DATE_OR_DATETIME_SCHEMA)
        elif isinstance(p, (Magnitude, Number)):
            type_schema = JSONSerialization.declare_numeric_bounds(
                {'type': 'number'}, p.bounds, p.inclusive_bounds
            )
        elif isinstance(p, Color):
            type_schema = {'type': 'string'}
        elif isinstance(p, String):
            type_schema = {'type': 'string'}
            if p.regex is not None:
                type_schema['pattern'] = (
                    p.regex.pattern if isinstance(p.regex, re.Pattern) else p.regex
                )
        elif isinstance(p, CalendarDateRange):
            type_schema = {
                'type': 'array',
                'items': {'type': 'string', 'format': 'date'},
                'minItems': 2,
                'maxItems': 2,
            }
        elif isinstance(p, DateRange):
            type_schema = {
                'type': 'array',
                'items': copy.deepcopy(_DATE_OR_DATETIME_SCHEMA),
                'minItems': 2,
                'maxItems': 2,
            }
        elif isinstance(p, Range):
            bounded_num = JSONSerialization.declare_numeric_bounds(
                {'type': 'number'}, p.bounds, p.inclusive_bounds
            )
            type_schema = {
                'type': 'array',
                'items': bounded_num,
                'minItems': 2,
                'maxItems': 2,
            }
        elif isinstance(p, NumericTuple):
            type_schema = {'type': 'array', 'items': {'type': 'number'}}
            if p.length is not None:
                type_schema['minItems'] = p.length
                type_schema['maxItems'] = p.length
        elif isinstance(p, ParamTuple):
            type_schema = {'type': 'array'}
            if p.length is not None:
                type_schema['minItems'] = p.length
                type_schema['maxItems'] = p.length
        elif isinstance(p, ParamDict):
            type_schema = {'type': 'object'}
        elif isinstance(p, ListSelector):
            type_schema = {'type': 'array'}
            if not p.secret and p.check_on_set:
                objs = list(p.objects) if p.objects is not None else []
                if objs:
                    item_schema: dict[str, t.Any] = {'enum': objs}
                    non_null_types = {
                        _PRIMITIVE_SCHEMA_TYPES[type(o)]
                        for o in objs
                        if type(o) in _PRIMITIVE_SCHEMA_TYPES
                    }
                    if len(non_null_types) == 1:
                        item_schema['type'] = next(iter(non_null_types))
                    type_schema['items'] = item_schema
        elif isinstance(p, Selector):
            if not p.secret and p.check_on_set:
                objs = list(p.objects) if p.objects is not None else []
                if objs:
                    type_schema = {'enum': objs}
                    obj_types = {
                        _PRIMITIVE_SCHEMA_TYPES[type(o)]
                        for o in objs
                        if type(o) in _PRIMITIVE_SCHEMA_TYPES
                    }
                    if len(obj_types) == 1:
                        type_schema['type'] = next(iter(obj_types))
                else:
                    type_schema = {}
            else:
                type_schema = {}
        elif isinstance(p, ParamList):
            type_schema = {'type': 'array'}
            if p.item_type is not None:
                items_schema = cls._build_mixed_type_schema(
                    _normalize_type_tuple(p.item_type),
                    safe=safe,
                    registry=reg,
                    reverse_registry=reverse_reg,
                    type_key=type_key,
                    unknown=unknown,
                    defs=defs,
                    def_names=def_names,
                    visiting=visiting,
                )
                if items_schema is not None:
                    type_schema['items'] = items_schema
            if p.bounds is not None:
                low, high = p.bounds
                if low is not None and low > 0:
                    type_schema['minItems'] = low
                if high is not None:
                    type_schema['maxItems'] = high
        elif isinstance(p, ClassSelector):
            mixed_schema = cls._build_mixed_type_schema(
                _normalize_type_tuple(p.class_),
                safe=safe,
                registry=reg,
                reverse_registry=reverse_reg,
                type_key=type_key,
                unknown=unknown,
                defs=defs,
                def_names=def_names,
                visiting=visiting,
            )
            type_schema = mixed_schema if mixed_schema is not None else {'type': 'object'}
        else:
            # Unsafe mode fallback
            type_schema = JSONSerialization.param_schema(ptype, p, safe=False, subset=subset)

        if p.secret:
            type_schema = _allow_redacted_schema(type_schema)

        if p.allow_None:
            if (
                not type_schema
                or (
                    isinstance(p, Selector)
                    and not isinstance(p, ListSelector)
                    and 'enum' in type_schema
                    and None in type_schema['enum']
                )
            ):
                prop_schema = dict(type_schema)
            else:
                prop_schema = _make_nullable_schema(type_schema)
        else:
            prop_schema = dict(type_schema)

        if p.label:
            prop_schema['title'] = p.label
        if p.doc:
            prop_schema['description'] = textwrap.dedent(p.doc).replace('\n', ' ').strip()
        if p.secret:
            prop_schema['writeOnly'] = True
        if p.readonly:
            prop_schema['readOnly'] = True

        # Emit default when safe, non-secret, non-required, and non-dynamic.
        if (
            not p.secret
            and not _is_required
            and p.default_factory is None
            and p.default is not Undefined
        ):
            try:
                serialized_default = cls._serialize_value_for_param(
                    p,
                    p.default,
                    safe=safe,
                    exclude_defaults=False,
                    registry=reg,
                    reverse_registry=reverse_reg,
                    type_key=type_key,
                    secret_handler=None,
                    include_preserved=False,
                    path=p.name or '',
                )
                prop_schema['default'] = serialized_default
            except UnsafeserializableException:
                if safe:
                    raise

        return prop_schema

    @classmethod
    def _build_object_schema(
        cls,
        pobj: Parameterized | type[Parameterized],
        *,
        safe: bool,
        subset: Iterable[str] | None,
        registry: dict[str, type[Parameterized]],
        reverse_registry: dict[type[Parameterized], str],
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        defs: dict[str, dict[str, t.Any]],
        def_names: dict[tuple[type[Parameterized], str, bool], str],
        visiting: set[tuple[type[Parameterized], str, bool]],
        include_meta_schema: bool,
    ) -> dict[str, t.Any]:
        target_cls = pobj if isinstance(pobj, type) else type(pobj)
        params = t.cast('t.Any', pobj).param
        subset_set = set(subset) if subset is not None else None
        model_required: frozenset[str] = getattr(target_cls, '_model_required', frozenset())

        properties: dict[str, dict[str, t.Any]] = {}
        required: list[str] = []

        for name, p in params.objects('existing').items():
            if subset_set is not None and name not in subset_set:
                continue
            if not p.serializable:
                continue
            is_req = name in model_required
            properties[name] = cls.param_schema(
                p.__class__.__name__,
                p,
                safe=safe,
                registry=registry,
                type_key=type_key,
                unknown=unknown,
                _defs=defs,
                _def_names=def_names,
                _visiting=visiting,
                _is_required=is_req,
                _validated_registry=registry,
                _reverse_registry=reverse_registry,
            )
            if is_req:
                required.append(name)

        schema: dict[str, t.Any] = {}
        if include_meta_schema:
            schema['$schema'] = DRAFT_2020_12_SCHEMA
        schema['title'] = target_cls.__name__
        if target_cls.__doc__:
            doc_str = textwrap.dedent(target_cls.__doc__).strip()
            if doc_str:
                schema['description'] = doc_str
        schema['type'] = 'object'
        schema['properties'] = properties
        if required:
            schema['required'] = sorted(required)
        schema['additionalProperties'] = unknown != 'error'
        return schema

    @classmethod
    def schema(
        cls,
        pobj: Parameterized | type[Parameterized],
        subset: Iterable[str] | None = None,
        *,
        safe: bool = True,
        registry: Mapping[str, type[Parameterized]] | None = None,
        type_key: str = 'type',
        unknown: t.Literal['error', 'ignore', 'preserve'] = 'error',
    ) -> dict[str, t.Any]:
        """Generate a Draft 2020-12 JSON Schema for a Parameterized class or instance."""
        reg = _validate_registry(registry, type_key)
        reverse_reg = _make_reverse_registry(reg)
        defs: dict[str, dict[str, t.Any]] = {}
        def_names: dict[tuple[type[Parameterized], str, bool], str] = {}
        visiting: set[tuple[type[Parameterized], str, bool]] = set()
        result = cls._build_object_schema(
            pobj,
            safe=safe,
            subset=subset,
            registry=reg,
            reverse_registry=reverse_reg,
            type_key=type_key,
            unknown=unknown,
            defs=defs,
            def_names=def_names,
            visiting=visiting,
            include_meta_schema=True,
        )
        if defs:
            result['$defs'] = defs
        return result

    @classmethod
    def serialize_parameters(
        cls, pobj: Parameterized | type[Parameterized], subset: Iterable[str] | None = None
    ) -> dict[str, t.Any]:
        return cls.to_dict(pobj, subset=subset)

    @classmethod
    def deserialize_parameters(
        cls,
        pobj: Parameterized | type[Parameterized],
        serialized: Mapping[str, t.Any],
        subset: Iterable[str] | None = None,
    ) -> dict[str, t.Any]:
        _, deserialized, _ = cls._validate_dict(
            pobj,
            serialized,
            safe=True,
            subset=subset,
            registry=None,
            type_key='type',
            unknown='error',
            secret_resolver=None,
        )
        return deserialized

    @classmethod
    def serialize_parameter_value(
        cls, pobj: Parameterized | type[Parameterized], pname: str
    ) -> t.Any:
        params = t.cast('t.Any', pobj).param
        p = params[pname]
        if not p.serializable:
            raise UnserializableException(f'Parameter {pname!r} is marked serializable=False.')
        reg: dict[str, type[Parameterized]] = {}
        _check_safe_parameter(p, reg)
        value = params.get_value_generator(pname)
        if p.secret:
            return None if value is None else REDACTED
        return cls._serialize_value_for_param(
            p,
            value,
            safe=True,
            exclude_defaults=False,
            registry=reg,
            reverse_registry={},
            type_key='type',
            secret_handler=None,
            include_preserved=True,
            path=pname,
        )

    @classmethod
    def deserialize_parameter_value(
        cls, pobj: Parameterized | type[Parameterized], pname: str, value: t.Any
    ) -> t.Any:
        reg: dict[str, type[Parameterized]] = {}
        params = t.cast('t.Any', pobj).param
        p = params[pname]
        if not p.serializable:
            raise ValidationError([{
                'loc': (pname,),
                'reason': f'Parameter {pname!r} is not serializable.',
                'code': 'unknown_field',
            }])
        _check_safe_parameter(p, reg)
        if p.secret and type(value) is str and value == REDACTED:
            raise ValidationError([{
                'loc': (pname,),
                'reason': f'Cannot deserialize redacted value for secret parameter {pname!r}.',
                'code': 'secret_error',
            }])
        errors: list[dict[str, t.Any]] = []
        ok, parsed = cls._deserialize_value_for_param(
            p,
            value,
            loc=(pname,),
            safe=True,
            registry=reg,
            reverse_registry={},
            type_key='type',
            unknown='error',
            secret_resolver=None,
            errors=errors,
        )
        if p.secret:
            _redact_secret_errors(errors, 0, pname)
        if not ok or errors:
            raise ValidationError(errors)
        return parsed
