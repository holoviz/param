from __future__ import annotations

import inspect
import typing as t

from collections import defaultdict
from functools import wraps

from .parameterized import (
    Event, Parameter, Parameterized, ParameterizedMetaclass, Watcher, resolve_ref,
    resolve_value, transform_reference, _LiveDependencyInfo,
)
from ._utils import iscoroutinefunction

if t.TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    _Y = t.TypeVar("_Y")
    _T = t.TypeVar("_T")

_P = t.ParamSpec("_P")
_FullP = t.ParamSpec("_FullP")
_R = t.TypeVar("_R", covariant=True)
_S = t.TypeVar("_S")
Dependency = Parameter | str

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
    func: Callable[t.Concatenate[_S, _P], _R], /, *dependencies: Dependency, watch: bool = False, on_init: bool = False, **kw: Dependency
) -> DependsFunc[_P, _R]:
    ...

@t.overload
def depends(
    *dependencies: str, watch: bool = False, on_init: bool = False
) -> Callable[[Callable[t.Concatenate[_S, _P], _R]], DependsFunc[_P, _R]]:
    ...

@t.overload
def depends(
    *dependencies: Parameter, watch: bool = False, on_init: bool = False, **kw: Parameter
) -> Callable[[Callable[t.Concatenate[_S, _P], _R]], DependsFunc[_P, _R]]:
    ...

def depends(
    *dependencies: Dependency | Callable[t.Concatenate[_S, _P], _R], watch: bool = False, on_init: bool = False, **kw: Dependency
) -> DependsFunc[_P, _R] | Callable[[Callable[t.Concatenate[_S, _P], _R]], DependsFunc[_P, _R]]:
    """
    Annotates a function or :class:`Parameterized` method to express its dependencies.

    The specified dependencies can be either be :class:`Parameter` instances or if a
    method is supplied they can be defined as strings referring to Parameters
    of the class, or Parameters of subobjects (Parameterized objects that are
    values of this object's parameters). Dependencies can either be on
    Parameter values, or on other metadata about the Parameter.

    Parameters
    ----------
    watch : bool, optional
        Whether to invoke the function/method when the dependency is updated,
        by default ``False``.
    on_init : bool, optional
        Whether to invoke the function/method when the instance is created,
        by default ``False``.

    Notes
    -----
    ``depends(func, *deps)`` also accepts the function directly. A bound
    function (:func:`param.bind`) passed first on its own, or followed only
    by string specs, is a dependency, so ``@depends(bound, watch=True)``
    decorates the next function. Followed by other dependencies it is
    still the function being wrapped; to depend on it in that case, pass
    it after another dependency, e.g. ``@depends(p.param.b, bound)``.
    """
    if (
        dependencies and callable(dependencies[0])
        and not isinstance(dependencies[0], (str, Parameter))
        # A bound function (param.bind) alone or followed by string specs is
        # a reference to depend on; followed by other dependencies it is
        # the function to wrap, as in `depends(func, *deps)`.
        and not (
            hasattr(dependencies[0], "__bound_function__") and not kw
            and all(isinstance(dep, str) for dep in dependencies[1:])
        )
        # An rx expression is callable but is a dependency, not the function.
        and transform_reference(dependencies[0]) is dependencies[0]
    ):
        func = t.cast("Callable[t.Concatenate[_S, _P], _R]", dependencies[0])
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
    # A reference (an rx expression or a bound function) is watched through
    # the parameters it depends on.
    param_deps = [
        p for dep in (*param_args, *param_kwargs.values())
        for p in resolve_ref(dep)
    ]

    if bound:
        # bind reads its arguments itself. Evaluating them here would call
        # nested functions twice on each event.
        param_kwargs = {n: dep for n, dep in param_kwargs.items() if isinstance(dep, Parameter)}

    def _resolve_args() -> tuple[t.Any, ...]:
        args: list[t.Any] = []
        for dep in param_args:
            if isinstance(dep, Parameter) and (dep.owner is None or dep.name is None):
                continue
            args.append(resolve_value(dep))
        return tuple(args)

    def _resolve_kwargs() -> dict[str, t.Any]:
        dep_kwargs: dict[str, t.Any] = {}
        for key, dep in param_kwargs.items():
            if isinstance(dep, Parameter) and (dep.owner is None or dep.name is None):
                continue
            dep_kwargs[key] = resolve_value(dep)
        return dep_kwargs

    if inspect.isgeneratorfunction(func):
        def cb_gen(*events: Event):
            args = _resolve_args()
            dep_kwargs = _resolve_kwargs()
            for val in func(*args, **dep_kwargs):
                yield val
        cb = cb_gen
    elif inspect.isasyncgenfunction(func):
        async def cb_async_gen(*events: Event):
            args = _resolve_args()
            dep_kwargs = _resolve_kwargs()
            async for val in func(*args, **dep_kwargs):
                yield val
        cb = cb_async_gen
    elif iscoroutinefunction(func):
        async def cb_coro(*events: Event):
            args = _resolve_args()
            dep_kwargs = _resolve_kwargs()
            func_coro = t.cast("Callable[_FullP, t.Awaitable[t.Any]]", func)
            await func_coro(*args, **dep_kwargs)
        cb = cb_coro
    else:
        def cb_sync(*events: Event):
            args = _resolve_args()
            dep_kwargs = _resolve_kwargs()
            return func(*args, **dep_kwargs)
        cb = cb_sync

    grouped = defaultdict(list)
    for dep in param_deps:
        grouped[id(dep.owner)].append(dep)
    for group in grouped.values():
        if group[0].owner is None:
            continue
        typed_depends._watchers.append(
            group[0].owner.param.watch(cb, [dep.name for dep in group])
        )

    return typed_depends
