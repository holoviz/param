"""
Classes used to support string serialization of Parameters and
Parameterized objects.
"""
from __future__ import annotations

import copy
import functools
import json
import math
import re
import textwrap
import typing as t
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from . import _jsonschema as _js
from ._jsonschema import REDACTED

if t.TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from .parameterized import Parameter, Parameterized
    from .parameters import Tuple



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
        return _js.fixed_length({'type': 'array'}, p.length)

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
        return _js.numeric_bounds(schema, bounds, inclusive_bounds)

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


_SAFE_SCALAR_TYPES = (type(None), bool, int, float, str)
_SAFE_PRIMITIVE_TYPE_OBJECTS = tuple(_js.JSON_TYPES)

DRAFT_2020_12_SCHEMA = _js.DRAFT_2020_12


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
    if type(val) not in _SAFE_SCALAR_TYPES:
        return False
    return not (isinstance(val, float) and not math.isfinite(val))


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
    if isinstance(val, (list, tuple)):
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
        return [_validate_primitive_from_dict(item, (*loc, i), errors) for i, item in enumerate(val)]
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
    if _is_rx(val):
        reason = 'Reactive expression (rx) is not allowed in safe deserialization.'
    else:
        reason = (
            f'Value of type {type(val).__name__!r} is not a safe primitive '
            '(expected null, bool, int, float, str, list, or dict).'
        )
    _add_error(errors, loc, reason, 'unsafe_value')
    return None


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


def _type_tuple(class_spec: t.Any) -> tuple[type, ...]:
    return class_spec if isinstance(class_spec, tuple) else (class_spec,)


def _split_types(types: tuple[type, ...]) -> tuple[tuple[type, ...], tuple[type, ...]]:
    """Split target types into (Parameterized subclasses, JSON primitive types)."""
    from .parameterized import Parameterized
    param_types = tuple(tp for tp in types if isinstance(tp, type) and issubclass(tp, Parameterized))
    prim_types = tuple(tp for tp in types if tp in _SAFE_PRIMITIVE_TYPE_OBJECTS)
    return param_types, prim_types


def _wire_types_schema(types: tuple[type, ...]) -> dict[str, t.Any]:
    """Type constraint for incoming values: only when every target type is a JSON primitive."""
    if all(tp in _SAFE_PRIMITIVE_TYPE_OBJECTS for tp in types):
        return _js.types_schema(types)
    return {}


def _check_safe_type_spec(p: Parameter, class_spec: t.Any, registry: Mapping[str, type[Parameterized]]) -> None:
    """Validate that a ClassSelector.class_ or List.item_type is safe under safe=True."""
    if not p.is_instance:
        raise UnsafeserializableException(
            f"Parameter {p.name!r} ({type(p).__name__}) with is_instance=False "
            "cannot be safely serialized (arbitrary class references are disallowed)."
        )
    from .parameterized import Parameterized
    for tp in _type_tuple(class_spec):
        if tp in _SAFE_PRIMITIVE_TYPE_OBJECTS:
            continue
        if isinstance(tp, type) and issubclass(tp, Parameterized):
            if not any(issubclass(sub, tp) for sub in registry.values()):
                raise UnsafeserializableException(
                    f"Parameter {p.name!r} references Parameterized class {tp.__name__!r} "
                    "which is not present in the closed registry."
                )
            continue
        raise UnsafeserializableException(
            f"Parameter {p.name!r} ({type(p).__name__}) targets unsafe type {tp!r}."
        )


_DEF_NAME_UNSAFE_RE = re.compile(r'[^A-Za-z0-9_-]+')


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
            if id(obj) in seen:
                return False
            seen.add(id(obj))
            params = obj.param.objects('existing')
            if any(p.secret for p in params.values()):
                return True
            return any(
                _walk(obj.param.get_value_generator(pname, params))
                for pname, p in params.items()
                if isinstance(p, (ClassSelector, ParamList))
            )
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


@functools.cache
def _safe_parameter_types() -> tuple[frozenset[type], frozenset[type]]:
    from . import parameters as ps
    from .parameterized import String
    plain = frozenset({
        ps.Dict, String, ps.Boolean, ps.Integer, ps.CalendarDate, ps.Date,
        ps.Magnitude, ps.Number, ps.Color, ps.CalendarDateRange, ps.DateRange,
        ps.Range, ps.XYCoordinates, ps.NumericTuple, ps.Tuple,
    })
    selectors = frozenset({ps.ListSelector, ps.Selector, ps.ObjectSelector})
    return plain, selectors


def _check_safe_parameter(p: Parameter, registry: Mapping[str, type[Parameterized]]) -> None:
    """
    Fail fast if a serializable parameter is not in the explicit trusted
    built-in safe parameter allowlist under ``safe=True``.

    Uses exact-type matching so custom ``Parameter`` subclasses (which may run
    arbitrary validation or coercion logic) are refused unless opted out with
    ``serializable=False`` or loaded with ``safe=False``.
    """
    from .parameters import ClassSelector, List as ParamList

    ptype = type(p)
    plain, selectors = _safe_parameter_types()
    if ptype in plain:
        return
    if ptype in selectors:
        if p.objects is None:
            raise UnsafeserializableException(
                f"Parameter {p.name!r} ({ptype.__name__}) has unspecified objects."
            )
        for obj in p.objects:
            if _is_rx(obj) or not _is_safe_scalar(obj):
                raise UnsafeserializableException(
                    f"Parameter {p.name!r} ({ptype.__name__}) contains non-primitive "
                    f"or non-finite option of type {type(obj).__name__!r}."
                )
        return
    if ptype is ParamList:
        if not p.is_instance:
            raise UnsafeserializableException(
                f"Parameter {p.name!r} (List) with is_instance=False cannot be safely serialized."
            )
        if p.item_type is not None:
            _check_safe_type_spec(p, p.item_type, registry)
        return
    if ptype is ClassSelector:
        _check_safe_type_spec(p, p.class_, registry)
        return
    raise UnsafeserializableException(
        f"Parameter {p.name!r} of type {ptype.__name__} is not allowed under safe=True. "
        "Mark runtime/non-config parameters with serializable=False to exclude them."
    )


