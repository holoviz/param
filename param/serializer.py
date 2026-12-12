"""
Classes used to support string serialization of Parameters and
Parameterized objects.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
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


def _format_error_path(loc: tuple[str | int, ...]) -> str:
    """Format a structured field location tuple into a human-readable path."""
    parts: list[str] = []
    for seg in loc:
        if isinstance(seg, int):
            if parts:
                parts[-1] = f'{parts[-1]}[{seg}]'
            else:
                parts.append(f'[{seg}]')
        else:
            parts.append(seg)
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
            if subset is not None and name not in subset:
                continue
            value = params.get_value_generator(name)
            components[name] = p.serialize(value)
        return cls.dumps(components)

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
            deserialized = params[name].deserialize(value)
            components[name] = deserialized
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
        value = params.get_value_generator(pname)
        return cls.dumps(params[pname].serialize(value))

    @classmethod
    def deserialize_parameter_value(
        cls, pobj: Parameterized | type[Parameterized], pname: str, value: str
    ) -> t.Any:
        value = cls.loads(value)
        params = t.cast('t.Any', pobj).param
        return params[pname].deserialize(value)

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
            schema = {'anyOf': allowed_types}
            schema['enum'] = p.objects
            return schema
        except Exception:
            if safe is True:
                msg = ('ObjectSelector cannot be guaranteed to be safe for '
                       'serialization due to unserializable type in objects')
                raise UnsafeserializableException(msg)
            return {}

    @classmethod
    def selector_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        try:
            allowed_types = [{'type': cls.json_schema_literal_types[type(obj)]}
                             for obj in p.objects.values()]
            schema = {'anyOf': allowed_types}
            schema['enum'] = p.objects
            return schema
        except Exception:
            if safe is True:
                msg = ('Selector cannot be guaranteed to be safe for '
                       'serialization due to unserializable type in objects')
                raise UnsafeserializableException(msg)
            return {}

    @classmethod
    def listselector_schema(cls, p: Parameter, safe: bool = False) -> dict[str, t.Any]:
        if p.objects is None:
            if safe is True:
                msg = ('ListSelector cannot be guaranteed to be safe for '
                       'serialization as allowed objects unspecified')
            return {'type': 'array'}
        for obj in p.objects:
            if type(obj) not in cls.json_schema_literal_types:
                msg = 'ListSelector cannot serialize type %s' % type(obj)
                raise UnserializableException(msg)
        return {'type': 'array', 'items': {'enum': p.objects}}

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


def _is_strict_int(val: t.Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_strict_number(val: t.Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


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
    return type(val) in _SAFE_SCALAR_TYPES


def _sanitize_primitive_to_dict(val: t.Any, path: str) -> t.Any:
    """Recursively validate and copy a value as plain JSON/YAML primitives."""
    if _is_rx(val):
        raise UnsafeserializableException(
            f"Reactive expression (rx) at {path!r} cannot be safely serialized."
        )
    val = _coerce_numpy_scalar(val)
    if type(val) in _SAFE_SCALAR_TYPES:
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
    """Recursively validate a value from untrusted dict data as plain primitives."""
    if _is_rx(val):
        errors.append({
            'loc': loc,
            'reason': 'Reactive expression (rx) is not allowed in safe deserialization.',
            'code': 'unsafe_value',
        })
        return None
    if type(val) in _SAFE_SCALAR_TYPES:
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
                errors.append({
                    'loc': (*loc, str(k)),
                    'reason': f'Dictionary key must be a string, got {type(k).__name__}.',
                    'code': 'type_error',
                })
                continue
            out_dict[k] = _validate_primitive_from_dict(v, (*loc, k), errors)
        return out_dict
    errors.append({
        'loc': loc,
        'reason': (
            f'Value of type {type(val).__name__!r} is not a safe primitive '
            '(expected null, bool, int, float, str, list, or dict).'
        ),
        'code': 'unsafe_value',
    })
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
            if _is_strict_number(val):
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


def _deserialize_date_value(val: t.Any, *, calendar_only: bool) -> dt.date | dt.datetime:
    if calendar_only:
        if type(val) is dt.date:
            return val
        if isinstance(val, str):
            try:
                parsed = dt.date.fromisoformat(val)
            except ValueError as e:
                raise ValueError(f'Invalid ISO-8601 date {val!r}: {e}') from e
            # Ensure YYYY-MM-DD (reject e.g. week dates or compact forms if needed,
            # though fromisoformat already rejects datetime strings)
            return parsed
        raise TypeError(f'Expected an ISO-8601 date string (YYYY-MM-DD), got {type(val).__name__}.')
    else:
        if isinstance(val, dt.datetime):
            return val
        if type(val) is dt.date:
            return val
        if isinstance(val, str):
            if len(val) == 10 and 'T' not in val and 't' not in val and ' ' not in val:
                try:
                    return dt.date.fromisoformat(val)
                except ValueError as e:
                    raise ValueError(f'Invalid ISO-8601 date {val!r}: {e}') from e
            try:
                return dt.datetime.fromisoformat(val)
            except ValueError as e:
                raise ValueError(f'Invalid ISO-8601 datetime {val!r}: {e}') from e
        raise TypeError(f'Expected an ISO-8601 date/datetime string, got {type(val).__name__}.')


def _validate_registry(
    registry: Mapping[str, type[Parameterized]] | None,
) -> dict[str, type[Parameterized]]:
    """Validate that registry maps string tags strictly to Parameterized subclasses."""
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


def _check_safe_parameter(
    p: Parameter,
    registry: Mapping[str, type[Parameterized]],
) -> None:
    """Fail fast if a serializable parameter is not safe under safe=True."""
    from .parameterized import String
    from .parameters import (
        Action,
        Array,
        Boolean,
        Bytes,
        CalendarDate,
        CalendarDateRange,
        Callable as ParamCallable,
        ClassSelector,
        Color,
        Composite,
        DataFrame,
        DataFrameLike,
        Date,
        DateRange,
        Dict as ParamDict,
        Event,
        Filename,
        FileSelector,
        Foldername,
        HookList,
        Integer,
        List as ParamList,
        ListSelector,
        Magnitude,
        MultiFileSelector,
        Number,
        NumericTuple,
        Path,
        Range,
        Selector,
        Series,
        Tuple as ParamTuple,
        XYCoordinates,
    )

    # 1. Explicitly unsafe subclasses (checked before their safe superclasses).
    if isinstance(
        p,
        (
            Event,
            FileSelector,
            MultiFileSelector,
            HookList,
            Action,
            ParamCallable,
            DataFrame,
            DataFrameLike,
            Series,
            Array,
            Path,
            Filename,
            Foldername,
            Bytes,
            Composite,
        ),
    ):
        raise UnsafeserializableException(
            f"Parameter {p.name!r} of type {type(p).__name__} is not allowed under safe=True. "
            "Mark runtime/non-config parameters with serializable=False to exclude them."
        )

    # 2. Dict (subclass of ClassSelector; checked before ClassSelector).
    if isinstance(p, ParamDict):
        return

    # 3. Safe scalar & tuple/range types.
    if isinstance(
        p,
        (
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
        ),
    ):
        return

    # 4. ListSelector / Selector (including ObjectSelector): objects must all be safe primitives.
    if isinstance(p, (ListSelector, Selector)):
        objs = p.objects
        if objs is None:
            raise UnsafeserializableException(
                f"Parameter {p.name!r} ({type(p).__name__}) has unspecified objects."
            )
        for obj in objs:
            if not _is_safe_scalar(obj):
                raise UnsafeserializableException(
                    f"Parameter {p.name!r} ({type(p).__name__}) contains non-primitive "
                    f"option of type {type(obj).__name__!r}."
                )
        return

    # 5. List: untyped (recursive primitives) or safe primitive / registered Parameterized item_type.
    if isinstance(p, ParamList):
        if not p.is_instance:
            raise UnsafeserializableException(
                f"Parameter {p.name!r} (List) with is_instance=False cannot be safely serialized."
            )
        if p.item_type is not None:
            _check_safe_type_spec(p, p.item_type, registry, is_instance=p.is_instance)
        return

    # 6. ClassSelector: safe primitive class_ or registered Parameterized subclass(es).
    if isinstance(p, ClassSelector):
        _check_safe_type_spec(p, p.class_, registry, is_instance=p.is_instance)
        return

    # 7. Everything else (raw Parameter, Dynamic, unknown custom subclasses) is refused.
    raise UnsafeserializableException(
        f"Parameter {p.name!r} of type {type(p).__name__} is not safe for serialization. "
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


def _primitive_types_schema(types: tuple[type, ...]) -> dict[str, t.Any]:
    seen: list[str] = []
    for tp in types:
        jtype = _PRIMITIVE_SCHEMA_TYPES[tp]
        if jtype not in seen:
            seen.append(jtype)
    if len(seen) == 1:
        return {'type': seen[0]}
    return {'anyOf': [{'type': jt} for jt in seen]}


class DictSerialization(Serialization):
    """
    Safe, dict-native serializer and Draft 2020-12 JSON Schema generator for
    :class:`Parameterized` objects.

    Unlike :class:`JSONSerialization`, :class:`DictSerialization` operates
    directly on native Python dicts/lists/primitives, defaults to ``safe=True``
    (no filesystem or network I/O, no arbitrary imports or class instantiation),
    honors ``serializable=False`` and ``secret=True`` Parameter traits, supports
    closed-registry nested :class:`Parameterized` polymorphism, ``exclude_defaults``,
    configurable ``unknown`` field policies, and aggregated :class:`ValidationError`
    reporting.
    """

    @classmethod
    def _is_default_value(
        cls,
        pobj: Parameterized | type[Parameterized],
        name: str,
        p: Parameter,
        value: t.Any,
        *,
        safe: bool,
        registry: Mapping[str, type[Parameterized]],
        type_key: str,
        secret_handler: Callable[[str, t.Any, Parameter], t.Any] | None,
    ) -> bool:
        from ._utils import _is_auto_name
        from .parameterized import Comparator, Parameterized

        if isinstance(pobj, type):
            return True

        if name == 'name' and isinstance(value, str) and _is_auto_name(type(pobj).__name__, value):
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
                include_preserved=False,
            ) == cls.to_dict(
                default,
                safe=safe,
                exclude_defaults=False,
                registry=registry,
                type_key=type_key,
                secret_handler=secret_handler,
                include_preserved=False,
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
        )
        if tag is not None:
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
                        f"Element {i} of {path!r} must be a number, got {type(item).__name__!r}."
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
                            path=item_path,
                        )
                    )
                elif safe:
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
                    path=path,
                )
            if safe:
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
    ) -> dict[str, t.Any]:
        """Serialize a Parameterized instance or class to a plain Python dict."""
        from ._utils import Skip

        reg = _validate_registry(registry)
        reverse_reg: dict[type[Parameterized], str] = {}
        for tag, subcls in reg.items():
            reverse_reg.setdefault(subcls, tag)

        params = t.cast('t.Any', pobj).param
        subset_set = set(subset) if subset is not None else None
        out: dict[str, t.Any] = {}

        for name, p in params.objects('existing').items():
            if subset_set is not None and name not in subset_set:
                continue
            if not p.serializable:
                continue
            if safe:
                _check_safe_parameter(p, reg)

            value = params.get_value_generator(name)

            if exclude_defaults and cls._is_default_value(
                pobj,
                name,
                p,
                value,
                safe=safe,
                registry=reg,
                type_key=type_key,
                secret_handler=secret_handler,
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
                path=name,
            )

        if include_preserved and subset_set is None and not isinstance(pobj, type):
            unknown_vals = getattr(pobj._param__private, 'unknown_values', None)
            if unknown_vals:
                for k, v in unknown_vals.items():
                    if k not in out:
                        out[k] = copy.deepcopy(v)

        return out

    @classmethod
    def _resolve_nested_parameterized(
        cls,
        raw_val: t.Any,
        target_types: tuple[type, ...],
        *,
        loc: tuple[str | int, ...],
        safe: bool,
        registry: dict[str, type[Parameterized]],
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        secret_resolver: Callable[[str, t.Any, Parameter], t.Any] | None,
        errors: list[dict[str, t.Any]],
    ) -> Parameterized | None:
        if not isinstance(raw_val, Mapping):
            errors.append({
                'loc': loc,
                'reason': f'Expected a mapping for nested object, got {type(raw_val).__name__}.',
                'code': 'type_error',
            })
            return None

        matching = _matching_registry_entries(target_types, registry)
        if not matching:
            if safe:
                errors.append({
                    'loc': loc,
                    'reason': 'No registered Parameterized class matches this parameter.',
                    'code': 'unregistered_type',
                })
                return None
            # Unsafe mode fallback: if a single Parameterized target class is given, use it directly.
            from .parameterized import Parameterized
            param_targets = [tp for tp in target_types if isinstance(tp, type) and issubclass(tp, Parameterized)]
            if len(param_targets) == 1:
                target_cls: type[Parameterized] = param_targets[0]
                nested_data = dict(raw_val)
            else:
                errors.append({
                    'loc': loc,
                    'reason': 'Cannot resolve nested Parameterized class without registry.',
                    'code': 'unregistered_type',
                })
                return None
        else:
            if type_key in raw_val:
                tag = raw_val[type_key]
                if type(tag) is not str or tag not in registry:
                    errors.append({
                        'loc': (*loc, type_key),
                        'reason': (
                            f'Unknown registry type {tag!r}. '
                            f'Allowed types: {sorted(tag_ for tag_, _ in matching)!r}.'
                        ),
                        'code': 'unknown_registry_type',
                    })
                    return None
                candidate = registry[tag]
                if not any(issubclass(candidate, tp) for tp in target_types):
                    errors.append({
                        'loc': (*loc, type_key),
                        'reason': (
                            f'Registry type {tag!r} ({candidate.__name__}) is not a valid '
                            f'subclass for this parameter.'
                        ),
                        'code': 'type_error',
                    })
                    return None
                target_cls = candidate
                nested_data = dict(raw_val)
                if type_key not in target_cls.param:
                    nested_data.pop(type_key, None)
            elif len(matching) == 1:
                target_cls = matching[0][1]
                nested_data = dict(raw_val)
            else:
                errors.append({
                    'loc': (*loc, type_key),
                    'reason': (
                        f'Missing required type discriminator {type_key!r}. '
                        f'Allowed types: {sorted(tag_ for tag_, _ in matching)!r}.'
                    ),
                    'code': 'missing_type',
                })
                return None

        try:
            return cls.from_dict(
                target_cls,
                nested_data,
                safe=safe,
                registry=registry,
                type_key=type_key,
                unknown=unknown,
                secret_resolver=secret_resolver,
            )
        except ValidationError as exc:
            for sub_err in exc.errors:
                errors.append({
                    'loc': (*loc, *sub_err['loc']),
                    'reason': sub_err['reason'],
                    'code': sub_err['code'],
                })
            return None

    @classmethod
    def _deserialize_value_for_param(
        cls,
        p: Parameter,
        raw_val: t.Any,
        *,
        loc: tuple[str | int, ...],
        safe: bool,
        registry: dict[str, type[Parameterized]],
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        secret_resolver: Callable[[str, t.Any, Parameter], t.Any] | None,
        errors: list[dict[str, t.Any]],
    ) -> tuple[bool, t.Any]:
        """
        Deserialize and validate a single parameter value.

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
            errors.append({
                'loc': loc,
                'reason': 'Reactive expression (rx) is not allowed in safe deserialization.',
                'code': 'unsafe_value',
            })
            return False, None

        if raw_val is None:
            if p.allow_None or (isinstance(p, Selector) and not isinstance(p, ListSelector) and None in p.objects):
                return True, None
            errors.append({
                'loc': loc,
                'reason': f"Parameter {p.name!r} does not allow None.",
                'code': 'value_error',
            })
            return False, None

        err_start = len(errors)

        if isinstance(p, Boolean):
            if not isinstance(raw_val, bool):
                errors.append({
                    'loc': loc,
                    'reason': f'Expected a boolean, got {type(raw_val).__name__}.',
                    'code': 'type_error',
                })
                return False, None
            parsed: t.Any = raw_val

        elif isinstance(p, Integer):
            if not _is_strict_int(raw_val):
                errors.append({
                    'loc': loc,
                    'reason': f'Expected an integer, got {type(raw_val).__name__}.',
                    'code': 'type_error',
                })
                return False, None
            parsed = raw_val

        elif isinstance(p, CalendarDate):
            try:
                parsed = _deserialize_date_value(raw_val, calendar_only=True)
            except (TypeError, ValueError) as exc:
                errors.append({
                    'loc': loc,
                    'reason': str(exc),
                    'code': 'type_error' if isinstance(exc, TypeError) else 'value_error',
                })
                return False, None

        elif isinstance(p, Date):
            try:
                parsed = _deserialize_date_value(raw_val, calendar_only=False)
            except (TypeError, ValueError) as exc:
                errors.append({
                    'loc': loc,
                    'reason': str(exc),
                    'code': 'type_error' if isinstance(exc, TypeError) else 'value_error',
                })
                return False, None

        elif isinstance(p, (Magnitude, Number)):
            if not _is_strict_number(raw_val):
                errors.append({
                    'loc': loc,
                    'reason': f'Expected a number, got {type(raw_val).__name__}.',
                    'code': 'type_error',
                })
                return False, None
            parsed = raw_val

        elif isinstance(p, (String, Color)):
            if not isinstance(raw_val, str):
                errors.append({
                    'loc': loc,
                    'reason': f'Expected a string, got {type(raw_val).__name__}.',
                    'code': 'type_error',
                })
                return False, None
            parsed = raw_val

        elif isinstance(p, CalendarDateRange):
            if not isinstance(raw_val, (list, tuple)) or len(raw_val) != 2:
                errors.append({
                    'loc': loc,
                    'reason': 'Expected a 2-element list of ISO-8601 date strings.',
                    'code': 'type_error',
                })
                return False, None
            items_cd: list[t.Any] = []
            for i, elem in enumerate(raw_val):
                try:
                    items_cd.append(_deserialize_date_value(elem, calendar_only=True))
                except (TypeError, ValueError) as exc:
                    errors.append({
                        'loc': (*loc, i),
                        'reason': str(exc),
                        'code': 'type_error' if isinstance(exc, TypeError) else 'value_error',
                    })
            if len(errors) > err_start:
                return False, None
            parsed = tuple(items_cd)

        elif isinstance(p, DateRange):
            if not isinstance(raw_val, (list, tuple)) or len(raw_val) != 2:
                errors.append({
                    'loc': loc,
                    'reason': 'Expected a 2-element list of ISO-8601 date/datetime strings.',
                    'code': 'type_error',
                })
                return False, None
            items_d: list[t.Any] = []
            for i, elem in enumerate(raw_val):
                try:
                    items_d.append(_deserialize_date_value(elem, calendar_only=False))
                except (TypeError, ValueError) as exc:
                    errors.append({
                        'loc': (*loc, i),
                        'reason': str(exc),
                        'code': 'type_error' if isinstance(exc, TypeError) else 'value_error',
                    })
            if len(errors) > err_start:
                return False, None
            parsed = tuple(items_d)

        elif isinstance(p, (Range, NumericTuple)):
            if not isinstance(raw_val, (list, tuple)):
                errors.append({
                    'loc': loc,
                    'reason': f'Expected a list of numbers, got {type(raw_val).__name__}.',
                    'code': 'type_error',
                })
                return False, None
            for i, elem in enumerate(raw_val):
                if not _is_strict_number(elem):
                    errors.append({
                        'loc': (*loc, i),
                        'reason': f'Expected a number, got {type(elem).__name__}.',
                        'code': 'type_error',
                    })
            if len(errors) > err_start:
                return False, None
            parsed = tuple(raw_val)

        elif isinstance(p, ParamTuple):
            if not isinstance(raw_val, (list, tuple)):
                errors.append({
                    'loc': loc,
                    'reason': f'Expected a list, got {type(raw_val).__name__}.',
                    'code': 'type_error',
                })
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
                errors.append({
                    'loc': loc,
                    'reason': f'Expected a dict, got {type(raw_val).__name__}.',
                    'code': 'type_error',
                })
                return False, None
            if safe:
                parsed = _validate_primitive_from_dict(raw_val, loc, errors)
                if len(errors) > err_start:
                    return False, None
            else:
                parsed = copy.deepcopy(raw_val)

        elif isinstance(p, ListSelector):
            if not isinstance(raw_val, list):
                errors.append({
                    'loc': loc,
                    'reason': f'Expected a list, got {type(raw_val).__name__}.',
                    'code': 'type_error',
                })
                return False, None
            cleaned_ls: list[t.Any] = []
            for i, elem in enumerate(raw_val):
                if safe and not _is_safe_scalar(elem):
                    errors.append({
                        'loc': (*loc, i),
                        'reason': f'Expected a primitive value, got {type(elem).__name__}.',
                        'code': 'unsafe_value',
                    })
                    continue
                if p.check_on_set and not _strict_in_objects(elem, p.objects):
                    errors.append({
                        'loc': (*loc, i),
                        'reason': f'Value {elem!r} is not in allowed options {list(p.objects)!r}.',
                        'code': 'value_error',
                    })
                    continue
                cleaned_ls.append(elem)
            if len(errors) > err_start:
                return False, None
            parsed = cleaned_ls

        elif isinstance(p, Selector):
            if safe and not _is_safe_scalar(raw_val):
                errors.append({
                    'loc': loc,
                    'reason': f'Expected a primitive value, got {type(raw_val).__name__}.',
                    'code': 'unsafe_value',
                })
                return False, None
            if p.check_on_set and not _strict_in_objects(raw_val, p.objects):
                errors.append({
                    'loc': loc,
                    'reason': f'Value {raw_val!r} is not in allowed options {list(p.objects)!r}.',
                    'code': 'value_error',
                })
                return False, None
            parsed = raw_val

        elif isinstance(p, ParamList):
            if not isinstance(raw_val, list):
                errors.append({
                    'loc': loc,
                    'reason': f'Expected a list, got {type(raw_val).__name__}.',
                    'code': 'type_error',
                })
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
                parsed_items: list[t.Any] = []
                for i, elem in enumerate(raw_val):
                    item_loc = (*loc, i)
                    if param_types and isinstance(elem, Mapping):
                        if dict in prim_types and type_key not in elem and not _matching_registry_entries(param_types, registry):
                            parsed_items.append(
                                _validate_primitive_from_dict(elem, item_loc, errors)
                                if safe
                                else elem
                            )
                        else:
                            resolved = cls._resolve_nested_parameterized(
                                elem,
                                param_types,
                                loc=item_loc,
                                safe=safe,
                                registry=registry,
                                type_key=type_key,
                                unknown=unknown,
                                secret_resolver=secret_resolver,
                                errors=errors,
                            )
                            if resolved is not None:
                                parsed_items.append(resolved)
                    elif prim_types:
                        if not _matches_primitive_type(elem, prim_types):
                            errors.append({
                                'loc': item_loc,
                                'reason': (
                                    f'Expected item of type {tuple(tp.__name__ for tp in item_types)!r}, '
                                    f'got {type(elem).__name__}.'
                                ),
                                'code': 'type_error',
                            })
                        elif safe:
                            parsed_items.append(_validate_primitive_from_dict(elem, item_loc, errors))
                        else:
                            parsed_items.append(elem)
                    elif param_types:
                        errors.append({
                            'loc': item_loc,
                            'reason': f'Expected a mapping for nested object, got {type(elem).__name__}.',
                            'code': 'type_error',
                        })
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
                resolved = cls._resolve_nested_parameterized(
                    raw_val,
                    param_types,
                    loc=loc,
                    safe=safe,
                    registry=registry,
                    type_key=type_key,
                    unknown=unknown,
                    secret_resolver=secret_resolver,
                    errors=errors,
                )
                if len(errors) > err_start:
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
                    errors.append({
                        'loc': loc,
                        'reason': str(exc),
                        'code': 'value_error',
                    })
                    return False, None
            else:
                expected_names = ', '.join(tp.__name__ for tp in target_types)
                errors.append({
                    'loc': loc,
                    'reason': f'Expected value matching ({expected_names}), got {type(raw_val).__name__}.',
                    'code': 'type_error',
                })
                return False, None

        else:
            # Unsafe mode fallback for DataFrame, Array, Bytes, etc.
            try:
                parsed = p.deserialize(raw_val)
            except Exception as exc:
                errors.append({
                    'loc': loc,
                    'reason': str(exc),
                    'code': 'value_error',
                })
                return False, None

        try:
            p._validate(parsed)
        except (ValueError, TypeError) as exc:
            errors.append({
                'loc': loc,
                'reason': str(exc),
                'code': 'type_error' if isinstance(exc, TypeError) else 'value_error',
            })
            return False, None

        return True, parsed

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
        """
        from .parameterized import Comparator, Parameterized

        if unknown not in ('error', 'ignore', 'preserve'):
            raise ValueError(
                f"unknown must be one of 'error', 'ignore', or 'preserve', got {unknown!r}."
            )

        reg = _validate_registry(registry)
        if isinstance(pobj, type) and issubclass(pobj, Parameterized):
            is_instance = False
            base_cls: type[Parameterized] = pobj
        else:
            is_instance = True
            base_cls = type(pobj)

        if not isinstance(data, Mapping):
            raise ValidationError(
                [{
                    'loc': (),
                    'reason': f'Expected a mapping, got {type(data).__name__}.',
                    'code': 'type_error',
                }],
                cls_name=base_cls.__name__,
            )

        target_cls = base_cls
        working_data = dict(data)
        errors: list[dict[str, t.Any]] = []

        # Top-level polymorphic dispatch when registry is supplied and type_key is present.
        if reg and type_key in working_data:
            tag = working_data[type_key]
            if not is_instance:
                if type(tag) is not str or tag not in reg:
                    raise ValidationError(
                        [{
                            'loc': (type_key,),
                            'reason': f'Unknown registry type {tag!r}.',
                            'code': 'unknown_registry_type',
                        }],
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
                if type_key not in target_cls.param:
                    working_data.pop(type_key, None)
            else:
                if type_key not in target_cls.param:
                    if type(tag) is not str or reg.get(tag) is not target_cls:
                        errors.append({
                            'loc': (type_key,),
                            'reason': (
                                f'Registry type {tag!r} does not match instance class '
                                f'{target_cls.__name__}.'
                            ),
                            'code': 'type_error',
                        })
                    working_data.pop(type_key, None)

        params_obj = pobj.param if is_instance else target_cls.param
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
                    errors.append({
                        'loc': (req_name,),
                        'reason': f'Missing required parameter {req_name!r}.',
                        'code': 'missing_field',
                    })

        deserialized: dict[str, t.Any] = {}
        preserved: dict[str, t.Any] = {}

        for key, raw_val in working_data.items():
            if key not in serializable_params:
                if unknown == 'error':
                    reason = (
                        f'Parameter {key!r} is not serializable on {target_cls.__name__}.'
                        if key in all_params and not all_params[key].serializable
                        else f'Unknown parameter {key!r} for {target_cls.__name__}.'
                    )
                    errors.append({
                        'loc': (key,),
                        'reason': reason,
                        'code': 'unknown_field',
                    })
                elif unknown == 'preserve':
                    if safe:
                        err_before = len(errors)
                        cleaned_extra = _validate_primitive_from_dict(raw_val, (key,), errors)
                        if len(errors) == err_before:
                            preserved[key] = cleaned_extra
                    else:
                        preserved[key] = copy.deepcopy(raw_val)
                # unknown == 'ignore': skip silently
                continue

            p = serializable_params[key]

            if p.secret and secret_resolver is not None:
                try:
                    raw_val = secret_resolver(key, raw_val, p)
                except Exception as exc:
                    errors.append({
                        'loc': (key,),
                        'reason': f'Failed to resolve secret {key!r}: {exc}',
                        'code': 'secret_error',
                    })
                    continue

            ok, parsed = cls._deserialize_value_for_param(
                p,
                raw_val,
                loc=(key,),
                safe=safe,
                registry=reg,
                type_key=type_key,
                unknown=unknown,
                secret_resolver=secret_resolver,
                errors=errors,
            )
            if not ok:
                continue

            # Handle readonly / constant constraints gracefully on round-trips.
            if p.readonly:
                current = getattr(pobj, key) if is_instance else p.default
                if Comparator.is_equal(parsed, current):
                    continue
                errors.append({
                    'loc': (key,),
                    'reason': f'Read-only parameter {key!r} cannot be modified.',
                    'code': 'readonly',
                })
                continue

            if is_instance and p.constant:
                current = getattr(pobj, key)
                if Comparator.is_equal(parsed, current):
                    continue
                errors.append({
                    'loc': (key,),
                    'reason': f'Constant parameter {key!r} cannot be modified on an existing instance.',
                    'code': 'constant',
                })
                continue

            deserialized[key] = parsed

        if errors:
            raise ValidationError(errors, cls_name=target_cls.__name__)

        if is_instance:
            if deserialized:
                t.cast('t.Any', pobj).param.update(deserialized)
            if preserved:
                priv = t.cast('t.Any', pobj)._param__private
                if priv.unknown_values is None:
                    priv.unknown_values = dict(preserved)
                else:
                    priv.unknown_values.update(preserved)
            return pobj

        try:
            instance = target_cls(**deserialized)
        except (ValueError, TypeError) as exc:
            raise ValidationError(
                [{
                    'loc': (),
                    'reason': str(exc),
                    'code': 'type_error' if isinstance(exc, TypeError) else 'value_error',
                }],
                cls_name=target_cls.__name__,
            ) from exc

        if preserved:
            instance._param__private.unknown_values = dict(preserved)
        return instance

    @classmethod
    def _build_nested_param_schema(
        cls,
        target_types: tuple[type, ...],
        *,
        safe: bool,
        registry: dict[str, type[Parameterized]],
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        defs: dict[str, dict[str, t.Any]],
        visiting: set[type[Parameterized]],
    ) -> dict[str, t.Any]:
        matching = _matching_registry_entries(target_types, registry)
        if not matching:
            if safe:
                raise UnsafeserializableException(
                    f"Nested Parameterized types {target_types!r} are not in the closed registry."
                )
            return {'type': 'object'}

        branches: list[dict[str, t.Any]] = []
        require_tag = len(matching) > 1
        for tag, subcls in matching:
            def_name = f'{subcls.__name__}__{tag}'
            if subcls in visiting:
                defs.setdefault(def_name, {})
                branch_schema: dict[str, t.Any] = {'$ref': f'#/$defs/{def_name}'}
            else:
                visiting.add(subcls)
                try:
                    sub = cls._build_object_schema(
                        subcls,
                        safe=safe,
                        subset=None,
                        registry=registry,
                        type_key=type_key,
                        unknown=unknown,
                        defs=defs,
                        visiting=visiting,
                        include_meta_schema=False,
                    )
                finally:
                    visiting.discard(subcls)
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

        # Ensure placeholders for recursive refs are recorded in defs when referenced.
        if len(branches) == 1:
            return branches[0]
        return {'oneOf': branches}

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
        _visiting: set[type[Parameterized]] | None = None,
        _is_required: bool = False,
    ) -> dict[str, t.Any]:
        """Generate a Draft 2020-12 JSON Schema for a single Parameter."""
        from .parameterized import Parameterized, String, Undefined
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

        reg = _validate_registry(registry)
        defs = _defs if _defs is not None else {}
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
            type_schema = {'type': 'string', 'format': 'date-time'}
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
                'items': {
                    'anyOf': [
                        {'type': 'string', 'format': 'date-time'},
                        {'type': 'string', 'format': 'date'},
                    ]
                },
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
            objs = list(p.objects) if p.objects is not None else []
            item_schema: dict[str, t.Any] = {}
            if objs:
                item_schema['enum'] = objs
                non_null_types = {
                    _PRIMITIVE_SCHEMA_TYPES[type(o)]
                    for o in objs
                    if type(o) in _PRIMITIVE_SCHEMA_TYPES
                }
                if len(non_null_types) == 1:
                    item_schema['type'] = next(iter(non_null_types))
            type_schema = {'type': 'array'}
            if item_schema:
                type_schema['items'] = item_schema
        elif isinstance(p, Selector):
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
        elif isinstance(p, ParamList):
            type_schema = {'type': 'array'}
            if p.item_type is not None:
                item_types = _normalize_type_tuple(p.item_type)
                param_types = tuple(
                    tp for tp in item_types if isinstance(tp, type) and issubclass(tp, Parameterized)
                )
                prim_types = tuple(tp for tp in item_types if tp in _SAFE_PRIMITIVE_TYPE_OBJECTS)
                sub_parts: list[dict[str, t.Any]] = []
                if prim_types:
                    sub_parts.append(_primitive_types_schema(prim_types))
                if param_types:
                    sub_parts.append(
                        cls._build_nested_param_schema(
                            param_types,
                            safe=safe,
                            registry=reg,
                            type_key=type_key,
                            unknown=unknown,
                            defs=defs,
                            visiting=visiting,
                        )
                    )
                if len(sub_parts) == 1:
                    type_schema['items'] = sub_parts[0]
                elif len(sub_parts) > 1:
                    type_schema['items'] = {'anyOf': sub_parts}
            if p.bounds is not None:
                low, high = p.bounds
                if low is not None and low > 0:
                    type_schema['minItems'] = low
                if high is not None:
                    type_schema['maxItems'] = high
        elif isinstance(p, ClassSelector):
            target_types = _normalize_type_tuple(p.class_)
            param_types = tuple(
                tp for tp in target_types if isinstance(tp, type) and issubclass(tp, Parameterized)
            )
            prim_types = tuple(tp for tp in target_types if tp in _SAFE_PRIMITIVE_TYPE_OBJECTS)
            sub_parts = []
            if prim_types:
                sub_parts.append(_primitive_types_schema(prim_types))
            if param_types:
                sub_parts.append(
                    cls._build_nested_param_schema(
                        param_types,
                        safe=safe,
                        registry=reg,
                        type_key=type_key,
                        unknown=unknown,
                        defs=defs,
                        visiting=visiting,
                    )
                )
            if len(sub_parts) == 1:
                type_schema = sub_parts[0]
            elif len(sub_parts) > 1:
                type_schema = {'anyOf': sub_parts}
            else:
                type_schema = {'type': 'object'}
        else:
            # Unsafe mode fallback
            type_schema = JSONSerialization.param_schema(ptype, p, safe=False, subset=subset)

        if p.allow_None:
            if not (isinstance(p, Selector) and not isinstance(p, ListSelector) and 'enum' in type_schema and None in type_schema['enum']):
                prop_schema = _make_nullable_schema(type_schema)
            else:
                prop_schema = dict(type_schema)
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
            reverse_reg: dict[type[Parameterized], str] = {}
            for tag, subcls in reg.items():
                reverse_reg.setdefault(subcls, tag)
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
        type_key: str,
        unknown: t.Literal['error', 'ignore', 'preserve'],
        defs: dict[str, dict[str, t.Any]],
        visiting: set[type[Parameterized]],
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
                _visiting=visiting,
                _is_required=is_req,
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
        reg = _validate_registry(registry)
        defs: dict[str, dict[str, t.Any]] = {}
        visiting: set[type[Parameterized]] = set()
        result = cls._build_object_schema(
            pobj,
            safe=safe,
            subset=subset,
            registry=reg,
            type_key=type_key,
            unknown=unknown,
            defs=defs,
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
        inst = cls.from_dict(pobj, serialized, subset=subset)
        return cls.to_dict(inst, subset=subset)

    @classmethod
    def serialize_parameter_value(
        cls, pobj: Parameterized | type[Parameterized], pname: str
    ) -> t.Any:
        return cls.to_dict(pobj, subset=[pname])[pname]

    @classmethod
    def deserialize_parameter_value(
        cls, pobj: Parameterized | type[Parameterized], pname: str, value: t.Any
    ) -> t.Any:
        reg: dict[str, type[Parameterized]] = {}
        params = t.cast('t.Any', pobj).param
        p = params[pname]
        _check_safe_parameter(p, reg)
        errors: list[dict[str, t.Any]] = []
        ok, parsed = cls._deserialize_value_for_param(
            p,
            value,
            loc=(pname,),
            safe=True,
            registry=reg,
            type_key='type',
            unknown='error',
            secret_resolver=None,
            errors=errors,
        )
        if not ok or errors:
            raise ValidationError(errors)
        return parsed
