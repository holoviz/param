"""
Build ``Model`` classes from pydantic models and JSON schemas.

Both sources are translated into type annotations plus ``Field``
specifications, so the resulting Parameters are inferred by the same
machinery as a hand-written ``Model``.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import keyword
import re
import types
import typing as t

from collections.abc import Generator, Mapping
from typing import Any
from urllib.parse import unquote

from ._jsonschema import _tighter_bound
from .parameterized import Undefined
from .parameters import ListSelector, NumericTuple, Range, String
from .typed import Field, Model, ModelMetaclass, _annotation_parameter_factory, _step

if t.TYPE_CHECKING:
    from pydantic import BaseModel


def _subscript(form: Any, args: Any) -> Any:
    """Subscript a typing form with arguments only known at runtime."""
    return form[args]


def _accept_int(annotation: Any) -> Any:
    """Widen float to int | float, as pydantic and JSON accept ints but isinstance doesn't."""
    is_union = t.get_origin(annotation) in (t.Union, types.UnionType)
    args = t.get_args(annotation) if is_union else (annotation,)
    return _subscript(t.Union, (int, *args)) if float in args else annotation


# The public attributes of Model, which a field would replace.
_RESERVED_NAMES = frozenset(n for n in dir(Model) if not n.startswith("_") and n != "name")


def _check_field_name(name: str, source: str) -> None:
    if name.startswith("_") or name in _RESERVED_NAMES:
        reserved = ", ".join(map(repr, sorted(_RESERVED_NAMES)))
        raise ValueError(
            f"Cannot convert field {name!r} of {source}: Model fields may not "
            f"start with an underscore or be named {reserved}."
        )


def _create_model(
    bases: tuple[type[Model], ...],
    name: str,
    annotations: dict[str, Any],
    fields: dict[str, Any],
    doc: str | None,
    module: str,
) -> type[Model]:
    namespace: dict[str, Any] = {
        "__annotations__": annotations,
        "__module__": module,
        "__qualname__": name,
        **fields,
    }
    if "name" in fields:
        namespace["_model_name_is_field"] = True
    if doc:
        namespace["__doc__"] = doc
    return t.cast("type[Model]", ModelMetaclass(name, bases, namespace))


# pydantic


def _is_pydantic_model(obj: Any) -> t.TypeGuard[type[BaseModel]]:
    try:
        from pydantic import BaseModel
    except ImportError:
        return False
    return isinstance(obj, type) and issubclass(obj, BaseModel)


# Slots a redeclared field must not inherit from the converted base model.
_DETACHED_SLOTS = ("bounds", "inclusive_bounds", "step", "regex", "item_type", "doc", "_label")


def _is_secret_str(obj: Any) -> bool:
    return getattr(obj, "__module__", "").startswith("pydantic") and getattr(obj, "__name__", "") == "SecretStr"


