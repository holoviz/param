from __future__ import annotations

import inspect
import typing as t

from functools import wraps

from .parameterized import (
    Event, Parameter, Parameterized, ParameterizedMetaclass, Watcher, watch_ref,
    resolve_ref, resolve_value, transform_reference, _LiveDependencyInfo,
)
from ._utils import Skip, iscoroutinefunction

if t.TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    from .reactive import reactive_ops

    _Y = t.TypeVar("_Y")
    _T = t.TypeVar("_T")

_P = t.ParamSpec("_P")
_FullP = t.ParamSpec("_FullP")
_R = t.TypeVar("_R", covariant=True)
_S = t.TypeVar("_S")

class _Reactive(t.Protocol):
    @property
    def rx(self) -> reactive_ops: ...

class _BoundFunction(_Reactive, t.Protocol[_P, _R]):
    def __call__(self, *args: _P.args, **kwargs: _P.kwargs) -> _R: ...

Reference = Parameter | _Reactive
Dependency = Reference | str

class DependencyInfo(t.TypedDict):
    dependencies: Collection[Dependency]
    kw: Mapping[str, Dependency]
    watch: bool
    on_init: bool

class _DepsFn(t.Protocol[_FullP, _R]):
    _dinfo: DependencyInfo
    _watchers: list[Watcher]
    def __call__(self, *args: _FullP.args, **kwargs: _FullP.kwargs) -> _R: ...

class DependsFunc(t.Protocol[_P, _R]):
    _dinfo: DependencyInfo
    _watchers: list[Watcher]
    def __call__(self, *args: _P.args, **kwargs: _P.kwargs) -> _R: ...


@t.overload
def depends(
    *dependencies: Reference, watch: bool = False, on_init: bool = False, **kw: Reference
) -> Callable[[Callable[t.Concatenate[_S, _P], _R]], DependsFunc[_P, _R]]:
    ...

@t.overload
def depends(
    func: Callable[t.Concatenate[_S, _P], _R], /, *dependencies: Dependency, watch: bool = False, on_init: bool = False, **kw: Dependency
) -> DependsFunc[_P, _R]:
    ...

@t.overload
def depends(
    *dependencies: str, watch: bool = False, on_init: bool = False
) -> Callable[[Callable[t.Concatenate[_S, _P], _R]], DependsFunc[_P, _R]]:
    ...

def depends(
    *dependencies: Dependency | Callable[t.Concatenate[_S, _P], _R], watch: bool = False, on_init: bool = False, **kw: Dependency
) -> DependsFunc[_P, _R] | Callable[[Callable[t.Concatenate[_S, _P], _R]], DependsFunc[_P, _R]]:
    """
    Annotates a function or :class:`Parameterized` method to express its dependencies.

    Dependencies can be :class:`Parameter` instances, reactive expressions or
    functions returned by :func:`param.bind`. A leading bound function is a
    dependency when used alone or followed only by string specifications.
    With other dependencies, ``depends(bound, *deps)`` wraps the bound function.
    Free functions receive resolved values as positional or keyword arguments.
    Watched methods run on the instance without additional arguments. Methods
    can also use strings to refer to Parameters on the class or its subobjects,
    including Parameter metadata.

    Parameters
    ----------
    watch : bool, optional
        Whether to invoke the function/method when the dependency is updated,
        by default ``False``.
    on_init : bool, optional
        Whether to invoke the function/method when the instance is created,
        by default ``False``.

    """
    dep0 = dependencies[0] if dependencies else None
    if (
        callable(dep0) and not isinstance(dep0, (str, Parameter))
        and transform_reference(dep0) is dep0
        and not (
            hasattr(dep0, '__bound_function__') and not kw
            and all(isinstance(d, str) for d in dependencies[1:])
        )
    ):
        func = t.cast("Callable[t.Concatenate[_S, _P], _R]", dep0)
        deps = t.cast("tuple[Dependency, ...]", dependencies[1:])
        return t.cast("DependsFunc[_P, _R]", _depends_impl(func, *deps, watch=watch, on_init=on_init, **kw))

    deps = t.cast("tuple[Dependency, ...]", dependencies)

    def _decorator(func: Callable[t.Concatenate[_S, _P], _R]) -> DependsFunc[_P, _R]:
        return t.cast("DependsFunc[_P, _R]", _depends_impl(func, *deps, watch=watch, on_init=on_init, **kw))

    return _decorator


def _is_watchable(dep: t.Any) -> bool:
    return isinstance(dep, Parameter) or hasattr(dep, '_dinfo')


