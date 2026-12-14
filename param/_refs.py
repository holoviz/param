"""
Reference bookkeeping behind ``bind``, ``depends`` and ``rx``: the live
dependency information stored on ``_dinfo`` and the epoch that invalidates
its cached views.
"""
from __future__ import annotations

import typing as t

from collections.abc import Mapping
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


class _FlatRefs(Mapping[str, 'Parameter']):
    """Read-only keyword dependencies, with the names used by HoloViews streams."""

    __slots__ = ('_refs', '_bound', '_cache')

    def __init__(self, refs, bound=False):
        self._refs = refs
        self._bound = bound
        self._cache = None

    def parameters(self):
        return [p for ref in self._refs.values() for p in _pm.resolve_ref(ref)]

    def _dynamic(self):
        return any(_has_dotted_spec(ref) for ref in self._refs.values())

    def _flatten(self):
        flat = {}
        for key, ref in self._refs.items():
            if isinstance(ref, (_pm.Parameter, str)):
                flat[key] = ref
                continue
            if not self._bound or key == '__fn':
                # A name that passed for the argument itself would make
                # HoloViews call the function with the wrong value.
                base = key if self._bound else f'__kwarg_{key}'
                for i, p in enumerate(_pm.resolve_ref(ref)):
                    name = base if not i else f'{base}_arg{i}'
                    while i and name in self._refs:
                        name += '_'
                    flat[name] = p
                continue
            info = ref._dinfo
            args = info.args if isinstance(info, _LiveDependencyInfo) else info.get('dependencies', ())
            for i, arg in enumerate(args):
                name = f'{key}_arg{i}'
                for j, p in enumerate(_resolve_dep(ref, arg)):
                    flat[name if not j else f'{name}_arg{j}'] = p
            prefix = f'{key}_' if key.startswith('__kwarg_') else f'{key}_arg_'
            for name, p in info.get('kw', {}).items():
                flat[prefix + name] = p
        return flat

    def _flat(self) -> dict[str, Parameter]:
        epoch = _ref_epoch[0]
        cache = self._cache
        if cache is None or cache[0] != epoch:
            # A dotted spec follows values that no epoch bump announces, so
            # views over one are recomputed on every read.
            dynamic = self._dynamic()
            self._cache = cache = (None if dynamic else epoch, self._flatten())
        return cache[1]

    def __getitem__(self, key):
        return self._flat()[key]

    def __iter__(self):
        return iter(self._flat())

    def __len__(self):
        return len(self._flat())


def _has_dotted_spec(ref) -> bool:
    """Whether resolving ``ref`` follows a dotted string spec such as ``'sub.a'``."""
    ref = _pm.transform_reference(ref)
    info = getattr(ref, '_dinfo', None)
    if info is None:
        return False
    if isinstance(info, _LiveDependencyInfo):
        if info['kw']._dynamic():
            return True
        nested = info.args
    else:
        nested = (*info.get('dependencies', ()), *info.get('kw', {}).values())
    return any(
        ('.' in dep) if isinstance(dep, str) else _has_dotted_spec(dep)
        for dep in nested
    )


class _LiveDependencyInfo(dict):
    """A shallow dict copy shares the view, while copying ``kw`` takes a snapshot."""

    __slots__ = ('args',)

    def __init__(self, info, args, kw, watch, on_init, bound):
        self.args = args
        if args and any(hasattr(arg, '_dinfo') for arg in args):
            args = _FlatRefs({str(i): arg for i, arg in enumerate(args)}).values()
        super().__init__(info, dependencies=args, kw=_FlatRefs(kw, bound), watch=watch, on_init=on_init)

    @property
    def refs(self):
        return self['kw']._refs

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