class _PydanticConverter:

    def __init__(self, base: type[Model]):
        self.base = base
        self.converted: dict[type, type[Model]] = {}
        self.in_progress: set[type] = set()

    def convert(self, model: type[BaseModel], name: str | None = None) -> type[Model]:
        from pydantic import BaseModel

        if model in self.converted:
            return self.converted[model]
        self.in_progress.add(model)
        try:
            # Subclass the converted bases, so that a field typed with a base
            # model accepts instances of its subclasses.
            bases = tuple(
                self.convert(b) for b in model.__bases__
                if b is not BaseModel and _is_pydantic_model(b)
            )
            inherited = {fname for b in bases for fname in b.param}
            annotations: dict[str, Any] = {}
            fields: dict[str, Any] = {}
            for fname, info in model.model_fields.items():
                _check_field_name(fname, model.__name__)
                annotation = self.rewrite(info.annotation)
                if info.metadata:
                    annotation = _subscript(t.Annotated, (annotation, *info.metadata))
                annotations[fname] = annotation
                fields[fname] = self.field(info)
                if fname in inherited:
                    self.detach(annotation, fields[fname])
            cls = _create_model(
                bases or (self.base,), name or model.__name__, annotations, fields,
                model.__doc__, model.__module__,
            )
        finally:
            self.in_progress.discard(model)
        self.converted[model] = cls
        return cls

    def detach(self, annotation: Any, field: Any) -> None:
        """Reset what Param would inherit, as pydantic fields replace those of the base."""
        ptype, inferred = _annotation_parameter_factory(annotation)
        for slot in _DETACHED_SLOTS:
            if slot in ptype._slot_defaults and slot not in inferred:
                field.kwargs.setdefault(slot.lstrip("_"), ptype._slot_defaults[slot])
        if field.default is not Undefined:
            field.default_factory = None

    def rewrite(self, annotation: Any) -> Any:
        """Replace nested pydantic models with their converted Model classes."""
        if _is_pydantic_model(annotation):
            # A self-referencing model, or a subclass of it, cannot be converted
            # before the model exists.
            if issubclass(annotation, tuple(self.in_progress)):
                return Any
            return self.convert(annotation)
        if _is_secret_str(annotation):
            return str
        args = t.get_args(annotation)
        if not args:
            return annotation
        origin = t.get_origin(annotation)
        if origin is t.Literal:
            return annotation
        if origin is t.Annotated:
            return _subscript(t.Annotated, (self.rewrite(args[0]), *annotation.__metadata__))
        new_args = tuple(self.rewrite(a) for a in args)
        is_union = origin in (t.Union, types.UnionType)
        if origin is list or is_union and len(set(args) - {type(None)}) > 1:
            new_args = tuple(_accept_int(a) for a in new_args)
        if new_args == args:
            return annotation
        if is_union:
            return _subscript(t.Union, new_args)
        try:
            return _subscript(origin, new_args)
        except TypeError:
            return annotation

    def value(self, value: Any) -> Any:
        """Convert pydantic model instances (also inside containers) to Model instances."""
        from pydantic import BaseModel

        if _is_secret_str(type(value)):
            return value.get_secret_value()
        if isinstance(value, BaseModel):
            cls = self.convert(type(value))
            return cls(**{k: self.value(getattr(value, k)) for k in type(value).model_fields})
        if isinstance(value, list):
            return [self.value(v) for v in value]
        if isinstance(value, tuple):
            return tuple(self.value(v) for v in value)
        if isinstance(value, dict):
            return {k: self.value(v) for k, v in value.items()}
        return value

    def field(self, info: Any) -> Any:
        from pydantic_core import PydanticUndefined

        kwargs: dict[str, Any] = {}
        if info.description:
            kwargs["doc"] = info.description
        if info.title:
            kwargs["label"] = info.title
        if info.default is not PydanticUndefined:
            default = self.value(info.default)
            if isinstance(default, (list, dict, set, Model)):
                kwargs["default_factory"] = lambda d=default: copy.deepcopy(d)
            else:
                kwargs["default"] = default
        elif info.default_factory is not None and not getattr(info, "default_factory_takes_validated_data", False):
            factory = info.default_factory
            kwargs["default_factory"] = lambda: self.value(factory())
        return Field(**kwargs)


def model_from_pydantic(
    base: type[Model], model: type[BaseModel] | BaseModel, name: str | None = None
) -> type[Model] | Model:
    try:
        from pydantic import BaseModel
    except ImportError as e:
        raise ImportError("Model.from_pydantic requires pydantic to be installed.") from e

    converter = _PydanticConverter(base)
    if isinstance(model, BaseModel):
        cls = converter.convert(type(model), name)
        values = {k: converter.value(getattr(model, k)) for k in type(model).model_fields}
        return cls(**values)
    if not _is_pydantic_model(model):
        raise TypeError(f"Expected a pydantic model class or instance, got {model!r}.")
    return converter.convert(model, name)


# JSON schema

_JSON_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
}

_DATE_FORMATS: dict[str, Any] = {"date": dt.date, "date-time": dt.datetime}


def _class_name(text: str) -> str:
    name = "".join(part[:1].upper() + part[1:] for part in re.split(r"[^0-9a-zA-Z]+", text) if part)
    if not name or name[0].isdigit() or keyword.iskeyword(name):
        name = f"Model{name}"
    return name


