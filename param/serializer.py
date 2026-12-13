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
import warnings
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
    errors[start:] = [{'loc': (name,), 'reason': _secret_reason(name), 'code': code}]


def _secret_reason(name: str) -> str:
    return f'Invalid value for secret parameter {name!r}.'


def _subset_names(subset: Iterable[str] | None) -> frozenset[str] | None:
    """Materialize a ``subset`` once; an iterator would be exhausted by its first use."""
    if subset is None or isinstance(subset, frozenset):
        return subset
    return frozenset(subset)


def _selected_fields(params: Mapping[str, Parameter], subset: Iterable[str] | None) -> dict[str, Parameter]:
    """Return the ``serializable=True`` parameters a (de)serialization call reads or writes."""
    subset_set = _subset_names(subset)
    return {
        name: p for name, p in params.items()
        if p.serializable and (subset_set is None or name in subset_set)
    }


def _redacted(value: t.Any) -> t.Any:
    """Return what a secret serializes to without a ``secret_handler``."""
    return None if value is None else REDACTED


def _is_redacted(p: Parameter, value: t.Any) -> bool:
    """Whether an incoming value is the redaction marker for a secret parameter."""
    return p.secret and type(value) is str and value == REDACTED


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

    Values are converted by the :class:`DictSerialization` core with
    ``safe=False`` and encoded with :meth:`dumps`, keeping the legacy
    ``Date``/``DateRange`` wire format. Deserialization validates every
    field and raises one aggregated :class:`ValidationError`.

    The per-parameter ``<ptype>_schema`` methods build the legacy schema
    returned by :meth:`schema`, which is deprecated in favour of
    ``.param.schema(mode='dict')``.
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
        """
        Return the legacy flat mapping of parameter names to per-parameter schemas.

        .. deprecated:: 2.6.0
           Use ``.param.schema(mode='dict')`` for a Draft 2020-12 JSON Schema.
        """
        from ._utils import ParamDeprecationWarning, _find_stack_level
        warnings.warn(
            "The legacy JSON schema (schema() with mode='json') has been deprecated and will be "
            "removed in a future version. Use schema(mode='dict') for a Draft 2020-12 JSON Schema.",
            category=ParamDeprecationWarning,
            stacklevel=_find_stack_level(),
        )
        return cls._legacy_schema(pobj, subset, safe=safe)

    @classmethod
    def _legacy_schema(
        cls,
        pobj: Parameterized | type[Parameterized],
        subset: Iterable[str] | None = None,
        *,
        safe: bool = False
    ) -> dict[str, t.Any]:
        schema: dict[str, t.Any] = {}
        params = t.cast('t.Any', pobj).param
        subset = _subset_names(subset)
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
        return cls.dumps(_JSONValues.serialize_parameters(pobj, subset))

    @classmethod
    def deserialize_parameters(
        cls,
        pobj: Parameterized | type[Parameterized],
        serialized: str,
        subset: Iterable[str] | None = None
    ) -> dict[str, t.Any]:
        data = cls.loads(serialized)
        subset = _subset_names(subset)
        # Keys outside an explicit subset are skipped rather than rejected.
        if subset is not None and isinstance(data, Mapping):
            data = {k: v for k, v in data.items() if k in subset}
        return _JSONValues.deserialize_parameters(pobj, data, subset)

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
        return cls.dumps(_JSONValues.serialize_parameter_value(pobj, pname))

    @classmethod
    def deserialize_parameter_value(
        cls, pobj: Parameterized | type[Parameterized], pname: str, value: str
    ) -> t.Any:
        return _JSONValues.deserialize_parameter_value(pobj, pname, cls.loads(value))

    # Custom Schemas

    @classmethod
    def class__schema(cls, class_: t.Any, safe: bool = False) -> dict[str, t.Any]:
        from .parameterized import Parameterized
        if isinstance(class_, tuple):
            return {'anyOf': [cls.class__schema(cls_) for cls_ in class_]}
        elif class_ in cls.json_schema_literal_types:
            return {'type': cls.json_schema_literal_types[class_]}
        elif issubclass(class_, Parameterized):
            return {'type': 'object', 'properties': cls._legacy_schema(class_, safe=safe)}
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
            allowed_types = [{'type': cls.json_schema_literal_types[type(obj)]}
                             for obj in p.objects.values()]
        except Exception:
            if safe is True:
                msg = ('Selector cannot be guaranteed to be safe for '
                       'serialization due to unserializable type in objects')
                raise UnsafeserializableException(msg)
            return {}
        if p.secret:
            return {}
        return {'anyOf': allowed_types, 'enum': list(p.objects)}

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


