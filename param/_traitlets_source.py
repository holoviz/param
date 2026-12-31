"""Build Models from traitlets definitions without importing traitlets at Param startup."""
from __future__ import annotations

import sys
import typing as t

from typing import Any

from ._model_sources import _create_model, _subscript
from .parameterized import Parameter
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
    if factory is ClassSelector and isinstance(trait, tl.Instance) and trait.default_value is tl.Undefined:
        # Instance defaults can construct a child widget. Defer them until needed.
        default = None
        kwargs["default_factory"] = trait.default
    else:
        try:
            default = trait.default()
        except Exception:
            # Custom traits may need an owning instance to compute a default.
            default = None
        if default is tl.Undefined:
            default = None
    kwargs.update(default=default, allow_None=trait.allow_none, doc=trait.help, constant=trait.read_only,
                  metadata={"trait": trait.name}, allow_refs=False)
    if isinstance(default, (list, dict, set, tuple, bytearray)):
        kwargs["instantiate"] = True
    try:
        return factory(**kwargs)
    except (TypeError, ValueError):
        # Some traits depend on an instance default to satisfy their bounds.
        kwargs.update(default=None, allow_None=True)
        return factory(**kwargs)


def model_from_traitlets(
    base: type[Model], source: Any, name: str | None,
    include: t.Iterable[str] | None, exclude: t.Iterable[str] | None,
) -> type[Model] | Model:
    try:
        import traitlets as tl
    except ImportError as e:
        raise ImportError("Model.from_traitlets requires traitlets to be installed.") from e
    if not isinstance(source, type) or not issubclass(source, tl.HasTraits):
        raise TypeError("Expected a HasTraits class.")

    traits = source.class_traits()
    if include is None:
        selected = {n for n, trait in traits.items() if trait.metadata.get("sync")} or set(traits)
        selected = {n for n in selected if not n.startswith("_")}
    else:
        selected = set(include)
    selected.difference_update(exclude or ())
    fields: dict[str, Any] = {}
    for key in sorted(selected):
        attr = key
        while hasattr(base, attr) or attr in fields or attr == "unlink":
            attr += "_"
        fields[attr] = _parameter(traits[key])
    return _create_model(base, name or source.__name__, {}, fields, source.__doc__, source.__module__)


class _VariableTuple(Tuple):
    """An untyped traitlets Tuple does not fix its length from the default."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.length = None

    def _validate_length(self, val, length):
        pass