def _parse_date(value: Any, kind: Any) -> Any:
    if not isinstance(value, str):
        return value
    if kind is dt.date:
        return dt.date.fromisoformat(value)
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def _limits(prop: Mapping[str, Any], suffixes: tuple[str, str], prefix: str = "", kind: Any = None) -> dict[str, Any]:
    """Return the bounds arguments for ``minimum``, ``exclusiveMaximum`` etc."""
    bounds, inclusive = [], []
    for suffix, pick in zip(suffixes, (max, min)):
        limit = f"{prefix}{suffix}" if prefix else suffix.lower()
        value = prop.get(limit)
        exclusive = prop.get(f"{prefix}Exclusive{suffix}" if prefix else f"exclusive{suffix}")
        if kind is not None:
            value, exclusive = _parse_date(value, kind), _parse_date(exclusive, kind)
        if isinstance(exclusive, bool):
            # OpenAPI 3.0 uses a boolean that modifies minimum/maximum.
            bound = value, not exclusive
        else:
            bound = _tighter_bound(value, exclusive, pick)
        bounds.append(bound[0])
        inclusive.append(bound[1])
    if bounds == [None, None]:
        return {}
    return {"bounds": tuple(bounds), "inclusive_bounds": tuple(inclusive)}


def _count(prop: Mapping[str, Any], key: str) -> int | None:
    """Return ``minItems`` or ``maxItems``, ignoring values that are not a whole number."""
    value = prop.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value // 1:
        return None
    return int(value)


def _is_plain_type(obj: Any) -> bool:
    return isinstance(obj, type) and t.get_origin(obj) is None and obj not in (Any, object)


def _is_date_union(options: list[dict[str, Any]]) -> bool:
    """Match param's Date export: date-time, date and an ISO pattern string branch."""
    if not options or any(o.get("type") != "string" for o in options):
        return False
    formats = {o.get("format") for o in options if "format" in o}
    return "date-time" in formats and formats <= set(_DATE_FORMATS) and all(
        "format" in o or "pattern" in o for o in options
    )


# Keywords that describe a schema without changing which values are valid, and
# the converter's own markers.
_ANNOTATION_KEYS = frozenset({
    "title", "description", "default", "examples", "example", "deprecated", "readOnly",
    "writeOnly", "nullable", "$comment", "$name", "$pointer", "$source", "$defs", "definitions", "$schema", "$id",
})

# Longer fixed-length arrays become lists, as a tuple needs a placeholder of its length.
_MAX_TUPLE_LENGTH = 1000