def _sanitize_primitive_to_dict(val: t.Any, path: str, _active: set[int] | None = None) -> t.Any:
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
    if not isinstance(val, (list, tuple, dict)):
        raise UnsafeserializableException(
            f"Value of type {type(val).__name__!r} at {path!r} is not safe for serialization."
        )
    active = set() if _active is None else _active
    if id(val) in active:
        raise UnsafeserializableException(f"Value at {path!r} contains a reference cycle.")
    active.add(id(val))
    try:
        if isinstance(val, dict):
            out: dict[str, t.Any] = {}
            for k, v in val.items():
                if type(k) is not str:
                    raise UnsafeserializableException(
                        f"Dictionary key {k!r} at {path!r} must be a str for safe serialization, "
                        f"got {type(k).__name__}."
                    )
                out[k] = _sanitize_primitive_to_dict(v, f'{path}.{k}' if path else k, active)
            return out
        return [_sanitize_primitive_to_dict(item, f'{path}[{i}]', active) for i, item in enumerate(val)]
    finally:
        active.discard(id(val))


# Limits for walking untrusted input, which may come from YAML with aliases.
_MAX_DEPTH = 200
_MAX_NODES = 1_000_000
# Every level of nested objects adds several stack frames, so it has a lower limit.
_MAX_NESTED_OBJECTS = 50


@dataclass
class _Walk:
    """Guards walks over untrusted containers against cycles, deep nesting and alias blow-up."""

    active: set[int] = field(default_factory=set)
    depth: int = 0
    nodes: int = 0
    objects: int = 0
    exhausted: bool = False

    def enter(self, val: t.Any, loc: tuple[str | int, ...], errors: list[dict[str, t.Any]]) -> bool:
        """Record entering a container; return False (after adding an error) if it must not be walked."""
        if id(val) in self.active:
            _add_error(errors, loc, 'Value contains a reference cycle.', 'value_error')
            return False
        if self.depth >= _MAX_DEPTH:
            _add_error(errors, loc, f'Value is nested more than {_MAX_DEPTH} levels deep.', 'value_error')
            return False
        self.active.add(id(val))
        self.depth += 1
        return True

    def leave(self, val: t.Any) -> None:
        self.active.discard(id(val))
        self.depth -= 1

    def count(self, loc: tuple[str | int, ...], errors: list[dict[str, t.Any]]) -> bool:
        """Count one value; return False once the input is over the size limit."""
        self.nodes += 1
        if self.nodes <= _MAX_NODES:
            return True
        if not self.exhausted:
            self.exhausted = True
            _add_error(errors, loc, f'Input has more than {_MAX_NODES} values.', 'value_error')
        return False


def _validate_primitive_from_dict(
    val: t.Any, loc: tuple[str | int, ...], errors: list[dict[str, t.Any]], walk: _Walk | None = None,
) -> t.Any:
    """Recursively validate a value from untrusted dict data as plain JSON-compatible primitives."""
    walk = _Walk() if walk is None else walk
    if not walk.count(loc, errors):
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
    if isinstance(val, (list, dict)):
        if not walk.enter(val, loc, errors):
            return None
        try:
            if isinstance(val, list):
                return [_validate_primitive_from_dict(item, (*loc, i), errors, walk) for i, item in enumerate(val)]
            out_dict: dict[str, t.Any] = {}
            for k, v in val.items():
                if type(k) is not str:
                    _add_error(
                        errors, (*loc, str(k)),
                        f'Dictionary key must be a string, got {type(k).__name__}.',
                        'type_error',
                    )
                    continue
                out_dict[k] = _validate_primitive_from_dict(v, (*loc, k), errors, walk)
            return out_dict
        finally:
            walk.leave(val)
    if _is_rx(val):
        reason = 'Reactive expression (rx) is not allowed in safe deserialization.'
    else:
        reason = (
            f'Value of type {type(val).__name__!r} is not a safe primitive '
            '(expected null, bool, int, float, str, list, or dict).'
        )
    _add_error(errors, loc, reason, 'unsafe_value')
    return None


def _wire_equal(a: t.Any, b: t.Any) -> bool:
    """
    Equality of (wire) values where booleans never equal numbers, recursing
    into dicts and lists; other values compare with :class:`Comparator`.
    """
    from .parameterized import Comparator
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) or isinstance(b, dict):
        return (
            isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys()
            and all(_wire_equal(a[k], b[k]) for k in a)
        )
    if isinstance(a, (list, tuple)) or isinstance(b, (list, tuple)):
        return (
            type(a) is type(b) and len(a) == len(b)
            and all(_wire_equal(x, y) for x, y in zip(a, b))
        )
    return Comparator.is_equal(a, b)


