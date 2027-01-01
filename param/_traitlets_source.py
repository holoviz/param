"""Build Models from traitlets definitions without importing traitlets at Param startup."""
from __future__ import annotations

import copy
import sys
import typing as t
import warnings
import weakref

from contextlib import nullcontext
from typing import Any

from ._model_sources import _create_model, _subscript
from .parameterized import Comparator, Parameter, edit_constant
from .parameters import Bytes, ClassSelector, Dict, List, Selector, Tuple
from .typed import Model, _annotation_parameter_factory


def _python_type(trait: Any) -> type | None:
    import traitlets as tl

    types = {tl.Bool: bool, tl.Int: int, tl.Float: float, tl.Unicode: str, tl.Bytes: bytes}
    for cls in type(trait).__mro__:
        if cls in types:
            return types[cls]
    if isinstance(trait, tl.Instance) and isinstance(trait.klass, type):
        return trait.klass
    return None


def _parameter_type(trait: Any) -> tuple[type[Parameter], dict[str, Any]]:
    import traitlets as tl

    if isinstance(trait, tl.Enum):
        return Selector, {"objects": list(trait.values) if trait.values is not None else []}
    if isinstance(trait, tl.List):
        high = None if trait._maxlen == sys.maxsize else trait._maxlen
        return List, {"item_type": _python_type(trait._trait), "bounds": (trait._minlen, high)}
    if isinstance(trait, tl.Tuple):
        if trait._traits:
            return Tuple, {"length": len(trait._traits)}
        return _VariableTuple, {"length": None}
    if isinstance(trait, tl.Dict):
        return Dict, {}
    if isinstance(trait, tl.Union):
        members = tuple(_python_type(member) for member in trait.trait_types)
        if members and None not in members:
            return _annotation_parameter_factory(_subscript(t.Union, members))
        return Parameter, {}
    annotation = _python_type(trait)
    if annotation is None:
        return Parameter, {}
    if isinstance(trait, tl.Instance):
        return ClassSelector, {"class_": annotation}
    if annotation is bytes:
        return Bytes, {}
    factory, kwargs = _annotation_parameter_factory(annotation)
    if isinstance(trait, (tl.Int, tl.Float)):
        low = None if trait.min == -float("inf") else trait.min
        high = None if trait.max == float("inf") else trait.max
        if low is not None or high is not None:
            kwargs["bounds"] = (low, high)
    return factory, kwargs


def _parameter(trait: Any) -> Parameter:
    import traitlets as tl

    factory, kwargs = _parameter_type(trait)
    if (
        factory is ClassSelector and isinstance(trait, tl.Instance) and not isinstance(trait, tl.Container)
        and trait.default_value is tl.Undefined and not trait.read_only
    ):
        # Instance defaults can construct a child widget. Defer them until needed.
        default = None
        kwargs["default_factory"] = trait.default
    else:
        try:
            default = trait.default()
        except Exception:  # cleanup: ignore[blind-except] Custom defaults may require an owner.
            default = None
        if default is tl.Undefined:
            default = None
    allow_none = trait.allow_none or default is None or (
        isinstance(trait, tl.Union) and any(member.allow_none for member in trait.trait_types)
    )
    kwargs.update(
        default=default, allow_None=allow_none, doc=trait.help or None, constant=trait.read_only,
        metadata={"trait": trait.name}, allow_refs=False,
    )
    if default is not None and not isinstance(default, (int, float, complex, str, bytes, type, memoryview)):
        kwargs["instantiate"] = True
    try:
        return factory(**kwargs)
    except (TypeError, ValueError):
        # Some traits depend on an instance default to satisfy their bounds.
        kwargs.update(default=None, allow_None=True)
        return factory(**kwargs)


def _trait_value(source, key):
    import traitlets as tl

    if source.trait_has_value(key):
        return getattr(source, key)
    # Traits such as Enum and Instance can be unset until their first write.
    # Reading an unset Enum also warns about traitlets' own Undefined default.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Explicit using of Undefined", DeprecationWarning, "traitlets")
        try:
            return getattr(source, key)
        except tl.TraitError:  # cleanup: ignore[silent-except] An unset trait maps to None.
            return None


