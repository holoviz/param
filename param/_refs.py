"""
Reference bookkeeping behind ``bind``, ``depends`` and ``rx``: the live
dependency information stored on ``_dinfo`` and the epoch that invalidates
its cached views.
"""
from __future__ import annotations

import typing as t

from collections.abc import ItemsView, Mapping, ValuesView
from itertools import count

from . import parameterized as _pm

if t.TYPE_CHECKING:

    from .parameterized import Parameter

# Hook to apply to depends and bind arguments to turn them into valid parameters
_reference_transforms: list[t.Callable[[t.Any], t.Any]] = []

def register_reference_transform(transform):
    """
    Append a transform to extract potential parameter dependencies
    from an object.

    Parameters
    ----------
    transform: Callable[Any, Any]

    """
    return _reference_transforms.append(transform)

# Bumped whenever an object's references change, so `rx` can memoise walks
# over the graph those references are part of. `next()` on a count does not
# lose concurrent bumps the way `+= 1` can; this relies on the GIL or on
# CPython's per-object locking.
_ref_counter = count(1)
_ref_epoch = [0]


def _bump_ref_epoch() -> None:
    _ref_epoch[0] = next(_ref_counter)


# Resolve once per iterator so a redefinition cannot invalidate its keys.
class _RefItems(ItemsView):
    __slots__ = ()
    _mapping: _FlatRefs

    def __iter__(self):
        return iter(self._mapping._flat().items())


class _RefValues(ValuesView):
    __slots__ = ()
    _mapping: _FlatRefs

    def __iter__(self):
        return iter(self._mapping._flat().values())


class _FlatRefs(Mapping[str, 'Parameter']):
    """Read-only keyword dependencies, with the names used by HoloViews streams."""

    __slots__ = ('raw', '_bound', '_cache')

    def __init__(self, refs, bound=False):
        self.raw = refs
        self._bound = bound
        self._cache = None

    def parameters(self):
        return list(self._flat().values())

    def _dynamic(self):
        return any(_has_dynamic_spec(ref) for ref in self.raw.values())

    def _flatten(self):
        flat = {}
        fixed = True
        for key, ref in self.raw.items():
            if isinstance(ref, (_pm.Parameter, str)):
                flat[key] = ref
                continue
            if not self._bound or key == '__fn':
                fixed = False
                # A name that passed for the argument itself would make
                # HoloViews call the function with the wrong value.
                base = key if self._bound else f'__kwarg_{key}'
                for i, p in enumerate(_pm.resolve_ref(ref)):
                    name = base if not i else f'{base}_arg{i}'
                    while i and name in self.raw:
                        name += '_'
                    flat[name] = p
                continue
            info = ref._dinfo
            if isinstance(info, _LiveDependencyInfo):
                args, kw = info.args, info.refs._flat()
                cache = info.refs._cache
                if args or cache is None or cache[0] is not None:
                    fixed = False
            else:
                fixed = False
                args, kw = info.get('dependencies', ()), info.get('kw', {})
            for i, arg in enumerate(args):
                name = f'{key}_arg{i}'
                for j, p in enumerate(_resolve_dep(ref, arg)):
                    flat[name if not j else f'{name}_arg{j}'] = p
            prefix = f'{key}_' if key.startswith('__kwarg_') else f'{key}_arg_'
            for name, p in kw.items():
                flat[prefix + name] = p
        return flat, fixed

    def _flat(self) -> dict[str, Parameter]:
        cache = self._cache
        epoch = _ref_epoch[0]
        if cache is not None and (cache[0] is None or cache[0] == epoch):
            return cache[1]
        flat, fixed = self._flatten()
        # Direct Parameter bindings stay fixed across epochs, while dotted
        # specs can follow a replacement without an epoch bump.
        if fixed or not self._dynamic():
            self._cache = (None if fixed else epoch, flat)
        return flat

    def __repr__(self):
        return repr(self._flat())

    def __getitem__(self, key):
        cache = self._cache
        if cache is not None and cache[0] is None:
            return cache[1][key]
        return self._flat()[key]

    def items(self):
        return _RefItems(self)

    def values(self):
        cache = self._cache
        if cache is not None and cache[0] is None:
            return cache[1].values()
        return _RefValues(self)

    def __iter__(self):
        return iter(self._flat())

    def __len__(self):
        return len(self._flat())


def _has_dynamic_spec(ref) -> bool:
    """Whether a subobject replacement can change the resolved Parameters."""
    ref = _pm.transform_reference(ref)
    if isinstance(ref, _pm.Parameter):
        return False
    info = getattr(ref, '_dinfo', None)
    if info is None:
        return False
    if isinstance(info, _LiveDependencyInfo):
        if info.refs._dynamic():
            return True
        nested = info.args
    else:
        nested = (*info.get('dependencies', ()), *info.get('kw', {}).values())
    for dep in nested:
        if isinstance(dep, str):
            # A method name can hide a dotted spec on the referenced method.
            owner = _pm.get_method_owner(ref)
            if owner is None or dep not in owner.param:
                return True
        elif _has_dynamic_spec(dep):
            return True
    return False


class _LiveDependencyInfo(dict):
    """A shallow dict copy shares the view, while copying ``kw`` takes a snapshot."""

    __slots__ = ('args', 'refs')

    def __init__(self, info, args, kw, watch, on_init, bound):
        self.args = args
        self.refs = _FlatRefs(kw, bound)
        if args and any(hasattr(arg, '_dinfo') for arg in args):
            args = _FlatRefs({str(i): arg for i, arg in enumerate(args)}).values()
        super().__init__(info, dependencies=args, kw=self.refs, watch=watch, on_init=on_init)


def _resolve_dep(reference, arg) -> list[Parameter]:
    if isinstance(arg, _pm.Parameter):
        return [arg]
    if isinstance(arg, str):
        owner = _pm.get_method_owner(reference)
        if owner is None:
            msg = f'Cannot resolve reference {arg!r} on {reference!r} since it is not a method.'
            raise ValueError(msg)
        if arg in owner.param:
            arg = owner.param[arg]
        elif '.' in arg:
            path = arg.split('.')
            arg = owner
            for attr in path[:-1]:
                arg = getattr(arg, attr)
            arg = arg.param[path[-1]]
        else:
            arg = getattr(owner, arg)
    return _pm.resolve_ref(arg)