_NO_EXISTING = object()
_INVALID = object()


@dataclass
class _Context:
    """Options and state shared by one to_dict, from_dict or schema call and its nested calls."""

    safe: bool
    registry: dict[str, type[Parameterized]]
    type_key: str = 'type'
    exclude_defaults: bool = False
    secret_handler: Callable[[str, t.Any, Parameter], t.Any] | None = None
    include_preserved: bool = True
    unknown: t.Literal['error', 'ignore', 'preserve'] = 'error'
    secret_resolver: Callable[[str, t.Any, Parameter], t.Any] | None = None
    reverse_registry: dict[type[Parameterized], str] = field(default_factory=dict)
    defs: dict[str, dict[str, t.Any]] = field(default_factory=dict)
    def_names: dict[tuple[type[Parameterized], str, bool], str] = field(default_factory=dict)
    visiting: set[tuple[type[Parameterized], str, bool]] = field(default_factory=set)

    @classmethod
    def create(cls, safe: bool, registry: Mapping[str, type[Parameterized]] | None, type_key: str, **kwargs) -> _Context:
        reg = _validate_registry(registry, type_key)
        reverse: dict[type[Parameterized], str] = {}
        for tag, subcls in reg.items():
            reverse.setdefault(subcls, tag)
        return cls(safe=safe, registry=reg, type_key=type_key, reverse_registry=reverse, **kwargs)

    def matching(self, target_types: tuple[type, ...]) -> list[tuple[str, type[Parameterized]]]:
        """Registry entries that subclass any Parameterized type in ``target_types``."""
        param_types, _ = _split_types(target_types)
        if not param_types:
            return []
        return [(tag, sub) for tag, sub in self.registry.items() if issubclass(sub, param_types)]

    def mixes_dict(self, target_types: tuple[type, ...]) -> bool:
        """Whether plain dicts and registered Parameterized types share a parameter."""
        return dict in target_types and bool(self.matching(target_types))

    def def_name(self, subcls: type[Parameterized], tag: str, require_tag: bool) -> str:
        """Return a unique, stable JSON-Pointer-safe ``$defs`` key for ``(subcls, tag, require_tag)``."""
        key = (subcls, tag, require_tag)
        if key in self.def_names:
            return self.def_names[key]
        safe_cls = _DEF_NAME_UNSAFE_RE.sub('_', subcls.__name__).strip('_') or 'Parameterized'
        safe_tag = _DEF_NAME_UNSAFE_RE.sub('_', tag).strip('_') or 'tag'
        base = candidate = f'{safe_cls}__{safe_tag}'
        used = set(self.def_names.values())
        suffix = 2
        while candidate in used:
            candidate = f'{base}_{suffix}'
            suffix += 1
        self.def_names[key] = candidate
        return candidate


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

    Per-type behaviour follows Param's convention: each Parameter's own
    ``serialize``/``deserialize`` and ``_validate`` do the work, and the
    ``<ptype>_to_dict``/``<ptype>_from_dict`` methods below, found along the
    Parameter's MRO, only cover the types whose dict form differs (dates and
    nested Parameterized). The JSON Schema keywords for each type come from
    :mod:`param._jsonschema`, which also checks the wire types of incoming
    values.

    Target classes, registered implementations, constructors,
    ``default_factory`` callables, watchers, and ``secret_handler`` /
    ``secret_resolver`` hooks are application code and must be trusted and
    audited by the caller.
    """

    @classmethod
    def _hook(cls, p: Parameter, suffix: str) -> Callable[..., t.Any]:
        for klass in type(p).__mro__:
            method = getattr(cls, f'{klass.__name__.lower()}_{suffix}', None)
            if method is not None:
                return method
        raise AttributeError(f'No {suffix} method for {type(p).__name__}.')

    # Serialization (Parameterized -> dict)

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
        """
        Serialize a Parameterized instance or class to a plain Python dict.

        Auto-generated instance names are omitted since they are not configuration.
        """
        ctx = _Context.create(
            safe, registry, type_key, exclude_defaults=exclude_defaults,
            secret_handler=secret_handler, include_preserved=include_preserved,
        )
        return cls._to_dict(pobj, ctx, subset)

    @classmethod
    def _to_dict(
        cls,
        pobj: Parameterized | type[Parameterized],
        ctx: _Context,
        subset: Iterable[str] | None = None,
        active_type_key: str | None = None,
    ) -> dict[str, t.Any]:
        from ._utils import Skip, _is_auto_name

        target_cls = pobj if isinstance(pobj, type) else type(pobj)
        model_required: frozenset[str] = getattr(target_cls, '_model_required', frozenset())
        params = t.cast('t.Any', pobj).param
        all_params = params.objects('existing')
        subset_set = set(subset) if subset is not None else None
        out: dict[str, t.Any] = {}

        for name, p in all_params.items():
            if (subset_set is not None and name not in subset_set) or not p.serializable:
                continue
            if ctx.safe:
                _check_safe_parameter(p, ctx.registry)
            value = params.get_value_generator(name)
            if (
                name == 'name' and not isinstance(pobj, type) and isinstance(value, str)
                and _is_auto_name(target_cls.__name__, value)
            ):
                continue
            if (
                ctx.exclude_defaults and name not in model_required
                and cls._is_default_value(pobj, p, value, ctx)
            ):
                continue
            if not p.secret:
                out[name] = cls._value_to_dict(p, value, ctx, name)
            elif ctx.secret_handler is None:
                out[name] = None if value is None else REDACTED
            else:
                handled = ctx.secret_handler(name, value, p)
                if handled is not Skip:
                    out[name] = _sanitize_primitive_to_dict(handled, name) if ctx.safe else handled

        if ctx.include_preserved and subset_set is None and not isinstance(pobj, type):
            for k, v in (pobj._param__private.unknown_values or {}).items():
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
                if k == active_type_key or (ctx.registry and k == ctx.type_key):
                    raise UnsafeserializableException(
                        f"Preserved unknown key {k!r} collides with active type "
                        f"discriminator {ctx.type_key!r} on {target_cls.__name__}."
                    )
                out[k] = _sanitize_primitive_to_dict(v, k) if ctx.safe else copy.deepcopy(v)
        return out

    @classmethod
    def _is_default_value(
        cls, pobj: Parameterized | type[Parameterized], p: Parameter, value: t.Any, ctx: _Context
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
            full = replace(ctx, exclude_defaults=False)
            return cls._to_dict(value, full) == cls._to_dict(default, full)
        return Comparator.is_equal(value, default)

    @classmethod
    def _value_to_dict(cls, p: Parameter, value: t.Any, ctx: _Context, path: str) -> t.Any:
        if _is_rx(value):
            if ctx.safe:
                raise UnsafeserializableException(
                    f"Parameter {path!r} holds a reactive expression (rx) which cannot be safely serialized."
                )
            return value
        if value is None:
            return None
        return cls._hook(p, 'to_dict')(p, value, ctx, path)

    @classmethod
    def _nested_to_dict(cls, val: Parameterized, ctx: _Context, path: str) -> dict[str, t.Any]:
        tag = ctx.reverse_registry.get(type(val))
        if ctx.safe and tag is None:
            raise UnsafeserializableException(
                f"Nested Parameterized instance of {type(val).__name__!r} at {path!r} "
                "is not in the closed registry."
            )
        nested = cls._to_dict(val, ctx, active_type_key=ctx.type_key if tag is not None else None)
        if tag is None:
            return nested
        if ctx.type_key in nested:
            raise UnsafeserializableException(
                f"Serialized nested object at {path!r} contains key {ctx.type_key!r}, "
                "which collides with the active type discriminator."
            )
        return {ctx.type_key: tag, **nested}

    @classmethod
    def _item_to_dict(cls, value: t.Any, mixes_dict: bool, ctx: _Context, path: str) -> t.Any:
        """Serialize a ClassSelector value or List item, which may be a nested Parameterized."""
        from .parameterized import Parameterized
        if isinstance(value, Parameterized):
            return cls._nested_to_dict(value, ctx, path)
        if mixes_dict and isinstance(value, dict) and ctx.type_key in value:
            raise UnsafeserializableException(
                f"Plain dict at {path!r} cannot contain discriminator key "
                f"{ctx.type_key!r} when mixed with registered Parameterized types."
            )
        return _sanitize_primitive_to_dict(value, path)

    @classmethod
    def parameter_to_dict(cls, p: Parameter, value: t.Any, ctx: _Context, path: str) -> t.Any:
        out = p.serialize(value)
        if not ctx.safe:
            return copy.deepcopy(out) if type(out) in (dict, list) else out
        out = _sanitize_primitive_to_dict(out, path)
        wire = _js.parameter_schema(p, _wire_types_schema)
        for loc, reason, _ in _js.check(wire or {}, out):
            raise UnsafeserializableException(f'{_format_error_path((path, *loc))}: {reason}')
        return out

    dict_to_dict = parameter_to_dict

    @classmethod
    def date_to_dict(cls, p: Parameter, value: t.Any, ctx: _Context, path: str) -> t.Any:
        return p.to_iso(value)

    calendardate_to_dict = date_to_dict

    @classmethod
    def daterange_to_dict(cls, p: Parameter, value: t.Any, ctx: _Context, path: str) -> t.Any:
        from .parameters import Date
        return [Date.to_iso(v) for v in value]

    @classmethod
    def calendardaterange_to_dict(cls, p: Parameter, value: t.Any, ctx: _Context, path: str) -> t.Any:
        from .parameters import CalendarDate
        return [CalendarDate.to_iso(v) for v in value]

    @classmethod
    def list_to_dict(cls, p: Parameter, value: t.Any, ctx: _Context, path: str) -> t.Any:
        from .parameterized import Parameterized
        if not ctx.safe:
            return [cls._nested_to_dict(v, ctx, f'{path}[{i}]') if isinstance(v, Parameterized) else v
                    for i, v in enumerate(value)]
        mixes_dict = p.item_type is not None and ctx.mixes_dict(_type_tuple(p.item_type))
        return [cls._item_to_dict(v, mixes_dict, ctx, f'{path}[{i}]') for i, v in enumerate(value)]

    @classmethod
    def classselector_to_dict(cls, p: Parameter, value: t.Any, ctx: _Context, path: str) -> t.Any:
        from .parameterized import Parameterized
        if not ctx.safe:
            return cls._nested_to_dict(value, ctx, path) if isinstance(value, Parameterized) else p.serialize(value)
        return cls._item_to_dict(value, ctx.mixes_dict(_type_tuple(p.class_)), ctx, path)

    # Deserialization (dict -> Parameterized)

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
        ctx = _Context.create(safe, registry, type_key, unknown=unknown, secret_resolver=secret_resolver)
        return cls._from_dict(pobj, data, ctx, subset)

    @classmethod
    def _from_dict(
        cls,
        pobj: Parameterized | type[Parameterized],
        data: Mapping[str, t.Any],
        ctx: _Context,
        subset: Iterable[str] | None = None,
        existing_for_secrets: Parameterized | None = None,
        require_existing_for_redacted: bool = False,
    ) -> t.Any:
        target_cls, deserialized, preserved = cls._validate_dict(
            pobj, data, ctx, subset, existing_for_secrets, require_existing_for_redacted,
        )
        is_instance = not isinstance(pobj, type)
        instance: t.Any = pobj
        if not is_instance or deserialized:
            action = 'update' if is_instance else 'construct'
            sensitive_err: ValidationError | None = None
            try:
                if is_instance:
                    t.cast('t.Any', pobj).param.update(deserialized)
                else:
                    instance = target_cls(**deserialized)
            except Exception as exc:
                code = 'type_error' if isinstance(exc, TypeError) else 'value_error'
                if ctx.secret_resolver is not None or _contains_secret_parameter(pobj, target_cls, deserialized):
                    # Raised outside the except block so the original message,
                    # which may contain a secret, is not chained.
                    sensitive_err = ValidationError(
                        [{'loc': (), 'reason': f'Failed to {action} {target_cls.__name__} ({type(exc).__name__}).', 'code': code}],
                        cls_name=target_cls.__name__,
                    )
                elif isinstance(exc, (ValueError, TypeError)):
                    raise ValidationError(
                        [{'loc': (), 'reason': str(exc), 'code': code}], cls_name=target_cls.__name__,
                    ) from exc
                else:
                    raise
            if sensitive_err is not None:
                raise sensitive_err
        if preserved:
            priv = t.cast('t.Any', instance)._param__private
            if priv.unknown_values is None or not is_instance:
                priv.unknown_values = dict(preserved)
            else:
                priv.unknown_values.update(preserved)
        return instance

    @classmethod
    def _validate_dict(
        cls,
        pobj: Parameterized | type[Parameterized],
        data: Mapping[str, t.Any],
        ctx: _Context,
        subset: Iterable[str] | None = None,
        existing_for_secrets: Parameterized | None = None,
        require_existing_for_redacted: bool = False,
    ) -> tuple[type[Parameterized], dict[str, t.Any], dict[str, t.Any]]:
        """
        Validate ``data`` against ``pobj`` without modifying it.

        Returns ``(target_cls, deserialized, preserved)`` or raises an
        aggregated :class:`ValidationError`.
        """
        from ._utils import _is_auto_name
        from .parameterized import Comparator

        if ctx.unknown not in ('error', 'ignore', 'preserve'):
            raise ValueError(
                f"unknown must be one of 'error', 'ignore', or 'preserve', got {ctx.unknown!r}."
            )
        is_instance = not isinstance(pobj, type)
        base_cls = t.cast('type[Parameterized]', type(pobj) if is_instance else pobj)
        if not isinstance(data, Mapping):
            raise ValidationError(
                [{'loc': (), 'reason': f'Expected a mapping, got {type(data).__name__}.', 'code': 'type_error'}],
                cls_name=base_cls.__name__,
            )

        target_cls = base_cls
        working_data = dict(data)
        errors: list[dict[str, t.Any]] = []
        type_key = ctx.type_key

        # Top-level polymorphic dispatch when registry is supplied and type_key is present.
        if ctx.registry and type_key in working_data and type_key not in base_cls.param:
            tag = working_data.pop(type_key)
            if is_instance:
                if type(tag) is not str or ctx.registry.get(tag) is not target_cls:
                    _add_error(
                        errors, (type_key,),
                        f'Registry type {tag!r} does not match instance class {target_cls.__name__}.',
                        'type_error',
                    )
            elif type(tag) is not str or tag not in ctx.registry:
                raise ValidationError(
                    [{'loc': (type_key,), 'reason': f'Unknown registry type {tag!r}.', 'code': 'unknown_registry_type'}],
                    cls_name=base_cls.__name__,
                )
            elif not issubclass(ctx.registry[tag], base_cls):
                raise ValidationError(
                    [{
                        'loc': (type_key,),
                        'reason': (
                            f'Registry type {tag!r} ({ctx.registry[tag].__name__}) is not a '
                            f'subclass of {base_cls.__name__}.'
                        ),
                        'code': 'type_error',
                    }],
                    cls_name=base_cls.__name__,
                )
            else:
                target_cls = ctx.registry[tag]

        all_params = (t.cast('t.Any', pobj).param if is_instance else target_cls.param).objects('existing')
        subset_set = set(subset) if subset is not None else None
        serializable_params: dict[str, Parameter] = {}
        for name, p in all_params.items():
            if (subset_set is not None and name not in subset_set) or not p.serializable:
                continue
            if ctx.safe:
                _check_safe_parameter(p, ctx.registry)
            serializable_params[name] = p

        if not is_instance:
            for req_name in sorted(getattr(target_cls, '_model_required', frozenset())):
                if req_name in serializable_params and req_name not in working_data:
                    _add_error(errors, (req_name,), f'Missing required parameter {req_name!r}.', 'missing_field')

        deserialized: dict[str, t.Any] = {}
        preserved: dict[str, t.Any] = {}
        existing_source = pobj if is_instance else existing_for_secrets
        has_existing = is_instance or existing_for_secrets is not None or require_existing_for_redacted

        for key, raw_val in working_data.items():
            # Checked before the unknown policy so non-string keys (e.g. YAML
            # null/int keys) never raise a raw TypeError or get preserved.
            if type(key) is not str:
                _add_error(errors, (str(key),), f'Object key must be a string, got {type(key).__name__}.', 'type_error')
                continue

            if key not in serializable_params:
                if key in all_params:
                    # serializable=False or outside subset: never preserved.
                    if ctx.unknown == 'error':
                        reason = (
                            f'Parameter {key!r} is not serializable on {target_cls.__name__}.'
                            if not all_params[key].serializable
                            else f'Parameter {key!r} is not in the allowed subset for {target_cls.__name__}.'
                        )
                        _add_error(errors, (key,), reason, 'unknown_field')
                elif ctx.unknown == 'error':
                    _add_error(errors, (key,), f'Unknown parameter {key!r} for {target_cls.__name__}.', 'unknown_field')
                elif ctx.unknown == 'preserve':
                    if ctx.safe:
                        err_before = len(errors)
                        cleaned = _validate_primitive_from_dict(raw_val, (key,), errors)
                        if len(errors) == err_before:
                            preserved[key] = cleaned
                    else:
                        preserved[key] = copy.deepcopy(raw_val)
                continue

            # Auto-generated names (e.g. from another instance's to_dict) are
            # not configuration; applying them would trip the constant check.
            if is_instance and key == 'name' and isinstance(raw_val, str) and _is_auto_name(target_cls.__name__, raw_val):
                continue

            p = serializable_params[key]
            if p.secret:
                if ctx.secret_resolver is not None:
                    try:
                        raw_val = ctx.secret_resolver(key, raw_val, p)
                    except Exception as exc:
                        _add_error(errors, (key,), f'Failed to resolve secret {key!r} ({type(exc).__name__}).', 'secret_error')
                        continue
                # The redaction marker carries no value: keep the live value on
                # an instance, carry over a matching nested child's value, reject
                # it for a nested update without one, and use the default on
                # fresh construction.
                if type(raw_val) is str and raw_val == REDACTED:
                    if is_instance:
                        continue
                    if existing_for_secrets is not None:
                        if not p.readonly:
                            deserialized[key] = getattr(existing_for_secrets, key)
                    elif require_existing_for_redacted:
                        _add_error(
                            errors, (key,),
                            f'Cannot preserve redacted secret {key!r} without an unambiguous matching existing instance.',
                            'secret_error',
                        )
                    continue

            err_before = len(errors)
            existing = getattr(existing_source, key) if existing_source is not None else (
                None if has_existing else _NO_EXISTING
            )
            parsed = cls._value_from_dict(p, raw_val, ctx, (key,), errors, existing)
            if p.secret:
                _redact_secret_errors(errors, err_before, key)
            if parsed is _INVALID:
                continue

            if p.readonly or (is_instance and p.constant):
                current = p.default if (p.readonly and not is_instance) else getattr(pobj, key)
                if not Comparator.is_equal(parsed, current):
                    if p.readonly:
                        _add_error(errors, (key,), f'Read-only parameter {key!r} cannot be modified.', 'readonly')
                    else:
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
    def _value_from_dict(
        cls,
        p: Parameter,
        raw: t.Any,
        ctx: _Context,
        loc: tuple[str | int, ...],
        errors: list[dict[str, t.Any]],
        existing: t.Any = _NO_EXISTING,
    ) -> t.Any:
        """
        Convert one incoming value with the Parameter's ``<ptype>_from_dict``
        hook and validate it with the Parameter's own validation, without
        mutating the Parameter. Returns ``_INVALID`` after recording errors.
        """
        from .parameters import ListSelector, Selector

        if raw is None:
            if p.allow_None or (isinstance(p, Selector) and not isinstance(p, ListSelector) and None in p.objects):
                return None
            _add_error(errors, loc, f"Parameter {p.name!r} does not allow None.", 'value_error')
            return _INVALID
        start = len(errors)
        try:
            parsed = cls._hook(p, 'from_dict')(p, raw, ctx, loc, errors, existing)
            if len(errors) > start:
                return _INVALID
            # Selector._validate would add a new value to the live objects,
            # so only the value check runs here; assignment does the rest.
            if isinstance(p, Selector):
                if isinstance(p, ListSelector):
                    p._validate_type(parsed)
                if p.check_on_set:
                    p._validate_value(parsed)
            else:
                p._validate(parsed)
        except (ValueError, TypeError) as exc:
            _add_error(errors, loc, str(exc), 'type_error' if isinstance(exc, TypeError) else 'value_error')
            return _INVALID
        return parsed

    @classmethod
    def parameter_from_dict(cls, p, raw, ctx, loc, errors, existing):
        if isinstance(raw, tuple):
            raw = list(raw)
        wire = _js.parameter_schema(p, _wire_types_schema) or {}
        # The type of the value is checked before its contents and options.
        issues = [] if 'enum' in wire else _js.check({k: v for k, v in wire.items() if k in ('type', 'anyOf')}, raw, loc)
        if not issues and ctx.safe:
            start = len(errors)
            raw = _validate_primitive_from_dict(raw, loc, errors)
            if len(errors) > start:
                return None
        if not issues:
            issues = _js.check(wire, raw, loc)
        for err_loc, reason, code in issues:
            _add_error(errors, err_loc, reason, code)
        if issues or ctx.safe:
            return None if issues else p.deserialize(raw)
        try:
            return p.deserialize(raw)
        except Exception as exc:
            raise ValueError(str(exc)) from exc

    dict_from_dict = parameter_from_dict
    listselector_from_dict = parameter_from_dict

    @classmethod
    def selector_from_dict(cls, p, raw, ctx, loc, errors, existing):
        if ctx.safe and isinstance(raw, (list, dict)):
            _add_error(errors, loc, f'Expected a primitive value, got {type(raw).__name__}.', 'unsafe_value')
            return None
        return cls.parameter_from_dict(p, raw, ctx, loc, errors, existing)

    @classmethod
    def date_from_dict(cls, p, raw, ctx, loc, errors, existing):
        return p.from_iso(raw)

    calendardate_from_dict = date_from_dict

    @classmethod
    def _date_pair_from_dict(cls, kind, raw, loc, errors):
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            what = 'date' if kind.__name__ == 'CalendarDate' else 'date/datetime'
            raise TypeError(f'Expected a 2-element list of ISO-8601 {what} strings.')
        items = []
        for i, elem in enumerate(raw):
            try:
                items.append(kind.from_iso(elem))
            except (TypeError, ValueError) as exc:
                _add_error(errors, (*loc, i), str(exc), 'type_error' if isinstance(exc, TypeError) else 'value_error')
        return tuple(items)

    @classmethod
    def daterange_from_dict(cls, p, raw, ctx, loc, errors, existing):
        from .parameters import Date
        return cls._date_pair_from_dict(Date, raw, loc, errors)

    @classmethod
    def calendardaterange_from_dict(cls, p, raw, ctx, loc, errors, existing):
        from .parameters import CalendarDate
        return cls._date_pair_from_dict(CalendarDate, raw, loc, errors)

    @classmethod
    def list_from_dict(cls, p, raw, ctx, loc, errors, existing):
        param_types, prim_types = _split_types(_type_tuple(p.item_type))
        if p.item_type is None or not param_types:
            return cls.parameter_from_dict(p, raw, ctx, loc, errors, existing)
        if not isinstance(raw, list):
            raise TypeError(f'Expected a list, got {type(raw).__name__}.')
        candidates = (
            cls._existing_list_candidates(existing, raw, param_types, dict in prim_types, ctx)
            if existing is not _NO_EXISTING else [None] * len(raw)
        )
        return [
            cls._item_from_dict(
                elem, param_types, prim_types, ctx, (*loc, i), errors,
                candidates[i], existing is not _NO_EXISTING,
            )
            for i, elem in enumerate(raw)
        ]

    @classmethod
    def classselector_from_dict(cls, p, raw, ctx, loc, errors, existing):
        param_types, prim_types = _split_types(_type_tuple(p.class_))
        if not param_types:
            return cls.parameter_from_dict(p, raw, ctx, loc, errors, existing)
        has_existing = existing is not _NO_EXISTING
        from .parameterized import Parameterized
        return cls._item_from_dict(
            raw, param_types, prim_types, ctx, loc, errors,
            existing if has_existing and isinstance(existing, Parameterized) else None, has_existing,
        )

    @classmethod
    def _item_from_dict(
        cls,
        raw: t.Any,
        param_types: tuple[type, ...],
        prim_types: tuple[type, ...],
        ctx: _Context,
        loc: tuple[str | int, ...],
        errors: list[dict[str, t.Any]],
        existing: Parameterized | None,
        has_existing: bool,
    ) -> t.Any:
        """
        Deserialize a ClassSelector value or List item that may be a nested
        Parameterized. When a plain ``dict`` type coexists with registered
        Parameterized types, mappings with the ``type_key`` are reserved for
        registered objects and other mappings stay plain dicts.
        """
        if not isinstance(raw, Mapping) or (
            dict in prim_types and (ctx.type_key not in raw or (not ctx.safe and not ctx.matching(param_types)))
        ):
            if not prim_types:
                if not ctx.safe:
                    return raw
                _add_error(errors, loc, f'Expected a mapping for nested object, got {type(raw).__name__}.', 'type_error')
                return None
            type_errors = _js.check(_js.types_schema(prim_types), raw, loc)
            for err_loc, reason, code in type_errors:
                _add_error(errors, err_loc, reason, code)
            if type_errors:
                return None
            if ctx.safe:
                return _validate_primitive_from_dict(raw, loc, errors)
            return copy.deepcopy(raw)
        return cls._nested_from_dict(raw, param_types, ctx, loc, errors, existing, has_existing, dict in prim_types)

    @classmethod
    def _nested_target(
        cls, raw: Mapping[t.Any, t.Any], target_types: tuple[type, ...], ctx: _Context, require_tag: bool,
    ) -> tuple[type[Parameterized] | None, tuple[tuple[str | int, ...], str, str] | None]:
        """Resolve the class for a nested mapping: ``(class, None)`` or ``(None, error)``."""
        matching = ctx.matching(target_types)
        allowed = sorted(tag for tag, _ in matching)
        if not matching:
            # Under safe=True unregistered targets were refused up front.
            param_types, _ = _split_types(target_types)
            if len(param_types) == 1:
                return t.cast('type[Parameterized]', param_types[0]), None
            return None, ((), 'Cannot resolve nested Parameterized class without registry.', 'unregistered_type')
        type_key = ctx.type_key
        if type_key not in raw:
            if not require_tag and len(matching) == 1:
                return matching[0][1], None
            return None, ((type_key,), f'Missing required type discriminator {type_key!r}. Allowed types: {allowed!r}.', 'missing_type')
        tag = raw[type_key]
        if type(tag) is not str or tag not in ctx.registry:
            return None, ((type_key,), f'Unknown registry type {tag!r}. Allowed types: {allowed!r}.', 'unknown_registry_type')
        candidate = ctx.registry[tag]
        if not issubclass(candidate, target_types):
            return None, (
                (type_key,),
                f'Registry type {tag!r} ({candidate.__name__}) is not a valid subclass for this parameter.',
                'type_error',
            )
        return candidate, None

    @classmethod
    def _nested_from_dict(
        cls,
        raw: Mapping[t.Any, t.Any],
        target_types: tuple[type, ...],
        ctx: _Context,
        loc: tuple[str | int, ...],
        errors: list[dict[str, t.Any]],
        existing: Parameterized | None,
        require_existing_for_redacted: bool,
        require_tag: bool,
    ) -> Parameterized | None:
        target_cls, error = cls._nested_target(raw, target_types, ctx, require_tag)
        if target_cls is None or error is not None:
            err_loc, reason, code = error or ((), 'Cannot resolve nested Parameterized class.', 'type_error')
            _add_error(errors, (*loc, *err_loc), reason, code)
            return None
        data = {k: v for k, v in raw.items() if k != ctx.type_key or not ctx.matching(target_types)}
        try:
            return cls._from_dict(
                target_cls, data, ctx,
                existing_for_secrets=existing if type(existing) is target_cls else None,
                require_existing_for_redacted=require_existing_for_redacted,
            )
        except ValidationError as exc:
            for sub_err in exc.errors:
                _add_error(errors, (*loc, *sub_err['loc']), sub_err['reason'], sub_err['code'])
            return None

    @classmethod
    def _matches_existing_item(cls, existing_item: Parameterized, raw: Mapping[t.Any, t.Any], ctx: _Context) -> bool:
        from ._utils import _is_auto_name
        plain = replace(ctx, secret_handler=None, include_preserved=True)
        try:
            full = cls._to_dict(existing_item, replace(plain, exclude_defaults=False))
            minimal = cls._to_dict(existing_item, replace(plain, exclude_defaults=True))
        except Exception:
            return False
        item_cls_name = type(existing_item).__name__
        incoming = {
            k: v for k, v in raw.items()
            if k != ctx.type_key and not (k == 'name' and isinstance(v, str) and _is_auto_name(item_cls_name, v))
        }
        return all(k in full and full[k] == v for k, v in incoming.items()) and all(k in incoming for k in minimal)

    @classmethod
    def _existing_list_candidates(
        cls,
        existing_list: t.Any,
        raw_list: list[t.Any],
        param_types: tuple[type, ...],
        has_plain_dict: bool,
        ctx: _Context,
    ) -> list[Parameterized | None]:
        """
        Pair incoming list items with existing children (to carry over redacted
        secrets) when a class appears once in both lists at the same index, or
        the item matches the child's own serialized state.
        """
        from .parameterized import Parameterized
        n = len(raw_list)
        if not isinstance(existing_list, list) or len(existing_list) != n:
            return [None] * n
        targets = [
            cls._nested_target(elem, param_types, ctx, has_plain_dict)[0]
            if isinstance(elem, Mapping) and (not has_plain_dict or ctx.type_key in elem) else None
            for elem in raw_list
        ]
        existing_counts = Counter(type(ex) for ex in existing_list if isinstance(ex, Parameterized))
        incoming_counts = Counter(tcls for tcls in targets if tcls is not None)
        candidates: list[Parameterized | None] = [None] * n
        for i, (elem, ex, tcls) in enumerate(zip(raw_list, existing_list, targets)):
            if not isinstance(ex, Parameterized) or tcls is not type(ex):
                continue
            if (existing_counts[tcls] == 1 and incoming_counts[tcls] == 1) or (
                isinstance(elem, Mapping) and cls._matches_existing_item(ex, elem, ctx)
            ):
                candidates[i] = ex
        return candidates

    # JSON Schema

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
        ctx = _Context.create(safe, registry, type_key, unknown=unknown, include_preserved=False)
        result = cls._object_schema(pobj, ctx, subset, include_meta_schema=True)
        if ctx.defs:
            result['$defs'] = ctx.defs
        return result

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
        _ctx: _Context | None = None,
        _is_required: bool = False,
    ) -> dict[str, t.Any]:
        """Generate a Draft 2020-12 JSON Schema for a single Parameter."""
        from .parameterized import Undefined
        from .parameters import ListSelector, Selector

        ctx = _ctx or _Context.create(safe, registry, type_key, unknown=unknown, include_preserved=False)
        if ctx.safe:
            _check_safe_parameter(p, ctx.registry)

        type_schema = _js.parameter_schema(p, lambda types: cls._types_schema(types, ctx))
        if type_schema is None:
            type_schema = JSONSerialization.param_schema(ptype, p, safe=False, subset=subset)
        if p.secret:
            type_schema = _js.secret(_js.hide_options(type_schema))

        enum_has_none = (
            isinstance(p, Selector) and not isinstance(p, ListSelector) and None in type_schema.get('enum', ())
        )
        if p.allow_None and type_schema and not enum_has_none:
            prop_schema = _js.nullable(type_schema)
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
        if not (p.secret or _is_required or p.default_factory is not None or p.default is Undefined):
            try:
                prop_schema['default'] = cls._value_to_dict(p, p.default, ctx, p.name or '')
            except UnsafeserializableException:
                if ctx.safe:
                    raise
        return prop_schema

    @classmethod
    def _types_schema(cls, types: tuple[type, ...], ctx: _Context) -> dict[str, t.Any] | None:
        """Return the schema for a ``List.item_type`` or ``ClassSelector.class_`` of primitives and registered classes."""
        param_types, prim_types = _split_types(types)
        mixes_dict = bool(param_types) and ctx.mixes_dict(types)
        parts = []
        if prim_types:
            parts.append(_js.types_schema(prim_types, exclude_key=ctx.type_key if mixes_dict else None))
        if param_types:
            parts.append(cls._nested_schema(param_types, ctx, force_require_tag=mixes_dict))
        if len(parts) > 1:
            return {'anyOf': parts}
        return parts[0] if parts else None

    @classmethod
    def _nested_schema(
        cls, target_types: tuple[type, ...], ctx: _Context, force_require_tag: bool = False
    ) -> dict[str, t.Any]:
        matching = ctx.matching(target_types)
        if not matching:
            return {'type': 'object'}
        require_tag = force_require_tag or len(matching) > 1
        branches: list[dict[str, t.Any]] = []
        for tag, subcls in matching:
            visit_key = (subcls, tag, require_tag)
            def_name = ctx.def_name(subcls, tag, require_tag)
            ref = {'$ref': f'#/$defs/{def_name}'}
            if visit_key in ctx.visiting:
                ctx.defs.setdefault(def_name, {})
                branches.append(ref)
                continue
            ctx.visiting.add(visit_key)
            try:
                sub = cls._object_schema(subcls, ctx)
            finally:
                ctx.visiting.discard(visit_key)
            sub['properties'] = {**sub.get('properties', {}), ctx.type_key: {'const': tag}}
            if require_tag:
                sub['required'] = sorted({*sub.get('required', []), ctx.type_key})
            # A recursive reference to this class was recorded: hoist it into $defs.
            if def_name in ctx.defs:
                ctx.defs[def_name] = sub
                branches.append(ref)
            else:
                branches.append(sub)
        return branches[0] if len(branches) == 1 else {'oneOf': branches}

    @classmethod
    def _object_schema(
        cls,
        pobj: Parameterized | type[Parameterized],
        ctx: _Context,
        subset: Iterable[str] | None = None,
        include_meta_schema: bool = False,
    ) -> dict[str, t.Any]:
        target_cls = pobj if isinstance(pobj, type) else type(pobj)
        subset_set = set(subset) if subset is not None else None
        model_required: frozenset[str] = getattr(target_cls, '_model_required', frozenset())
        properties: dict[str, dict[str, t.Any]] = {}
        for name, p in t.cast('t.Any', pobj).param.objects('existing').items():
            if (subset_set is not None and name not in subset_set) or not p.serializable:
                continue
            properties[name] = cls.param_schema(
                type(p).__name__, p, _ctx=ctx, _is_required=name in model_required,
            )
        schema: dict[str, t.Any] = {}
        if include_meta_schema:
            schema['$schema'] = DRAFT_2020_12_SCHEMA
        schema['title'] = target_cls.__name__
        doc = textwrap.dedent(target_cls.__doc__ or '').strip()
        if doc:
            schema['description'] = doc
        schema['type'] = 'object'
        schema['properties'] = properties
        required = sorted(name for name in properties if name in model_required)
        if required:
            schema['required'] = required
        schema['additionalProperties'] = ctx.unknown != 'error'
        return schema

    # Serialization interface used by .param.serialize_parameters & co.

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
        _, deserialized, _ = cls._validate_dict(pobj, serialized, _Context.create(True, None, 'type'), subset)
        return deserialized

    @classmethod
    def serialize_parameter_value(cls, pobj: Parameterized | type[Parameterized], pname: str) -> t.Any:
        params = t.cast('t.Any', pobj).param
        p = params[pname]
        if not p.serializable:
            raise UnserializableException(f'Parameter {pname!r} is marked serializable=False.')
        ctx = _Context.create(True, None, 'type')
        _check_safe_parameter(p, ctx.registry)
        value = params.get_value_generator(pname)
        if p.secret:
            return None if value is None else REDACTED
        return cls._value_to_dict(p, value, ctx, pname)

    @classmethod
    def deserialize_parameter_value(
        cls, pobj: Parameterized | type[Parameterized], pname: str, value: t.Any
    ) -> t.Any:
        p = t.cast('t.Any', pobj).param[pname]
        if not p.serializable:
            raise ValidationError([{
                'loc': (pname,), 'reason': f'Parameter {pname!r} is not serializable.', 'code': 'unknown_field',
            }])
        ctx = _Context.create(True, None, 'type')
        _check_safe_parameter(p, ctx.registry)
        if p.secret and type(value) is str and value == REDACTED:
            raise ValidationError([{
                'loc': (pname,),
                'reason': f'Cannot deserialize redacted value for secret parameter {pname!r}.',
                'code': 'secret_error',
            }])
        errors: list[dict[str, t.Any]] = []
        parsed = cls._value_from_dict(p, value, ctx, (pname,), errors)
        if p.secret:
            _redact_secret_errors(errors, 0, pname)
        if errors:
            raise ValidationError(errors)
        return parsed