def _depends_impl(
    func: Callable[_FullP, _R], /, *dependencies: Dependency, watch: bool = False, on_init: bool = False, **kw: Dependency
) -> _DepsFn[_FullP, _R]:
    dependencies, kw = (
        tuple(transform_reference(arg) for arg in dependencies),
        {key: transform_reference(arg) for key, arg in kw.items()}
    )

    if inspect.isgeneratorfunction(func):
        @wraps(func)
        def _depends_gen(*args, **kw):
            for val in func(*args, **kw):
                yield val
        _depends = t.cast("Callable[_FullP, _R]", _depends_gen)
    elif inspect.isasyncgenfunction(func):
        @wraps(func)
        async def _depends_async_gen(*args, **kw):
            async for val in func(*args, **kw):
                yield val
        _depends = t.cast("Callable[_FullP, _R]", _depends_async_gen)
    elif iscoroutinefunction(func):
        F = t.cast("Callable[_FullP, t.Awaitable[_R]]", func)
        @wraps(func)
        async def _depends_coro(*args, **kw):
            return await F(*args, **kw)
        _depends = t.cast("Callable[_FullP, _R]", _depends_coro)
    else:
        @wraps(func)
        def _depends_sync(*args, **kw):
            return func(*args, **kw)
        _depends = t.cast("Callable[_FullP, _R]", _depends_sync)

    deps = list(dependencies)+list(kw.values())
    string_specs = False
    bound = hasattr(func, '__bound_function__')
    live = bound
    for dep in deps:
        if isinstance(dep, str):
            string_specs = True
        elif hasattr(dep, '_dinfo'):
            live = True
        elif not isinstance(dep, Parameter):
            raise ValueError('The depends decorator only accepts string '
                             'types referencing a parameter or parameter '
                             'instances, found %s type instead.' %
                             type(dep).__name__)
        elif not (isinstance(dep.owner, Parameterized) or
                  (isinstance(dep.owner, ParameterizedMetaclass))):
            owner = 'None' if dep.owner is None else '%s class' % type(dep.owner).__name__
            raise ValueError('Parameters supplied to the depends decorator, '
                             'must be bound to a Parameterized class or '
                             'instance, not %s.' % owner)

    if (any(isinstance(dep, Parameter) for dep in deps) and
        any(isinstance(dep, str) for dep in deps)):
        raise ValueError('Dependencies must either be defined as strings '
                         'referencing parameters on the class defining '
                         'the decorated method or as parameter instances. '
                         'Mixing of string specs and parameter instances '
                         'is not supported.')
    elif string_specs and kw:
        raise AssertionError('Supplying keywords to the decorated method '
                             'or function is not supported when referencing '
                             'parameters by name.')

    info = getattr(func, '_dinfo', {})
    if live:
        _dinfo = t.cast("DependencyInfo", _LiveDependencyInfo(info, dependencies, kw, watch, on_init, bound))
    else:
        _dinfo = t.cast("DependencyInfo", dict(info, dependencies=dependencies, kw=kw, watch=watch, on_init=on_init))

    typed_depends = t.cast("_DepsFn[_FullP, _R]", _depends)
    typed_depends._dinfo = _dinfo
    # Preserve watchers from a decorator this one stacks on top of.
    typed_depends._watchers = list(getattr(func, '_watchers', ()))

    if string_specs or not watch:
         # string_specs case handled elsewhere (later), in Parameterized.__init__
         return typed_depends
    param_args = [dep for dep in dependencies if _is_watchable(dep)]
    param_kwargs = {n: dep for n, dep in kw.items() if _is_watchable(dep)}
    param_deps = (*param_args, *param_kwargs.values())

    if bound:
        # bind reads its arguments itself. Evaluating them here would call
        # nested functions twice on each event.
        param_kwargs = {n: dep for n, dep in param_kwargs.items() if isinstance(dep, Parameter)}

    inputs = resolve_ref(param_deps, recursive=True, flat=False) if live else ()

    def _resolve_args(events) -> tuple[tuple[t.Any, ...], dict[str, t.Any]]:
        resolve: Callable[[t.Any], t.Any] = resolve_value
        if inputs:
            from .reactive import _check_bind_events, _resolve_dependency  # reactive imports _depends_impl
            _check_bind_events(inputs, events)
            resolve = _resolve_dependency
        args: list[t.Any] = []
        for dep in param_args:
            if isinstance(dep, Parameter) and (dep.owner is None or dep.name is None):
                continue
            args.append(resolve(dep))
        dep_kwargs: dict[str, t.Any] = {}
        for key, dep in param_kwargs.items():
            if isinstance(dep, Parameter) and (dep.owner is None or dep.name is None):
                continue
            dep_kwargs[key] = resolve(dep)
        return tuple(args), dep_kwargs

    # Deferred callbacks resolve their inputs outside the watcher's Skip handler.
    if inspect.isgeneratorfunction(func):
        def cb_gen(*events: Event):
            try:
                args, dep_kwargs = _resolve_args(events)
            except Skip:
                return
            for val in func(*args, **dep_kwargs):
                yield val
        cb = cb_gen
    elif inspect.isasyncgenfunction(func):
        async def cb_async_gen(*events: Event):
            try:
                args, dep_kwargs = _resolve_args(events)
            except Skip:
                return
            async for val in func(*args, **dep_kwargs):
                yield val
        cb = cb_async_gen
    elif iscoroutinefunction(func):
        async def cb_coro(*events: Event):
            try:
                args, dep_kwargs = _resolve_args(events)
            except Skip:
                return
            func_coro = t.cast("Callable[_FullP, t.Awaitable[t.Any]]", func)
            await func_coro(*args, **dep_kwargs)
        cb = cb_coro
    else:
        def cb_sync(*events: Event):
            args, dep_kwargs = _resolve_args(events)
            return func(*args, **dep_kwargs)
        cb = cb_sync

    typed_depends._watchers.extend(watch_ref(param_deps, cb, recursive=True, queued=watch == 'queued'))

    return typed_depends