def model_from_traitlets(
    base: type[Model], source: Any, name: str | None,
    include: t.Iterable[str] | None, exclude: t.Iterable[str] | None,
) -> type[Model] | Model:
    try:
        import traitlets as tl
    except ImportError as e:
        raise ImportError("Model.from_traitlets requires traitlets to be installed.") from e
    cls = source if isinstance(source, type) else type(source)
    if not issubclass(cls, tl.HasTraits):
        raise TypeError("Expected a HasTraits class or instance.")

    traits = cls.class_traits()
    if include is None:
        selected = {n for n, trait in traits.items() if trait.metadata.get("sync")} or set(traits)
        selected = {n for n in selected if not n.startswith("_")}
    else:
        selected = set(include)
    selected.difference_update(exclude or ())
    fields: dict[str, Any] = {"unlink": _unlink, "__reduce__": _reduce}
    values = {}
    for key in sorted(selected):
        attr = key
        while hasattr(base, attr) or attr in fields or attr == "_trait_link":
            attr += "_"
        p = _parameter(traits[key])
        if source is not cls:
            values[attr] = _trait_value(source, key)
            p = _compatible(p, values[attr])
        fields[attr] = p
    model = _create_model((base,), name or cls.__name__, {}, fields, cls.__doc__, cls.__module__)
    if source is cls:
        return model
    mirror = model(**values)
    if values:
        vars(mirror)["_trait_link"] = _TraitLink(source, mirror, values)
    return mirror


def _compatible(p: Parameter, value: Any) -> Parameter:
    # Validate separately so a ValueError raised by a user watcher propagates.
    try:
        p._validate(value)
    except (ValueError, TypeError):
        return Parameter(default=p.default, doc=p.doc, constant=p.constant, metadata=p.metadata,
                         instantiate=p.instantiate, allow_refs=False)
    return p


def _unlink(self):
    """Stop synchronizing with the traitlets instance, keeping the current values."""
    link = vars(self).pop("_trait_link", None)
    if link is not None:
        self.param.unwatch(link.watcher)
        source = link.source()
        if source is not None:
            source.unobserve(link.from_trait, names=list(link.names))


def _reduce(self):
    # Dynamic Model classes have no importable name. Save the descriptors
    # without their owners, rather than pickling the source or its observers.
    cls = type(self)
    fields = {}
    for name in cls.__dict__:
        if name in self.param and name != "name":
            p = copy.copy(self.param[name])
            p.owner = p.default_factory = None
            p.watchers = {}
            fields[name] = p
    return _restore, (cls.__base__, cls.__name__, fields, self.param.values())


def _restore(base, name, fields, values):
    fields.update(unlink=_unlink, __reduce__=_reduce)
    return _create_model((base,), name, {}, fields, None, __name__)(**values)


def _same(a, b):
    if a is b:
        return True
    if type(a) is not type(b):
        return False
    try:
        if isinstance(a, (list, tuple)):
            return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
        if isinstance(a, dict):
            return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
        if "numpy" in sys.modules:
            import numpy as np
            if isinstance(a, np.ndarray):
                return a.dtype == b.dtype and np.array_equal(a, b, equal_nan=a.dtype.kind in "fcMm")
        return bool(Comparator.is_equal(a, b) or a == b)
    except Exception:  # cleanup: ignore[blind-except] Equality is user-defined and may raise.
        return False


class _TraitLink:

    def __init__(self, source, mirror, values):
        self.source = weakref.ref(source)
        self.mirror = mirror
        self.names = {mirror.param[attr].metadata["trait"]: attr for attr in values}
        self.watcher = mirror.param.watch(self.to_traits, list(values), onlychanged=False, queued=True)
        source.observe(self.from_trait, names=list(self.names))

    def from_trait(self, change):
        # Another observer may have replaced the value before this one ran
        self.update(self.names[change.name], _trait_value(change.owner, change.name))

    def update(self, attr, value):
        mirror = self.mirror
        if _same(getattr(mirror, attr), value):
            return
        p = mirror.param[attr]
        compatible = _compatible(p, value)
        if compatible is not p:
            # Each mirror has its own generated class. Discard its stale
            # instance descriptor when replacing the inferred class descriptor.
            mirror.param.add_parameter(attr, compatible)
            mirror._param__private.params.pop(attr, None)
        with edit_constant(mirror):
            setattr(mirror, attr, value)

    def to_traits(self, *events: Any) -> None:
        source = self.source()
        if source is None:
            return
        updates = {}
        for event in events:
            key = self.mirror.param[event.name].metadata["trait"]
            if not _same(_trait_value(source, key), event.new):
                updates[key] = event.new
        if not updates:
            return
        hold_sync: t.Callable[[], t.ContextManager] | None = getattr(source, "hold_sync", None)
        # For a single write, validate before storing the value. Traitlets
        # defers validation in a hold and only rolls back TraitError.
        batch = len(updates) > 1
        sync = hold_sync() if batch and callable(hold_sync) else nullcontext()
        try:
            with sync, source.hold_trait_notifications() if batch else nullcontext():
                for key, value in updates.items():
                    setattr(source, key, value)
        finally:
            # Rejected and silently coerced values need not trigger observe().
            for key in updates:
                self.update(self.names[key], _trait_value(source, key))


class _VariableTuple(Tuple):
    """An untyped traitlets Tuple does not fix its length from the default."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.length = None

    def _validate_length(self, val, length):
        pass