class _SchemaConverter:

    def __init__(self, base: type[Model], root: Mapping[str, Any], module: str):
        self.base = base
        self.root = root
        self.module = module
        self.converted: dict[str, type[Model]] = {}
        self.in_progress: set[str] = set()
        self.expanding: set[Any] = set()
        # Schemas created by merge(), kept alive since they are identified by id.
        self.merged: dict[int, tuple[dict[str, Any], frozenset[Any]]] = {}

    def resolve(self, node: Any, seen: frozenset[str] = frozenset()) -> dict[str, Any]:
        """
        Replace ``$ref`` and ``allOf`` by the keywords they stand for.

        ``$pointer`` is kept when the result is the referenced schema itself,
        apart from annotations, so that it can share one Model class.
        ``$name`` is the last part of the reference, used to name the class,
        and ``$source`` identifies the given schema, to detect cycles.
        """
        source = self.source(node)
        if isinstance(node, bool):
            # `true` accepts anything, `false` nothing.
            return {} if node else {"$never": True}
        node = dict(node)
        ref = node.pop("$ref", None)
        parts = []
        if ref is not None:
            if ref in seen:
                return {**node, "$recursive": ref}
            target = self.resolve(self.lookup(ref), seen | {ref})
            target.setdefault("$name", ref.rsplit("/", 1)[-1])
            target.setdefault("$pointer", ref)
            parts.append(target)
        parts += [self.resolve(sub, seen) for sub in node.pop("allOf", None) or ()]
        return {**(self.merge([*parts, node]) if parts else node), "$source": source}

    def source(self, node: Any) -> frozenset[Any]:
        """Return the parts of the root schema that a schema consists of."""
        if id(node) in self.merged:
            return self.merged[id(node)][1]
        return frozenset({node if isinstance(node, bool) else id(node)})

    def merge(self, parts: list[dict[str, Any]]) -> dict[str, Any]:
        """Combine schemas that all apply, where later ones override annotations."""
        extended = sum(not part.keys() <= _ANNOTATION_KEYS for part in parts) > 1
        merged: dict[str, Any] = {}
        for part in parts:
            if extended and "$pointer" in part:
                # The title and description belong to the referenced schema.
                part = {k: v for k, v in part.items() if k not in ("$name", "$pointer", "title", "description")}
            props = dict(merged.get("properties", {}))
            for key, prop in part.get("properties", {}).items():
                if key in props and props[key] != prop:
                    both = {"allOf": [props[key], prop]}
                    self.merged[id(both)] = both, self.source(props[key]) | self.source(prop)
                    prop = both
                props[key] = prop
            required = [*merged.get("required", []), *part.get("required", [])]
            merged.update(part)
            if props:
                merged["properties"] = props
            if required:
                merged["required"] = required
        return merged

    def lookup(self, ref: str) -> Any:
        if ref == "#":
            return self.root
        if not ref.startswith("#/"):
            raise ValueError(f"Only local schema references are supported, got {ref!r}.")
        node: Any = self.root
        for part in unquote(ref[2:]).split("/"):
            node = node[int(part) if isinstance(node, list) else part.replace("~1", "/").replace("~0", "~")]
        return node

    def model(self, schema: Mapping[str, Any], name: str) -> type[Model] | None:
        """Convert a resolved object schema, or return None if it is already being converted."""
        key = schema.get("$pointer")
        if key in self.converted:
            return self.converted[key]
        if key in self.in_progress:
            return None
        if key:
            self.in_progress.add(key)
        try:
            required = set(schema.get("required", []))
            annotations: dict[str, Any] = {}
            fields: dict[str, Any] = {}
            for pname, prop in schema.get("properties", {}).items():
                if "$never" in self.resolve(prop):
                    # The property must not be present.
                    continue
                _check_field_name(pname, f"schema {name!r}")
                annotations[pname], fields[pname] = self.property(prop, pname, pname in required)
            cls = _create_model((self.base,), name, annotations, fields, schema.get("description"), self.module)
        finally:
            self.in_progress.discard(key)
        if key:
            self.converted[key] = cls
        return cls

    @contextlib.contextmanager
    def expand(self, prop: Mapping[str, Any]) -> Generator[bool, None, None]:
        """Mark a resolved schema as being expanded, yielding False if it already is."""
        key = prop.get("$pointer")
        if key is None and "$source" in prop:
            # The same parts can occur again with fewer unions left to reduce.
            key = prop["$source"], id(prop.get("anyOf")), id(prop.get("oneOf"))
        if not key:
            yield True
        elif key in self.expanding:
            yield False
        else:
            self.expanding.add(key)
            try:
                yield True
            finally:
                self.expanding.discard(key)

    def convert(
        self, prop: dict[str, Any], pname: str, kwargs: dict[str, Any]
    ) -> tuple[dict[str, Any], Any, bool]:
        """
        Return a resolved schema without unions, its type and whether it accepts null.

        Parameter arguments are added to ``kwargs``. Every schema is marked
        while it is expanded, and one that contains itself through a reference
        stays unvalidated at that point. The root schema has a finite number
        of parts, so the conversion ends.
        """
        with self.expand(prop) as is_new:
            return self.reduce(prop, pname, kwargs) if is_new else (prop, Any, False)

    def reduce(
        self, prop: dict[str, Any], pname: str, kwargs: dict[str, Any]
    ) -> tuple[dict[str, Any], Any, bool]:
        """Reduce ``anyOf``, ``oneOf`` and type lists for ``convert``."""
        nullable = prop.get("nullable") is True
        key = next((k for k in ("anyOf", "oneOf") if k in prop), None)
        if key is None:
            type_ = prop.get("type")
            if isinstance(type_, list):
                nullable = nullable or "null" in type_
                non_null_types = [ty for ty in type_ if ty != "null"]
                prop = {**prop, "type": non_null_types[0] if len(non_null_types) == 1 else non_null_types or None}
            return prop, self.plain_annotation(prop, pname, kwargs), nullable

        options = [o for o in map(self.resolve, prop[key]) if "$never" not in o]
        non_null = [o for o in options if o.get("type") != "null"]
        nullable = nullable or len(non_null) < len(options)
        # The reference led to the union, not to what remains of it.
        outer = {k: v for k, v in prop.items() if k not in (key, "$pointer")}
        if non_null and all("const" in o for o in non_null):
            outer["enum"] = [o["const"] for o in non_null]
            titles = [o.get("title") for o in non_null]
            if all(titles):
                outer["enumNames"] = titles
        elif len(non_null) == 1:
            option = non_null[0]
            if "$name" in option:
                outer.pop("$name", None)
            merged = self.merge([option, outer])
            merged["$source"] = option.get("$source", frozenset()) | prop.get("$source", frozenset())
            prop, annotation, inner_nullable = self.convert(merged, pname, kwargs)
            return prop, annotation, nullable or inner_nullable
        elif _is_date_union(non_null):
            outer.update(type="string", format="date-time")
        elif "enum" not in outer:
            # Branch constraints such as `pattern` don't apply to the union as a whole.
            types_ = [self.annotation(o, pname, {}) for o in non_null]
            return outer, _accept_int(_subscript(t.Union, tuple(types_))) if types_ else Any, nullable
        # param's own schema export lists the value types next to `enum`.
        prop, annotation, inner_nullable = self.reduce(outer, pname, kwargs)
        return prop, annotation, nullable or inner_nullable

    def property(self, prop: Any, pname: str, required: bool) -> tuple[Any, Any]:
        original = {} if prop is True else prop
        kwargs: dict[str, Any] = {"metadata": {"json_schema": dict(original)}}
        prop, annotation, nullable = self.convert(self.resolve(prop), pname, kwargs)

        if prop.get("description"):
            kwargs["doc"] = prop["description"]
        if prop.get("title"):
            kwargs["label"] = prop["title"]

        if "default" in prop:
            kwargs["default"] = self.default(copy.deepcopy(prop["default"]), annotation)
            if isinstance(kwargs["default"], (list, dict)):
                kwargs["instantiate"] = True
        elif not required:
            nullable = True
            kwargs["default"] = None

        if nullable:
            annotation = _subscript(t.Optional, annotation) if annotation is not Any else Any
        if "regex" in kwargs and "parameter" not in kwargs:
            ptype, _ = _annotation_parameter_factory(annotation)
            if not (isinstance(ptype, type) and issubclass(ptype, String)):
                del kwargs["regex"]
        default = kwargs.get("default")
        if "length" in kwargs and isinstance(default, (list, tuple)) and len(default) != kwargs["length"]:
            raise ValueError(f"The default of property {pname!r} must have {kwargs['length']} items.")
        return annotation, Field(**kwargs)

    def annotation(self, prop: dict[str, Any], pname: str, kwargs: dict[str, Any]) -> Any:
        """Return the type of a resolved schema, adding Parameter arguments to ``kwargs``."""
        _, annotation, nullable = self.convert(prop, pname, kwargs)
        return _subscript(t.Optional, annotation) if nullable and annotation is not Any else annotation

    def plain_annotation(self, prop: Mapping[str, Any], pname: str, kwargs: dict[str, Any]) -> Any:
        """Return the type of a schema without unions."""
        if "$recursive" in prop:
            return Any
        if "const" in prop and "enum" not in prop:
            prop = {**prop, "enum": [prop["const"]]}
        if "enum" in prop:
            values = list(prop["enum"])
            names = prop.get("enumNames")
            if names and len(names) == len(values):
                kwargs["objects"] = dict(zip(names, values))
            return _subscript(t.Literal, tuple(values)) if values else Any

        type_ = prop.get("type")
        if isinstance(type_, list):
            types_ = [self.plain_annotation({**prop, "type": ty}, pname, {}) for ty in type_]
            return _accept_int(_subscript(t.Union, tuple(types_)))

        if type_ == "string":
            fmt = prop.get("format")
            if isinstance(fmt, str) and fmt in _DATE_FORMATS:
                kind = _DATE_FORMATS[fmt]
                kwargs.update(_limits(prop, ("Minimum", "Maximum"), "format", kind))
                return kind
            if "pattern" in prop:
                kwargs["regex"] = prop["pattern"]
            return str

        if type_ in ("integer", "number"):
            kwargs.update(_limits(prop, ("Minimum", "Maximum")))
            if "multipleOf" in prop:
                step = _step(prop["multipleOf"], type_ == "integer")
                if step is not None:
                    kwargs["step"] = step
            return _JSON_TYPES[type_]

        if type_ == "boolean":
            return bool

        if type_ == "array":
            return self.array(prop, pname, kwargs)

        if type_ == "object" or "properties" in prop:
            if "properties" in prop:
                if prop.get("$pointer"):
                    # The title and description of the property don't belong to the shared class.
                    prop = self.resolve({"$ref": prop["$pointer"]})
                # A recursive reference to a model still being converted stays unvalidated.
                nested = self.model(prop, _class_name(str(prop.get("title") or prop.get("$name") or pname)))
                return Any if nested is None else nested
            return dict

        if type_ == "null":
            return type(None)
        return Any

    def array(self, prop: Mapping[str, Any], pname: str, kwargs: dict[str, Any]) -> Any:
        prefix = prop.get("prefixItems")
        if prefix is None and isinstance(prop.get("items"), list):
            prefix = prop["items"]
        if prefix is not None:
            item_types = tuple(self.annotation(self.resolve(i), pname, {}) for i in prefix)
            return _subscript(tuple, item_types) if item_types else tuple

        additional = prop.get("additionalItems")
        min_items, max_items = _count(prop, "minItems"), _count(prop, "maxItems")
        length = min_items if min_items == max_items else None
        if length is not None and length > _MAX_TUPLE_LENGTH:
            length = None
        items = prop.get("items")
        if isinstance(items, Mapping) and length is not None:
            items = self.resolve(items)
            # param exports Range/NumericTuple as fixed-length numeric arrays. A
            # third-party schema of that shape is a fixed-size vector too, so it
            # maps to a tuple rather than a List whose length could change.
            if items.get("type") in ("number", "integer") and "enum" not in items:
                additional = items
        if isinstance(additional, Mapping) and additional.get("type") in ("number", "integer"):
            bounds_kwargs: dict[str, Any] = {}
            self.annotation(dict(additional), pname, bounds_kwargs)
            if length == 2 and "bounds" in bounds_kwargs:
                kwargs.update(parameter=Range, **bounds_kwargs)
                return tuple
            if length is None and not prop.get("default"):
                return tuple
            kwargs["parameter"] = NumericTuple
            if length is not None:
                kwargs["length"] = length
            return tuple
        if length is not None and "items" not in prop:
            kwargs["length"] = length
            return tuple

        items = prop.get("items")
        if isinstance(items, Mapping):
            items = self.resolve(items)
            if "enum" in items:
                kwargs.update(parameter=ListSelector, objects=list(items["enum"]))
                return list
            item_type = self.annotation(items, f"{pname}_item", {})
        else:
            item_type = None
        if min_items is not None or max_items is not None:
            kwargs["bounds"] = (min_items or 0, max_items)
        # Param checks items with isinstance, which needs plain types.
        is_union = t.get_origin(item_type) in (t.Union, types.UnionType)
        members = t.get_args(item_type) if is_union else (item_type,)
        return _subscript(list, _accept_int(item_type)) if all(map(_is_plain_type, members)) else list

    def default(self, value: Any, annotation: Any) -> Any:
        inner = annotation
        if t.get_origin(inner) in (t.Union, types.UnionType):
            non_none = [a for a in t.get_args(inner) if a is not type(None)]
            if len(non_none) > 1:
                return self.union_default(value, non_none)
            inner = non_none[0]
        if inner in (dt.date, dt.datetime):
            return _parse_date(value, inner)
        origin, args = t.get_origin(inner), t.get_args(inner)
        if isinstance(value, list) and (inner is tuple or origin is tuple):
            return tuple(map(self.default, value, args)) if len(args) == len(value) else tuple(value)
        if isinstance(value, list) and origin is list:
            return [self.default(v, args[0]) for v in value]
        if isinstance(inner, type) and issubclass(inner, Model) and isinstance(value, Mapping):
            annotations = inner.__annotations__
            return inner(**{k: self.default(v, annotations.get(k)) for k, v in value.items()})
        return value

    def union_default(self, value: Any, options: list[Any]) -> Any:
        """Convert a default to the first option it is valid for."""
        if type(value) in options:
            return value
        for option in options:
            kind = t.get_origin(option) or option
            try:
                converted = self.default(value, option)
            except (TypeError, ValueError):
                continue
            if isinstance(kind, type) and kind is not Any and isinstance(converted, kind):
                return converted
        return value


def model_from_json_schema(
    base: type[Model], schema: Mapping[str, Any], name: str | None = None, module: str | None = None
) -> type[Model]:
    if not isinstance(schema, Mapping):
        raise TypeError(f"Expected a JSON schema mapping, got {type(schema).__name__}.")
    converter = _SchemaConverter(base, schema, module or __name__)
    resolved = converter.resolve(schema)
    if resolved.get("type", "object") != "object":
        raise ValueError("Model.from_json_schema expects a schema of type 'object'.")
    resolved.setdefault("$pointer", "#")
    name = name or _class_name(resolved.get("title") or resolved.get("$name") or "Model")
    return t.cast("type[Model]", converter.model(resolved, name))