def _instance_policy(obj: Parameterized) -> dict[str, tuple[bool, bool]]:
    """Instance-level ``(secret, serializable)`` settings that differ from the class."""
    cls_params = type(obj).param.objects('existing')
    policy: dict[str, tuple[bool, bool]] = {}
    for name, ip in (obj._param__private.params or {}).items():
        cp = cls_params.get(name)
        if cp is not None and (ip.secret != cp.secret or ip.serializable != cp.serializable):
            policy[name] = (ip.secret, ip.serializable)
    return policy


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
    for tp in _js.type_tuple(class_spec):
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
class _Deferred:
    """A validated nested object, constructed once the whole input has validated."""

    cls: type[Parameterized]
    values: dict[str, t.Any]
    preserved: dict[str, t.Any]
    policy: dict[str, tuple[bool, bool]]
    loc: tuple[str | int, ...]
    # Location of the outermost secret field this object is nested in.
    secret_loc: tuple[str | int, ...] | None = None


def _rebase(value: t.Any, prefix: tuple[str | int, ...]) -> t.Any:
    """Move the locations of deferred objects from a nested frame to its parent's."""
    if isinstance(value, _Deferred):
        return replace(
            value,
            values={k: _rebase(v, prefix) for k, v in value.values.items()},
            loc=(*prefix, *value.loc),
            secret_loc=None if value.secret_loc is None else (*prefix, *value.secret_loc),
        )
    if _has_deferred(value):
        return [_rebase(v, prefix) for v in value]
    return value


def _mark_secret(value: t.Any, loc: tuple[str | int, ...]) -> t.Any:
    """Record that deferred objects sit inside the secret field at ``loc``."""
    if isinstance(value, _Deferred):
        return replace(
            value, values={k: _mark_secret(v, loc) for k, v in value.values.items()}, secret_loc=loc,
        )
    if _has_deferred(value):
        return [_mark_secret(v, loc) for v in value]
    return value


def _has_instance_policy(root: t.Any) -> bool:
    """Whether ``root`` or any Parameterized below it has instance-level secret/serializable settings."""
    from .parameterized import Parameterized
    from .parameters import ClassSelector, List as ParamList

    stack = [root]
    seen: set[int] = set()
    while stack:
        obj = stack.pop()
        if isinstance(obj, Parameterized):
            if id(obj) in seen:
                continue
            seen.add(id(obj))
            if _instance_policy(obj):
                return True
            params = obj.param.objects('existing')
            stack.extend(
                obj.param.get_value_generator(name, params)
                for name, p in params.items() if isinstance(p, (ClassSelector, ParamList))
            )
        elif isinstance(obj, (list, tuple)):
            stack.extend(obj)
    return False


def _has_deferred(value: t.Any) -> bool:
    return isinstance(value, _Deferred) or (
        type(value) is list and any(isinstance(v, _Deferred) for v in value)
    )


def _int_to_float(value: t.Any, prim_types: tuple[type, ...]) -> t.Any:
    """
    Convert a JSON integer to float where only ``float`` is accepted: both are
    a JSON ``number``, but Param's type checks reject an int for ``float``.
    """
    if type(value) is int and float in prim_types and int not in prim_types:
        try:
            return float(value)
        except OverflowError:
            return value
    return value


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
    walk: _Walk = field(default_factory=_Walk)
    serializing: set[int] = field(default_factory=set)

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

    # Whether the Serialization interface methods below run in safe mode.
    _safe: t.ClassVar[bool] = True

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
        return cls._to_dict(pobj, ctx, _subset_names(subset))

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
        out: dict[str, t.Any] = {}

        for name, p in _selected_fields(all_params, subset).items():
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
                out[name] = _redacted(value)
            else:
                handled = ctx.secret_handler(name, value, p)
                if handled is not Skip:
                    out[name] = _sanitize_primitive_to_dict(handled, name) if ctx.safe else handled

        if ctx.include_preserved and subset is None and not isinstance(pobj, type):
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
        from .parameterized import Parameterized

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
            return _wire_equal(cls._to_dict(value, full), cls._to_dict(default, full))
        return _wire_equal(value, default)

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
        if id(val) in ctx.serializing:
            raise UnsafeserializableException(
                f"Nested Parameterized instance at {path!r} contains a reference cycle."
            )
        ctx.serializing.add(id(val))
        try:
            nested = cls._to_dict(val, ctx, active_type_key=ctx.type_key if tag is not None else None)
        finally:
            ctx.serializing.discard(id(val))
        if tag is None:
            return nested
        if ctx.type_key in nested:
            raise UnsafeserializableException(
                f"Serialized nested object at {path!r} contains key {ctx.type_key!r}, "
                "which collides with the active type discriminator."
            )
        return {ctx.type_key: tag, **nested}

    @classmethod
    def _item_to_dict(cls, value: t.Any, types: tuple[type, ...], ctx: _Context, path: str) -> t.Any:
        """Serialize a ClassSelector value or List item, which may be a nested Parameterized."""
        from .parameterized import Parameterized
        if isinstance(value, Parameterized):
            return cls._nested_to_dict(value, ctx, path)
        if isinstance(value, dict) and ctx.type_key in value and ctx.mixes_dict(types):
            raise UnsafeserializableException(
                f"Plain dict at {path!r} cannot contain discriminator key "
                f"{ctx.type_key!r} when mixed with registered Parameterized types."
            )
        out = _sanitize_primitive_to_dict(value, path)
        # Param accepts True for an int item type; the wire format does not.
        _, prim_types = _split_types(types)
        if prim_types:
            for loc, reason, _ in _js.check(_js.types_schema(prim_types), out):
                raise UnsafeserializableException(f'{_format_error_path((path, *loc))}: {reason}')
        return out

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
        types = () if p.item_type is None else _js.type_tuple(p.item_type)
        return [cls._item_to_dict(v, types, ctx, f'{path}[{i}]') for i, v in enumerate(value)]

    @classmethod
    def classselector_to_dict(cls, p: Parameter, value: t.Any, ctx: _Context, path: str) -> t.Any:
        from .parameterized import Parameterized
        if not ctx.safe:
            return cls._nested_to_dict(value, ctx, path) if isinstance(value, Parameterized) else p.serialize(value)
        return cls._item_to_dict(value, _js.type_tuple(p.class_), ctx, path)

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
        return cls._from_dict(pobj, data, ctx, _subset_names(subset))

    @classmethod
    def _from_dict(
        cls,
        pobj: Parameterized | type[Parameterized],
        data: Mapping[str, t.Any],
        ctx: _Context,
        subset: Iterable[str] | None = None,
    ) -> t.Any:
        target_cls, deserialized, preserved = cls._validate_dict(pobj, data, ctx, subset)
        # Nested objects are only constructed once the whole input is valid.
        values = {k: cls._materialize(v, ctx) for k, v in deserialized.items()}
        if isinstance(pobj, type):
            return cls._construct(target_cls, values, preserved, {}, ctx, ())
        if values:
            cls._apply(pobj, values, ctx)
        if preserved:
            priv = t.cast('t.Any', pobj)._param__private
            if priv.unknown_values is None:
                priv.unknown_values = dict(preserved)
            else:
                priv.unknown_values.update(preserved)
        return pobj

    @classmethod
    def _materialize(cls, value: t.Any, ctx: _Context) -> t.Any:
        """Construct the nested objects of a validated value."""
        if isinstance(value, _Deferred):
            values = {k: cls._materialize(v, ctx) for k, v in value.values.items()}
            return cls._construct(
                value.cls, values, value.preserved, value.policy, ctx, value.loc, value.secret_loc,
            )
        if _has_deferred(value):
            return [cls._materialize(v, ctx) for v in value]
        return value

    @classmethod
    def _construct(
        cls,
        target_cls: type[Parameterized],
        values: dict[str, t.Any],
        preserved: dict[str, t.Any],
        policy: dict[str, tuple[bool, bool]],
        ctx: _Context,
        loc: tuple[str | int, ...],
        secret_loc: tuple[str | int, ...] | None = None,
    ) -> Parameterized:
        from .parameters import Selector

        # An open selector adds new values to its options, which every
        # instance shares, so a confidential value is assigned only once the
        # instance's own secret settings are in place.
        held = [
            name for name, cp in target_cls.param.objects('existing').items()
            if name in values and isinstance(cp, Selector) and not cp.check_on_set
            and (secret_loc is not None or policy.get(name, (False, True))[0])
        ]

        def build() -> Parameterized:
            instance = target_cls(**{k: v for k, v in values.items() if k not in held})
            # Keep the secret/serializable settings of the instance this replaces.
            for name, (secret, serializable) in policy.items():
                ip = instance.param[name]
                ip.secret = secret
                ip.serializable = serializable
            for name in held:
                ip = instance.param[name]
                was_secret = ip.secret
                ip.secret = True
                try:
                    setattr(instance, name, values[name])
                finally:
                    ip.secret = was_secret
            return instance

        instance = cls._run_application_code(
            build, 'construct', target_cls, target_cls, values, policy, ctx, loc, secret_loc,
        )
        if preserved:
            instance._param__private.unknown_values = dict(preserved)
        return instance

    @classmethod
    def _apply(cls, pobj: Parameterized, values: dict[str, t.Any], ctx: _Context) -> None:
        """
        Update ``pobj``. If the update fails (for example in a watcher), the
        previous parameter values, reference bindings and ``constant`` /
        ``readonly`` settings of the updated parameters are restored without
        notifying watchers; side effects of watchers that already ran are not
        undone. Values that still could not be restored are named in the error.
        """
        from .parameterized import Comparator, discard_events
        params = t.cast('t.Any', pobj).param
        priv = pobj._param__private
        originals = {k: params.get_value_generator(k) for k in values}
        refs = {k: priv.refs[k] for k in values if k in priv.refs}
        current = params.objects('existing')
        flags = {k: (current[k].constant, current[k].readonly) for k in values}
        unrestored: list[str] = []

        def update() -> None:
            try:
                params.update(values)
            except Exception:
                with discard_events(pobj):
                    for k, v in originals.items():
                        ip = priv.params.get(k)
                        if ip is not None:
                            # A watcher may have flagged the parameter after the
                            # update; these slots are set directly so that
                            # Parameter watchers do not fire.
                            object.__setattr__(ip, 'constant', flags[k][0])
                            object.__setattr__(ip, 'readonly', flags[k][1])
                        try:
                            setattr(pobj, k, v)
                        except Exception:
                            pass
                    for k in values:
                        if priv.refs.get(k) is not refs.get(k):
                            if k in refs:
                                params._update_ref(k, refs[k])
                            else:
                                params._remove_ref(k)
                unrestored.extend(
                    k for k, v in originals.items()
                    if not Comparator.is_equal(params.get_value_generator(k), v)
                )
                raise

        cls._run_application_code(
            update, 'update', type(pobj), pobj, values, {}, ctx, (), unrestored=unrestored,
        )

    @classmethod
    def _run_application_code(
        cls,
        fn: Callable[[], t.Any],
        action: str,
        target_cls: type[Parameterized],
        pobj: Parameterized | type[Parameterized],
        values: dict[str, t.Any],
        policy: dict[str, tuple[bool, bool]],
        ctx: _Context,
        loc: tuple[str | int, ...],
        secret_loc: tuple[str | int, ...] | None = None,
        unrestored: list[str] | None = None,
    ) -> t.Any:
        """
        Run a constructor or update, which may call application code, and
        report a ``ValueError``, a ``TypeError`` or any failure involving a
        secret as a :class:`ValidationError` with code ``'apply_error'``;
        other exceptions are re-raised after the rollback. When a secret is involved the message is generic,
        names the enclosing secret field when there is one, and the original
        exception is not chained, since it may contain the secret.
        """
        sensitive_err: ValidationError | None = None
        try:
            return fn()
        except Exception as exc:
            note = (
                f' The previous values of {", ".join(map(repr, unrestored))} could not be restored.'
                if unrestored else ''
            )
            if (
                secret_loc is not None or ctx.secret_resolver is not None
                or any(secret for secret, _ in policy.values())
                or _contains_secret_parameter(pobj, target_cls, values)
            ):
                reason = f'Failed to {action} {target_cls.__name__} ({type(exc).__name__}).{note}'
                sensitive_err = ValidationError(
                    [{'loc': loc if secret_loc is None else secret_loc, 'reason': reason, 'code': 'apply_error'}],
                    cls_name=target_cls.__name__,
                )
            elif isinstance(exc, (ValueError, TypeError)):
                raise ValidationError(
                    [{'loc': loc, 'reason': f'{exc}{note}', 'code': 'apply_error'}], cls_name=target_cls.__name__,
                ) from exc
            else:
                if note and hasattr(exc, 'add_note'):
                    exc.add_note(note.strip())
                raise
        raise sensitive_err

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

        # A nested object replacing an existing one of the same class keeps
        # that instance's parameter settings (secret, serializable, bounds...).
        source = pobj if is_instance else (existing_for_secrets if existing_for_secrets is not None else target_cls)
        all_params = t.cast('t.Any', source).param.objects('existing')
        serializable_params = _selected_fields(all_params, subset)
        if ctx.safe:
            for p in serializable_params.values():
                _check_safe_parameter(p, ctx.registry)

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
                        cleaned = _validate_primitive_from_dict(raw_val, (key,), errors, ctx.walk)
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
                if _is_redacted(p, raw_val):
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
            if p.secret:
                parsed = _mark_secret(parsed, (key,))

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
        from .parameters import List as ParamList, ListSelector, Selector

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
            elif _has_deferred(parsed):
                # Nested objects are built after the whole input validates and
                # their classes are already checked, leaving the List length.
                if isinstance(p, ParamList):
                    p._validate_bounds(parsed, p.bounds)
            else:
                p._validate(parsed)
        # Path parameters raise OSError for a missing file or folder.
        except (ValueError, TypeError, OSError) as exc:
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
            raw = _validate_primitive_from_dict(raw, loc, errors, ctx.walk)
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

    @classmethod
    def listselector_from_dict(cls, p, raw, ctx, loc, errors, existing):
        value = cls.parameter_from_dict(p, raw, ctx, loc, errors, existing)
        # An open ListSelector adds new items to its (class-wide) options.
        if ctx.safe and not p.check_on_set and isinstance(value, list):
            for i, item in enumerate(value):
                if not _is_safe_scalar(item):
                    _add_error(
                        errors, (*loc, i), f'Expected a finite primitive option, got {type(item).__name__}.',
                        'unsafe_value',
                    )
        return value

    @classmethod
    def selector_from_dict(cls, p, raw, ctx, loc, errors, existing):
        # An open Selector adds a new value to its (class-wide) options.
        if ctx.safe and not _is_safe_scalar(raw):
            _add_error(errors, loc, f'Expected a finite primitive value, got {type(raw).__name__}.', 'unsafe_value')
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
        from .parameterized import Parameterized
        param_types, prim_types = _split_types(_js.type_tuple(p.item_type))
        if p.item_type is None or not param_types:
            if isinstance(raw, list):
                raw = [_int_to_float(v, prim_types) for v in raw]
            return cls.parameter_from_dict(p, raw, ctx, loc, errors, existing)
        if not isinstance(raw, list):
            raise TypeError(f'Expected a list, got {type(raw).__name__}.')
        has_existing = existing is not _NO_EXISTING
        targets = cls._item_targets(raw, param_types, dict in prim_types, ctx)
        candidates = (
            cls._existing_list_candidates(existing, raw, targets, ctx, loc, errors)
            if has_existing else [None] * len(raw)
        )
        protected = (
            has_existing and isinstance(existing, list)
            and any(isinstance(ex, Parameterized) and _has_instance_policy(ex) for ex in existing)
        )
        items: list[t.Any] = []
        for i, elem in enumerate(raw):
            if ctx.walk.exhausted:
                break
            # Parsing an item the instance settings cannot be carried over to
            # could reveal confidential options in its errors, so it is refused first.
            tcls = targets[i]
            if tcls is not None and candidates[i] is None and protected:
                _add_error(
                    errors, (*loc, i),
                    f'Cannot replace a {tcls.__name__} with instance-level secret or serializable '
                    'settings without an unambiguous matching existing item.',
                    'secret_error',
                )
                items.append(None)
                continue
            items.append(
                cls._item_from_dict(elem, param_types, prim_types, ctx, (*loc, i), errors, candidates[i], has_existing)
            )
        return items

    @classmethod
    def classselector_from_dict(cls, p, raw, ctx, loc, errors, existing):
        param_types, prim_types = _split_types(_js.type_tuple(p.class_))
        if not param_types:
            return cls.parameter_from_dict(p, _int_to_float(raw, prim_types), ctx, loc, errors, existing)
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
            if type_errors:
                # Aliased invalid values must not produce unbounded errors.
                if ctx.walk.count(loc, errors):
                    for err_loc, reason, code in type_errors:
                        _add_error(errors, err_loc, reason, code)
                return None
            raw = _int_to_float(raw, prim_types)
            if ctx.safe:
                return _validate_primitive_from_dict(raw, loc, errors, ctx.walk)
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
    ) -> _Deferred | None:
        # The budget is charged before dispatch so that aliased invalid items stop at the limit.
        if not ctx.walk.count(loc, errors):
            return None
        target_cls, error = cls._nested_target(raw, target_types, ctx, require_tag)
        if target_cls is None or error is not None:
            err_loc, reason, code = error or ((), 'Cannot resolve nested Parameterized class.', 'type_error')
            _add_error(errors, (*loc, *err_loc), reason, code)
            return None
        if existing is not None and type(existing) is not target_cls and _has_instance_policy(existing):
            _add_error(
                errors, loc,
                f'Cannot replace a {type(existing).__name__} with instance-level secret or serializable '
                'settings by a different class.',
                'secret_error',
            )
            return None
        if ctx.walk.objects >= _MAX_NESTED_OBJECTS:
            _add_error(errors, loc, f'Objects are nested more than {_MAX_NESTED_OBJECTS} levels deep.', 'value_error')
            return None
        if not ctx.walk.enter(raw, loc, errors):
            return None
        ctx.walk.objects += 1
        try:
            data = {k: v for k, v in raw.items() if k != ctx.type_key or not ctx.matching(target_types)}
            match = existing if type(existing) is target_cls else None
            try:
                _, values, preserved = cls._validate_dict(
                    target_cls, data, ctx,
                    existing_for_secrets=match,
                    require_existing_for_redacted=require_existing_for_redacted,
                )
            except ValidationError as exc:
                for sub_err in exc.errors:
                    _add_error(errors, (*loc, *sub_err['loc']), sub_err['reason'], sub_err['code'])
                return None
        finally:
            ctx.walk.objects -= 1
            ctx.walk.leave(raw)
        policy = _instance_policy(match) if match is not None else {}
        values = {k: _rebase(v, loc) for k, v in values.items()}
        return _Deferred(target_cls, values, preserved, policy, loc)

    @classmethod
    def _public_state(cls, item: Parameterized, ctx: _Context) -> tuple[dict[str, t.Any], dict[str, t.Any]] | None:
        """Return the full and minimal redacted ``to_dict`` of an existing child, or None if it fails."""
        plain = replace(ctx, secret_handler=None, include_preserved=True)
        try:
            return (
                cls._to_dict(item, replace(plain, exclude_defaults=False)),
                cls._to_dict(item, replace(plain, exclude_defaults=True)),
            )
        except Exception:
            return None

    @classmethod
    def _matches_state(
        cls, state: tuple[dict[str, t.Any], dict[str, t.Any]], raw: Mapping[t.Any, t.Any], cls_name: str, ctx: _Context,
    ) -> bool:
        from ._utils import _is_auto_name
        full, minimal = state
        incoming = {
            k: v for k, v in raw.items()
            if k != ctx.type_key and not (k == 'name' and isinstance(v, str) and _is_auto_name(cls_name, v))
        }
        return (
            all(k in full and _wire_equal(full[k], v) for k, v in incoming.items())
            and all(k in incoming for k in minimal)
        )

    @classmethod
    def _item_targets(
        cls, raw_list: list[t.Any], param_types: tuple[type, ...], has_plain_dict: bool, ctx: _Context,
    ) -> list[type[Parameterized] | None]:
        """Return the registered class each incoming list item is dispatched to, if it is an object."""
        return [
            cls._nested_target(elem, param_types, ctx, has_plain_dict)[0]
            if isinstance(elem, Mapping) and (not has_plain_dict or ctx.type_key in elem) else None
            for elem in raw_list
        ]

    @classmethod
    def _existing_list_candidates(
        cls,
        existing_list: t.Any,
        raw_list: list[t.Any],
        targets: list[type[Parameterized] | None],
        ctx: _Context,
        loc: tuple[str | int, ...],
        errors: list[dict[str, t.Any]],
    ) -> list[Parameterized | None]:
        """
        Pair incoming list items with existing children, to carry over redacted
        secrets and instance settings. An item pairs with the only child of its
        class when the class appears once in both lists, and otherwise with the
        one child whose serialized state it matches, provided no other item
        matches that child too. Each comparison counts against the input budget.
        """
        from .parameterized import Parameterized
        n = len(raw_list)
        if not isinstance(existing_list, list):
            return [None] * n
        existing_counts = Counter(type(ex) for ex in existing_list if isinstance(ex, Parameterized))
        incoming_counts = Counter(tcls for tcls in targets if tcls is not None)
        states: dict[int, tuple[dict[str, t.Any], dict[str, t.Any]] | None] = {}
        # Only whether an item matches none, one or several children matters.
        matches: list[list[int]] = [[] for _ in range(n)]
        claimed: Counter[int] = Counter()
        for i, (elem, tcls) in enumerate(zip(raw_list, targets)):
            if tcls is None:
                continue
            same_cls = [j for j, ex in enumerate(existing_list) if type(ex) is tcls]
            if existing_counts[tcls] == 1 and incoming_counts[tcls] == 1:
                matches[i] = same_cls
                claimed.update(same_cls)
                continue
            for j in same_cls:
                if not ctx.walk.count(loc, errors):
                    return [None] * n
                if j not in states:
                    states[j] = cls._public_state(existing_list[j], ctx)
                state = states[j]
                if state is not None and cls._matches_state(state, elem, tcls.__name__, ctx):
                    claimed[j] += 1
                    if len(matches[i]) < 2:
                        matches[i].append(j)
        return [
            existing_list[m[0]] if len(m) == 1 and claimed[m[0]] == 1 else None
            for m in matches
        ]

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
        subset = _subset_names(subset)
        result = cls._object_schema(pobj, ctx, subset, include_meta_schema=True)
        result = cls._root_dispatch_schema(pobj, result, ctx, subset)
        if ctx.defs:
            result['$defs'] = ctx.defs
        return result

    @classmethod
    def _root_dispatch_schema(
        cls,
        pobj: Parameterized | type[Parameterized],
        schema: dict[str, t.Any],
        ctx: _Context,
        subset: frozenset[str] | None = None,
    ) -> dict[str, t.Any]:
        """
        Add the ``type_key`` dispatch ``from_dict`` accepts at the top level: a
        class also accepts the tagged form of each registered subclass, an
        instance accepts the tags of its own class. With a registry any other
        use of the key is rejected, so the untagged form forbids it.
        """
        target_cls = pobj if isinstance(pobj, type) else type(pobj)
        if not ctx.registry or ctx.type_key in target_cls.param:
            return schema
        forbid = {'not': {'required': [ctx.type_key]}}
        if not isinstance(pobj, type):
            tags = [tag for tag, sub in ctx.registry.items() if sub is target_cls]
            if tags:
                schema['properties'][ctx.type_key] = {'enum': tags}
            else:
                schema.update(forbid)
            return schema
        if not ctx.matching((target_cls,)):
            schema.update(forbid)
            return schema
        # The tagged forms honour the caller's subset, so they are inlined
        # rather than shared with nested uses of the same classes.
        tagged = cls._nested_schema((target_cls,), ctx, force_require_tag=True, subset=subset)
        header: dict[str, t.Any] = {k: schema.pop(k) for k in ('$schema', 'title', 'description') if k in schema}
        return {**header, 'anyOf': [{**schema, **forbid}, tagged]}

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

        legacy = p._serializers.get('json', JSONSerialization)
        hook = cls._custom_schema_hook(p, legacy)
        if hook is not None:
            type_schema = hook(p, safe=False)
        else:
            type_schema = _js.document_schema(p, lambda types: cls._types_schema(types, ctx))
        if type_schema is None:
            type_schema = legacy.param_schema(ptype, p, safe=False, subset=subset)
        if p.secret:
            type_schema = _js.allow_redacted(_js.hide_options(type_schema))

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

    @staticmethod
    def _custom_schema_hook(p: Parameter, legacy: type[Serialization]) -> Callable[..., t.Any] | None:
        """
        Return the legacy ``<ptype>_schema`` hook of a custom Parameter type,
        which takes precedence over the mapping of a Param type it subclasses.
        """
        mapped = (*_js._described_builders(), *_js._builders())
        for klass in type(p).__mro__:
            if klass in mapped:
                return None
            if klass.__module__.split('.')[0] != 'param':
                hook = getattr(legacy, f'{klass.__name__.lower()}_schema', None)
                if hook is not None:
                    return hook
        return None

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
        cls,
        target_types: tuple[type, ...],
        ctx: _Context,
        force_require_tag: bool = False,
        subset: frozenset[str] | None = None,
    ) -> dict[str, t.Any]:
        matching = ctx.matching(target_types)
        if not matching:
            return {'type': 'object'}
        require_tag = force_require_tag or len(matching) > 1
        branches: list[dict[str, t.Any]] = []
        for tag, subcls in matching:
            if subset is not None:
                sub = cls._object_schema(subcls, ctx, subset)
                sub['properties'] = {**sub.get('properties', {}), ctx.type_key: {'const': tag}}
                sub['required'] = sorted({*sub.get('required', []), ctx.type_key})
                branches.append(sub)
                continue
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
        return cls.to_dict(pobj, safe=cls._safe, subset=subset)

    @classmethod
    def deserialize_parameters(
        cls,
        pobj: Parameterized | type[Parameterized],
        serialized: Mapping[str, t.Any],
        subset: Iterable[str] | None = None,
    ) -> dict[str, t.Any]:
        ctx = _Context.create(cls._safe, None, 'type')
        _, deserialized, _ = cls._validate_dict(pobj, serialized, ctx, _subset_names(subset))
        return {k: cls._materialize(v, ctx) for k, v in deserialized.items()}

    @classmethod
    def serialize_parameter_value(cls, pobj: Parameterized | type[Parameterized], pname: str) -> t.Any:
        params = t.cast('t.Any', pobj).param
        p = params[pname]
        if not p.serializable:
            raise UnserializableException(f'Parameter {pname!r} is marked serializable=False.')
        ctx = _Context.create(cls._safe, None, 'type')
        if ctx.safe:
            _check_safe_parameter(p, ctx.registry)
        value = params.get_value_generator(pname)
        if p.secret:
            return _redacted(value)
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
        ctx = _Context.create(cls._safe, None, 'type')
        if ctx.safe:
            _check_safe_parameter(p, ctx.registry)
        if _is_redacted(p, value):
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


class _JSONValues(DictSerialization):
    """The dict core used by :class:`JSONSerialization`: unsafe, with the legacy date wire format."""

    _safe = False

    @classmethod
    def date_to_dict(cls, p: Parameter, value: t.Any, ctx: _Context, path: str) -> t.Any:
        return p.serialize(value)

    calendardate_to_dict = daterange_to_dict = calendardaterange_to_dict = date_to_dict
