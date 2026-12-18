"""
Reactive API for Dynamic Expression Pipelines.

`rx` provides a wrapper around Python objects, enabling the creation of
reactive expression pipelines that dynamically update based on changes to their
underlying parameters or widgets. This approach simplifies the implementation of
dynamic, interactive behavior in Python code, particularly for data manipulation
and visualization tasks.

Overview
--------

An `rx` instance tracks and records the operations applied to a wrapped object,
constructing a chain of transformations that can reactively update as inputs change.
These operations are recorded and evaluated lazily, ensuring that the object state
remains up-to-date while enabling efficient re-computation.

The original input object is stored in a shared mutable list accessible via the
`_obj` property. This shared reference allows all `rx` instances derived from the
same object to reflect updates, whether through the `.value` property or due to
modifications in the underlying data.

Core Features
-------------

The `rx` implementation intercepts and records various operations performed on an
object, including:

- **Attribute Access**: Captured using `__getattribute__` to watch for method or
  property usage.
- **Method Calls**: Handled through `__call__` after an attribute is accessed.
- **Indexing**: Tracked via `__getitem__` for slicing or item access.
- **Operators**: Supports all standard operators (e.g., `__add__`, `__gt__`) to
  enable arithmetic and logical expressions.
- **NumPy Integration**: Overrides `__array_ufunc__` to capture NumPy universal
  function calls.

This functionality makes `rx` objects particularly well-suited for interactive
environments such as Jupyter notebooks or Python REPLs. Lazy evaluation ensures that
pipeline operations are executed only when their result is needed, enabling dynamic
inspection and interactive exploration. For instance, tab-completion and docstring
retrieval (`dfi.A.max?`) work seamlessly with reactive expressions.

Reactive Expression Mechanics
-----------------------------

When an operation is applied to an `rx` instance:

1. The operation is recorded in a structured format (stored in `_operation`).
2. A new `rx` instance is created using the `_clone` method.
3. The `_dirty` attribute is set to `True` for dependent objects, indicating the
   need for re-evaluation.

Each `_operation` dictionary includes:

- `fn`: The function or method to execute.
- `args`: Positional arguments for the function or method.
- `kwargs`: Keyword arguments for the function or method.
- `reverse`: A flag indicating whether the input object and first argument should
  be swapped during execution.
- `named_inputs`: Set by `.rx.pipe`, allowing `.rx.overrides` to address positional
  inputs by parameter name; the names are cached in `positional_names`.

Chain Tracking and Dependencies
-------------------------------

Reactive pipelines consist of chains of `rx` instances, with each instance linked
to its predecessor. The `_depth` attribute indicates the chain depth, starting at
0 for the root object. Note that `_depth` reflects the chain's outer structure, not
the total number of reactive instances in a pipeline.

Instances also track their dependencies to ensure accurate updates:
- `_method`: Temporarily stores the method or attribute accessed (e.g., `'head'`
  in `dfi.head()`).
- `_dirty`: Indicates whether the current value needs re-computation. Exposed
  publicly, together with the state of the nodes feeding a node, as
  `.rx.stale`.
- `_current`: Stores the result of the most recent computation.

Benefits and Use Cases
----------------------

The reactive approach eliminates the need for explicit callbacks and manual state
management, making it ideal for:

- Real-time data processing and visualization pipelines.
- Interactive dashboards and applications.
- Simplifying complex workflows with dynamic dependencies.

By leveraging Python's operator overloading and lazy evaluation, `rx` provides a
powerful and intuitive way to manage dynamic behavior in Python applications.
"""
from __future__ import annotations

import contextvars
import inspect
import logging
import math
import operator
import sys
import threading
import typing as t
import weakref

from collections import namedtuple
from collections.abc import (
    AsyncGenerator, Callable, Coroutine, Generator, Iterable, Iterator,
    Mapping, MutableMapping, Sequence, Sized
)
from itertools import chain, count
from functools import cached_property, partial, partialmethod
from types import FunctionType, MethodType, MappingProxyType

from ._refs import _LiveDependencyInfo, _bump_ref_epoch, _resolve_dep
from .depends import depends, _BoundFunction, _depends_impl
from .display import _display_accessors, _reactive_display_objs
from .parameterized import (
    Comparator, Parameter, Parameterized, Skip, Undefined, eval_function_with_deps,
    get_method_owner, register_reference_transform, resolve_ref, resolve_value,
    transform_reference, _is_async_fn, _is_bare_async_ref, _notify_weak_listeners,
    _register_weak_listener, _warn_bare_async_ref, _ref_epoch, _watch_async_ref_settle_change,
    Event as _ParameterEvent, watch_ref, _watch_inputs,
    _watch_ref_change, _WeakInvalidator, _FlatRefs, _Invalidation, _RxWatcher, _param_batch
)
from .parameters import Boolean, Event, String
from ._utils import _thread_state, _to_async_gen, iscoroutinefunction

if t.TYPE_CHECKING:
    import builtins
    from typing_extensions import Self

    _P = t.ParamSpec('_P')
    _R = t.TypeVar('_R')
    _Y = t.TypeVar('_Y')


logger = logging.getLogger(__name__)

#: Global default for ``rx(..., lazy=)`` when it is not passed explicitly.
lazy_default = False

_UNEVALUATED = object()

# First and last subscriptions propagate through shared parents. Lock the
# whole walk so a last removal cannot undo another node's first subscription.
_subscriber_lock = threading.RLock()


class ReactiveError:
    """A value representing an error raised while evaluating a reactive expression."""

    def __init__(self, exception: Exception, node=None):
        self.exception = exception
        if node is not None:
            # Keep the node once user code can reach it from the error.
            node = _expose(node)
        self.node = weakref.ref(node) if node is not None else None

    @property
    def label(self) -> str | None:
        """The label of the node that produced this error, or None if unset."""
        node = self.node() if self.node is not None else None
        return getattr(node, '_label', None) if node is not None else None

    def __bool__(self):
        return False

    def __str__(self):
        return str(self.exception)

    def __repr__(self):
        return f"ReactiveError({self.exception!r})"

    def __getitem__(self, key):
        return t.cast('t.Any', self.exception)[key]

    def __getattr__(self, name):
        return getattr(self.exception, name)


class RedefineHandle:
    """
    Registration returned by ``rx.on_redefine``; call `unregister()` to
    stop receiving notifications. Idempotent.

    .. versionadded:: 2.6.0
    """

    __slots__ = ('_node', '_token', '__weakref__')

    def __init__(self, node: 'rx', token: t.Any):
        self._node: weakref.ref | None = weakref.ref(node)
        self._token = token

    def unregister(self) -> None:
        """Stop calling the callback on structure changes."""
        node = self._node() if self._node is not None else None
        self._node = None
        if node is not None and node._redefine_handles:
            node._redefine_handles.pop(self._token, None)


class Wrapper(Parameterized):
    """Helper class to allow updating literal values easily."""

    object: t.Any = Parameter(allow_refs=False)


class GenWrapper(Parameterized):
    """Helper class to allow streaming from generator functions."""

    object: t.Any = Parameter(allow_refs=True)


class _HeldValue:
    """
    Box for a function assigned to a ``GenWrapper`` root that rx keeps as a
    value, so that the reference machinery does not call it.
    """

    __slots__ = ('value',)

    def __init__(self, value: t.Any):
        self.value = value


def _unbox_held(obj: t.Any) -> t.Any:
    return obj.value if isinstance(obj, _HeldValue) else obj


class Trigger(Parameterized):
    """Helper class to allow triggering an event under some condition."""

    name = String(default='trigger', constant=True)

    value = Event()

    def __init__(self, parameters=None, internal=False, **params):
        super().__init__(**params)
        self.internal = internal
        self.parameters = parameters

class _EqualityGate:
    """
    Track the last value passed to :meth:`changed` and report whether a new
    one is distinct from it, per ``is_equal``.

    Shared by every place in this module that needs to skip acting on a
    recomputed value that hasn't actually changed: :meth:`reactive_ops._watch`
    (its ``onlychanged`` dispatch to a terminal callback), ``rx._callback``
    (deduplicating IPython auto-display refreshes), and
    :meth:`reactive_ops.distinct`. The first call to :meth:`changed` always
    reports a change, since there is nothing yet to compare against.
    """

    _unset = object()

    def __init__(self, is_equal=Comparator.is_equal):
        self._is_equal = is_equal
        self.value = self._unset

    def changed(self, new) -> bool:
        """Record ``new``; return False if it compares equal to the previous value."""
        if self.value is not self._unset and self._is_equal(self.value, new):
            return False
        self.value = new
        return True


class Resolver(Parameterized):
    """Helper class to allow (recursively) resolving references."""

    object: t.Any = Parameter(allow_refs=True)

    recursive = Boolean(default=False)

    value: t.Any = Parameter()

    def __init__(self, **params):
        self._finalizers: list[weakref.finalize] = []
        super().__init__(**params)

    def _resolve_value(self, *events):
        nested = self.param.object.nested_refs
        refs = resolve_ref(self.object, nested, flat=False)
        value = resolve_value(self.object, nested)
        if self.recursive:
            seen = set(map(id, refs))
            while new_refs := [r for r in resolve_ref(value, nested, flat=False) if id(r) not in seen]:
                refs += new_refs
                seen.update(map(id, new_refs))
                value = resolve_value(value, nested)
            if events:
                self._update_refs(refs)
        self.value = value
        return refs

    @depends('object', watch=True, on_init=True)
    def _resolve_object(self):
        refs = self._resolve_value()
        self._update_refs(refs)

    def _update_refs(self, refs):
        """Weakly watch every ``Parameterized`` a resolved reference points to."""
        for finalizer in self._finalizers:
            finalizer()
        self._finalizers = []
        if refs:
            invalidator = _WeakInvalidator(self._resolve_value)
            invalidator._watchers = _watch_inputs(refs, invalidator, False, 0)
            self._finalizers.append(weakref.finalize(self, _remove_watchers, weakref.ref(invalidator)))


class NestedResolver(Resolver):

    object: t.Any = Parameter(allow_refs=True, nested_refs=True)


def _positional_layout(operation: dict) -> list[int | None]:
    """
    Return the ``args`` index behind each positional input key, ``None``
    standing for the value the operation is applied to.

    Keys follow the positions ``fn`` is called with, so that value is key 0,
    or key 1 for a reflected operator (``1 + x`` calls ``add(1, x)``).
    ``collect`` is applied to nothing, so its keys are plain ``args`` indices.
    """
    nargs = len(operation.get('args') or ())
    if operation['fn'] is _collect_marker:
        return list(range(nargs))
    if operation.get('reverse'):
        return [0, None, *range(1, nargs)]
    return [None, *range(nargs)]


def _source_key(operation: dict) -> int | None:
    """Return the positional key of the value the operation is applied to."""
    if operation['fn'] is _collect_marker:
        return None
    return 1 if operation.get('reverse') else 0


def _arg_key(operation: dict, index: int) -> int:
    """Return the positional key of ``operation['args'][index]``."""
    if operation['fn'] is _collect_marker or (operation.get('reverse') and index == 0):
        return index
    return index + 1


def _positional_names(operation: dict) -> dict[str, int]:
    """Map the parameter names of a pipe function's positional inputs to their keys."""
    names = operation.get('positional_names')
    if names is not None:
        return names
    names = {}
    if operation.get('named_inputs'):
        # Names don't need annotations, which may not resolve on 3.14+ (TYPE_CHECKING imports).
        sig_kwargs: dict[str, t.Any] = {}
        if sys.version_info >= (3, 14):
            import annotationlib
            sig_kwargs['annotation_format'] = annotationlib.Format.FORWARDREF
        params: t.Iterable[inspect.Parameter]
        try:
            params = inspect.signature(operation['fn'], **sig_kwargs).parameters.values()
        except Exception:
            # Names are optional, so any other signature failure leaves the inputs index-only.
            params = ()
        for key, param in zip(range(len(_positional_layout(operation))), params):
            if param.kind is param.VAR_POSITIONAL:
                break
            if param.kind is param.POSITIONAL_OR_KEYWORD:
                names[param.name] = key
    operation['positional_names'] = names
    return names


def _source_masked(operation: dict | None) -> bool:
    if not operation or not operation.get('overrides'):
        return False
    return _source_key(operation) in operation['overrides']


class InputOverrides(MutableMapping):
    """
    The mapping returned by :attr:`reactive_ops.overrides`.

    Keys address the inputs a node was wired with, by keyword name or by
    position in the call its operation makes, the value it is applied to
    included. A positional input of a function applied with ``.rx.pipe`` may
    also be addressed by its parameter name, but iteration yields only
    keyword names and indices. Values are either plain values or references
    the node follows. Deleting a key unmasks the input again.
    """

    def __init__(self, node: rx):
        self._node = node

    @property
    def _overrides(self) -> dict[t.Any, t.Any] | None:
        operation = self._node._operation
        return None if operation is None else operation.get('overrides')

    def _resolve_key(self, key: t.Any, aliases: bool = True) -> t.Any:
        operation = t.cast('dict', self._node._operation)
        nargs = len(_positional_layout(operation))
        kwargs = operation.get('kwargs') or {}
        if isinstance(key, str):
            if key in kwargs:
                return key
            if aliases and (index := _positional_names(operation).get(key)) is not None:
                return index
        elif isinstance(key, int) and not isinstance(key, bool):
            if -nargs <= key < nargs:
                return key + nargs if key < 0 else key
        else:
            raise TypeError(
                "Input overrides are addressed by keyword name or positional "
                f"index, not by {type(key).__name__!r}."
            )
        names = sorted(kwargs)
        inputs = []
        if nargs:
            pos_aliases = _positional_names(operation) if aliases else {}
            named = ", ".join(
                f"{name!r} is {index}" for name, index in pos_aliases.items() if name not in kwargs
            )
            inputs.append(f"positional indices 0-{nargs-1}" + (f" ({named})" if named else ""))
        if names:
            inputs.append("keywords " + ", ".join(repr(name) for name in names))
        raise KeyError(
            f"{key!r} is not an input of this node, which has "
            f"{' and '.join(inputs) if inputs else 'no inputs'}. Only an input "
            "the node was wired with can be overridden."
        )

    def _resolve_raw(self, key: t.Any) -> t.Any:
        operation = t.cast('dict', self._node._operation)
        if isinstance(key, str):
            return operation.get('kwargs', {})[key]
        index = _positional_layout(operation)[key]
        if index is None:
            # The edge a masked source drops is to `_prev` itself, even
            # where that is a mirror of the node that computes the value.
            return self._node._prev
        return operation.get('args', ())[index]

    def _relink(self, value: t.Any, siblings: tuple, method: str) -> None:
        readers = (self._node, *siblings)
        for target in _iter_rx(value):
            for reader in readers:
                getattr(target, method)(reader)

    def _unwatch(self, key: t.Any, siblings: tuple = ()):
        """Must run before ``overrides`` is mutated."""
        node = self._node
        operation = t.cast('dict', node._operation)
        overrides = operation.get('overrides') or {}
        current = overrides[key] if key in overrides else self._resolve_raw(key)
        self._relink(current, siblings, '_drop_reader')
        finalizers = node._finalizers
        for finalizer in (operation.get('override_watchers') or {}).pop(key, ()):
            finalizer()
            if finalizers is not None:
                try:
                    finalizers.remove(finalizer)
                except ValueError:
                    pass

    def __getitem__(self, key: t.Any) -> t.Any:
        key = self._resolve_key(key)
        overrides = self._overrides
        if not overrides or key not in overrides:
            raise KeyError(key)
        return overrides[key]

    def _refresh_bound_inputs(self):
        operation = t.cast('dict', self._node._operation)
        if operation['fn'] is _collect_marker:
            return
        overrides = operation['overrides']
        inputs = (arg for key, arg in _operation_values(operation) if key not in overrides)
        operation['bound_inputs'] = any(
            isinstance(dep, rx)
            for arg in chain(inputs, _iter_leaves(overrides)) if not isinstance(arg, rx)
            for dep in _dependency_inputs(arg)
        )

    def _set(self, key: t.Any, value: t.Any):
        """Mask a resolved ``key`` without invalidating the node."""
        _warn_bare_async_inputs(value)
        node = self._node
        operation = t.cast('dict', node._operation)
        overrides = operation.get('overrides')
        if overrides is None:
            overrides = operation['overrides'] = {}
        siblings = tuple(node._operation_siblings())
        if key not in overrides:
            # The masked value stops invalidating readers, but still contributes
            # to dependencies and must follow a redefinition before unmasking.
            for target in _iter_rx(self._resolve_raw(key)):
                for reader in (node, *siblings):
                    target._register_bind_reader(reader, key)
        self._unwatch(key, siblings)
        overrides[key] = value
        self._refresh_bound_inputs()
        self._relink(value, siblings, '_register_reader')
        refs = resolve_ref(value, recursive=True, flat=False)
        if refs:
            watchers = operation.setdefault('override_watchers', {})
            watchers[key] = node._watch_override(refs)

    def _check_unmask(self, key: t.Any):
        raw = self._resolve_raw(key)
        disposed = next((target for target in _iter_rx(raw) if target._disposed), None)
        if disposed is not None:
            raise RuntimeError(
                f"Cannot remove this override: the input it was masking, {disposed!r}, "
                "was disposed by .rx.dispose() while masked and can no longer be read. "
                "Dispose the overriding node instead of removing the override."
            )

    def _unset(self, key: t.Any):
        """Unmask a resolved, overridden ``key`` without invalidating the node."""
        raw = self._resolve_raw(key)
        siblings = tuple(self._node._operation_siblings())
        self._unwatch(key, siblings)
        del t.cast('dict', self._overrides)[key]
        self._refresh_bound_inputs()
        self._relink(raw, siblings, '_register_reader')
        for target in _iter_rx(raw):
            if target._bind_readers:
                for reader in (self._node, *siblings):
                    target._bind_readers.pop((id(reader), key), None)

    def __setitem__(self, key: t.Any, value: t.Any):
        self._set(self._resolve_key(key), value)
        self._node._invalidate_overrides()

    def __delitem__(self, key: t.Any):
        key = self._resolve_key(key)
        overrides = self._overrides
        if not overrides or key not in overrides:
            raise KeyError(key)
        self._check_unmask(key)
        self._unset(key)
        self._node._invalidate_overrides()

    def __iter__(self) -> Iterator[t.Any]:
        return iter(self._overrides or {})

    def __len__(self) -> int:
        return len(self._overrides or {})

    def __repr__(self) -> str:
        return f"overrides({(self._overrides or {})!r})"

    @property
    def args(self) -> InputOverridesView:
        """
        The positional overrides, as a mapping from positional index.

        Assigning a sequence (or a mapping from index) replaces every
        positional override at once, e.g. ``overrides.args = (1, 2)`` masks
        positions 0 and 1 and unmasks any other.
        """
        return InputOverridesView(self, positional=True)

    @args.setter
    def args(self, values: Sequence[t.Any] | Mapping[int, t.Any]):
        if isinstance(values, Mapping):
            items = dict(values)
        elif isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
            items = dict(enumerate(values))
        else:
            raise TypeError(
                "Positional overrides must be assigned a sequence or a mapping "
                f"from positional index, not {type(values).__name__!r}."
            )
        self._replace(InputOverridesView(self, positional=True), items)

    @property
    def kwargs(self) -> InputOverridesView:
        """
        The keyword overrides, as a mapping from keyword name.

        Assigning a mapping replaces every keyword override at once, e.g.
        ``overrides.kwargs = {}`` unmasks all keyword inputs.
        """
        return InputOverridesView(self, positional=False)

    @kwargs.setter
    def kwargs(self, values: Mapping[str, t.Any]):
        self._replace(InputOverridesView(self, positional=False), dict(values))

    def _replace(self, view: InputOverridesView, items: dict[t.Any, t.Any]):
        """Replace the overrides ``view`` covers, invalidating the node once."""
        for key in items:
            view._check_key(key)
        items = {self._resolve_key(key): value for key, value in items.items()}
        removed = [key for key in view if key not in items]
        # Validate everything before mutating so a bad key or a disposed
        # input cannot leave the overrides half replaced.
        for key in removed:
            self._check_unmask(key)
        for key in removed:
            self._unset(key)
        for key, value in items.items():
            self._set(key, value)
        if removed or items:
            self._node._invalidate_overrides()


class InputOverridesView(MutableMapping):
    """
    The positional (:attr:`InputOverrides.args`) or keyword
    (:attr:`InputOverrides.kwargs`) part of a node's overrides.

    Reads and writes go through to the overrides of the node.
    """

    def __init__(self, overrides: InputOverrides, positional: bool):
        self._parent = overrides
        self._positional = positional

    def _check_key(self, key: t.Any):
        if self._positional:
            if not isinstance(key, int) or isinstance(key, bool):
                raise TypeError(
                    "Positional overrides are addressed by positional index, "
                    f"not by {type(key).__name__!r}."
                )
        elif not isinstance(key, str):
            raise TypeError(
                "Keyword overrides are addressed by keyword name, not by "
                f"{type(key).__name__!r}."
            )
        else:
            operation = t.cast('dict', self._parent._node._operation)
            index = _positional_names(operation).get(key)
            if index is not None and key not in (operation.get('kwargs') or {}):
                raise KeyError(
                    f"{key!r} names positional input {index}; use "
                    f"overrides[{key!r}] or overrides.args[{index}]."
                )
            self._parent._resolve_key(key, aliases=False)

    def __getitem__(self, key: t.Any) -> t.Any:
        self._check_key(key)
        return self._parent[key]

    def __setitem__(self, key: t.Any, value: t.Any):
        self._check_key(key)
        self._parent[key] = value

    def __delitem__(self, key: t.Any):
        self._check_key(key)
        del self._parent[key]

    def __iter__(self) -> Iterator[t.Any]:
        positional = self._positional
        return iter([key for key in self._parent if isinstance(key, int) is positional])

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def __repr__(self) -> str:
        name = 'args' if self._positional else 'kwargs'
        return f"overrides.{name}({dict(self)!r})"


class reactive_ops:
    """
    The reactive operations namespace.

    Provides reactive versions of operations that cannot be made reactive through
    operator overloading. This includes operations such as ``.rx.and_`` and ``.rx.bool``.

    Calling this namespace (``()``) creates and returns a reactive expression, enabling
    dynamic updates and computation tracking.

    Returns
    -------
    rx
        A reactive expression representing the operation applied to the current value.

    References
    ----------
    For more details, see the user guide:
    https://param.holoviz.org/user_guide/Reactive_Expressions.html#special-methods-on-rx

    Examples
    --------
    Create a Parameterized instance and access its reactive operations property:

    >>> import param
    >>> class P(param.Parameterized):
    ...     a = param.Number()
    >>> p = P(a=1)

    Retrieve the current value reactively:

    >>> a_value = p.param.a.rx.value

    Create a reactive expression by calling the namespace:

    >>> rx_expression = p.param.a.rx()

    Use special methods from the reactive ops namespace for reactive operations:

    >>> condition = p.param.a.rx.and_(True)
    >>> piped = p.param.a.rx.pipe(lambda x: x * 2)

    List the parameters an expression is notified by, e.g. to find the
    parameters a widget or owner would need to set:

    >>> expr = p.param.a.rx() + 1
    >>> expr.rx.dependencies == (p.param.a,)
    True

    """

    def __init__(self, reactive):
        self._reactive = reactive

    def _as_rx(self):
        return self._reactive if isinstance(self._reactive, rx) else self()

    def __call__(self) -> 'rx':
        """Create a reactive expression."""
        rxi = self._reactive
        return rxi if isinstance(rxi, rx) else rx(rxi)

    @property
    def error(self):
        """Return the current :class:`ReactiveError` or exception, if any."""
        if isinstance(self._reactive, rx):
            try:
                value = self._reactive._resolve()
            except Exception as exc:
                return exc
            return value if isinstance(value, ReactiveError) else None
        return None

    @property
    def dependencies(self) -> tuple[Parameter, ...]:
        """
        The parameters the expression is notified by: ``resolve_ref(expr)``
        minus only the expression's own override channel, in the same
        order, recomputed when ``rx.redefine`` rewires the expression or
        anything upstream of it. Returns a tuple.

        Triggers of upstream nodes are not removed, so e.g. the right
        operand's override channel in ``a.rx() + b.rx()`` or the internal
        trigger of ``.rx.where`` (instead of its branch parameters) can
        appear. A parameter with ``allow_refs`` is reported itself, not the
        reference it currently holds. Setting ``rx.overrides`` does not
        replace the original entries.

        On a Parameter, bound function or other reference this reports
        ``resolve_ref`` of it without constructing an expression, so no
        user code runs and no watchers are installed; a bound function is
        resolved through the expressions it was bound with as they are now.

        .. versionadded:: 2.6.0
        """
        reactive = self._reactive
        if isinstance(reactive, rx):
            return tuple(reactive._params)
        return tuple(resolve_ref(reactive))

    def on_redefine(self, callback: Callable[['rx'], t.Any]) -> RedefineHandle:
        """
        Register ``callback(node)`` to run when the structure of this
        expression, or of anything upstream of it, changes (e.g. through a
        redefinition), not when a value changes. Inside a `param.batch()`
        it runs once, at the end of the batch.

        Bound methods are held weakly and dropped once their owner is
        collected; other callables are held strongly.

        Returns
        -------
        RedefineHandle
            Call ``handle.unregister()`` to remove the callback.

        .. versionadded:: 2.6.0
        """
        node = self._as_rx()
        if node._redefine_handles is None:
            node._redefine_handles = {}
        store = node._redefine_handles
        token = object()
        if inspect.ismethod(callback):
            store[token] = weakref.WeakMethod(callback, lambda _: store.pop(token, None))
        else:
            store[token] = lambda: callback
        return RedefineHandle(node, token)

    @property
    def label(self) -> str | None:
        """
        Get or set a human-readable label for this node.

        The label is inherited by nodes derived via `.rx.pipe` and operator
        overloads, and is reported back on a :class:`ReactiveError` this node
        (or a node derived from it) produces, via `ReactiveError.label`.

        .. versionadded:: 2.5.0
        """
        if isinstance(self._reactive, rx):
            return self._reactive._label
        return None

    @label.setter
    def label(self, value: str | None):
        if not isinstance(self._reactive, rx):
            raise AttributeError(
                "Cannot set a label on a reactive reference that is not an "
                "rx expression."
            )
        self._reactive._label = value

    def and_(self, other) -> 'rx':
        """
        Perform a logical AND operation with the given operand.

        This method computes a logical AND (``and``) operation between the current
        value of the reactive expression and the provided operand. The result is
        returned as a new reactive expression.

        Parameters
        ----------
        other : any
            The operand to combine with the current value using the AND operation.

        Returns
        -------
        rx
            A new reactive expression representing the result of the AND operation.

        Examples
        --------
        Create two reactive expressions and combine them using ``and_``:

        >>> import param
        >>> a = param.rx(True)
        >>> b = param.rx(False)
        >>> result = a.rx.and_(b)
        >>> result.rx.value
        False

        Combine a reactive expression with a static value:

        >>> result = a.rx.and_(True)
        >>> result.rx.value
        True
        """
        return self._as_rx()._apply_operator(lambda obj, other: obj and other, other)

    def bool(self) -> 'rx':
        """
        Evaluate the truthiness of the current object.

        This method computes the boolean value of the current reactive expression.
        The result is returned as a new reactive expression, allowing the truthiness
        of the object to be used in further reactive operations.

        Returns
        -------
        rx
            A new reactive expression representing the boolean value of the object.

        Examples
        --------
        Create a reactive expression and evaluate its truthiness:

        >>> import param
        >>> rx_value = param.rx(5)
        >>> rx_bool = rx_value.rx.bool()
        >>> rx_bool.rx.value
        True

        Evaluate the truthiness of an empty reactive expression:

        >>> rx_empty = param.rx([])
        >>> rx_bool = rx_empty.rx.bool()
        >>> rx_bool.rx.value
        False
        """
        return self._as_rx()._apply_operator(bool)

    def buffer(self, n) -> 'rx':
        """
        Collect the last ``n`` items emitted by the reactive expression.

        This method creates a new reactive expression that maintains a buffer of the
        most recent ``n`` items emitted by the current reactive expression. As new values
        are emitted, older values are discarded to keep the buffer size constant.

        Parameters
        ----------
        n : int
            The maximum number of items to retain in the buffer.

        Returns
        -------
        rx
            A new reactive expression containing the buffered items as a list.

        Examples
        --------
        Create a reactive expression and buffer the last 3 emitted items:

        >>> import param
        >>> rx_value = param.rx(1)
        >>> rx_buffer = rx_value.rx.buffer(3)
        >>> rx_buffer.rx.value
        [1]

        Emit new values and observe the buffered results:

        >>> rx_value.rx.value = 2
        >>> rx_value.rx.value = 3
        >>> rx_value.rx.value = 4
        >>> rx_buffer.rx.value
        [2, 3, 4]
        """
        items = []
        def push(new, n):
            items.append(new)
            while len(items) > n:
                items.pop(0)
            return items
        return self._as_rx()._apply_operator(push, n)

    def in_(self, other) -> 'rx':
        """
        Check if the current object is contained "in" the given operand.

        This method performs a containment check, equivalent to the ``in`` keyword in Python,
        but within a reactive expression. The result is returned as a new reactive expression.

        Parameters
        ----------
        other : any
            The collection or operand to check for containment.

        Returns
        -------
        rx
            A new reactive expression representing the result of the containment check.

        Examples
        --------
        Check if a reactive value is in a list:

        >>> import param
        >>> rx_value = param.rx(2)
        >>> rx_in = rx_value.rx.in_([1, 2, 3])
        >>> rx_in.rx.value
        True

        Check containment with a string:

        >>> rx_char = param.rx('a')
        >>> rx_in = rx_char.rx.in_('alphabet')
        >>> rx_in.rx.value
        True

        Update the reactive value and observe changes:

        >>> rx_char.rx.value = 'c'
        >>> rx_in.rx.value
        False
        """
        return self._as_rx()._apply_operator(operator.contains, other, reverse=True)

    def is_(self, other) -> 'rx':
        """
        Perform a logical "is" comparison with the given operand.

        This method checks if the current object is the same object (i.e., identical in
        memory) as the given operand. The result is returned as a new reactive expression.

        Parameters
        ----------
        other : any
            The operand to compare for object identity.

        Returns
        -------
        rx
            A new reactive expression representing the result of the "is" comparison.

        Examples
        --------
        Check if a reactive value refers to the same object:

        >>> import param
        >>> obj1 = object()
        >>> obj2 = object()
        >>> rx_obj = param.rx(obj1)
        >>> rx_is = rx_obj.rx.is_(obj1)
        >>> rx_is.rx.value
        True

        Compare with a different object:

        >>> rx_is = rx_obj.rx.is_(obj2)
        >>> rx_is.rx.value
        False

        Update the reactive value and re-check identity:

        >>> rx_obj.rx.value = obj2
        >>> rx_is.rx.value
        False
        """
        return self._as_rx()._apply_operator(operator.is_, other)

    def is_not(self, other) -> 'rx':
        """
        Perform a logical "is not" comparison with the given operand.

        This method checks if the current object is not the same object (i.e., not
        identical in memory) as the given operand. The result is returned as a new
        reactive expression.

        Parameters
        ----------
        other : any
            The operand to compare for non-identity.

        Returns
        -------
        rx
            A new reactive expression representing the result of the "is not" comparison.

        Examples
        --------
        Check if a reactive value is not the same object:

        >>> import param
        >>> obj1 = object()
        >>> obj2 = object()
        >>> rx_obj = param.rx(obj1)
        >>> rx_is_not = rx_obj.rx.is_not(obj2)
        >>> rx_is_not.rx.value
        True

        Compare with the same object:

        >>> rx_is_not = rx_obj.rx.is_not(obj1)
        >>> rx_is_not.rx.value
        False

        Update the reactive value and re-check non-identity:

        >>> rx_obj.rx.value = obj2
        >>> rx_is_not.rx.value
        True
        """
        return self._as_rx()._apply_operator(operator.is_not, other)

    def len(self) -> 'rx':
        """
        Return the length of the current object as a reactive expression.

        Since the ``__len__`` method cannot be overloaded reactively, this method
        provides a way to compute the length of the current reactive expression.
        The result is returned as a new reactive expression.

        Returns
        -------
        rx
            A new reactive expression representing the length of the object.

        Examples
        --------
        Compute the length of a reactive list:

        >>> import param
        >>> rx_list = param.rx([1, 2, 3])
        >>> rx_len = rx_list.rx.len()
        >>> rx_len.rx.value
        3

        Update the reactive list and observe the length update:

        >>> rx_list.rx.value = [1, 2, 3, 4, 5]
        >>> rx_len.rx.value
        5

        Compute the length of a reactive string:

        >>> rx_string = param.rx("Hello World")
        >>> rx_len = rx_string.rx.len()
        >>> rx_len.rx.value
        11
        """
        return self._as_rx()._apply_operator(len)

    def map(self, func, /, *args, **kwargs) -> 'rx':
        """
        Apply a function to each item in the reactive collection.

        This method applies a given function to every item in the current reactive
        collection and returns a new reactive expression containing the results.

        Parameters
        ----------
        func : callable
            The function to apply to each item in the collection.
        *args : iterable, optional
            Positional arguments to pass to the function.
        **kwargs : dict, optional
            Keyword arguments to pass to the function.

        Returns
        -------
        rx
            A new reactive expression containing the results of applying ``func``
            to each item.

        Raises
        ------
        TypeError
            If ``func`` is a generator or asynchronous generator function, which
            are not supported.

        Examples
        --------
        Apply a function to double each item in a reactive list:

        >>> import param
        >>> reactive_list = param.rx([1, 2, 3])
        >>> reactive_doubled = reactive_list.rx.map(lambda x: x * 2)
        >>> reactive_doubled.rx.value
        [2, 4, 6]

        Use positional arguments in the function:

        >>> reactive_offset = reactive_list.rx.map(lambda x, offset: x + offset, offset=10)
        >>> reactive_offset.rx.value
        [11, 12, 13]

        Use keyword arguments in the function:

        >>> reactive_power = reactive_list.rx.map(lambda x, power=1: x ** power, power=3)
        >>> reactive_power.rx.value
        [1, 8, 27]
        """
        if inspect.isasyncgenfunction(func) or inspect.isgeneratorfunction(func):
            raise TypeError(
                "Cannot map a generator function. Only regular function "
                "or coroutine functions are permitted."
            )
        if inspect.iscoroutinefunction(func):
            import asyncio
            async def apply_async(vs, *args, **kwargs):
                return list(await asyncio.gather(*(func(v, *args, **kwargs) for v in vs)))
            return self._as_rx()._apply_operator(apply_async, *args, **kwargs)
        else:
            def apply(vs, *args, **kwargs):
                return [func(v, *args, **kwargs) for v in vs]
            return self._as_rx()._apply_operator(apply, *args, **kwargs)

    @property
    def meta(self) -> dict[t.Any, t.Any]:
        """
        A per-node mapping of user metadata.

        Unlike the reactive expression itself, metadata is local to this exact
        node: it is not inherited by nodes derived from it (through operators,
        attribute access, method calls, ``.rx.pipe``, indexing, etc.), and it is
        not shared with mirrors created by branching (``expr[0]``, ``expr[1]``).
        Each node starts with its own empty mapping.

        Metadata takes no part in a node's identity or evaluation: mutating it
        does not dirty the node, notify watchers, or otherwise affect
        computation. It exists purely as a place for a library built on ``rx``
        to attach state to a specific node, such as a provenance record or a
        cache key.

        Returns
        -------
        dict
            The mutable metadata mapping for this node.

        Examples
        --------
        >>> import param
        >>> a = param.rx(1)
        >>> a.rx.meta['trace'] = 'created at step 1'
        >>> b = a + 1
        >>> 'trace' in b.rx.meta
        False
        """
        rxi = self._reactive
        if not isinstance(rxi, rx):
            raise AttributeError(
                "'.rx.meta' is only available on `rx` nodes, not on "
                f"the `.rx` namespace of a {type(rxi).__name__!r} object."
            )
        if rxi._meta is None:
            rxi._meta = {}
        return rxi._meta

    @property
    def generation(self) -> int:
        """
        The generation of this node's current value.

        Changes whenever the node takes a new value, even without running its
        operation, and not when the operation raises ``Skip``.

        Inside the node's own operation it is the generation the value being
        computed will have. Stamp it beside what the operation writes to
        ``.rx.meta``; a stamp that no longer matches means the metadata does
        not describe the current value. An operation that raises after writing
        produces a ``ReactiveError`` with a matching stamp, so also ignore
        metadata when the value is a ``ReactiveError``.

        >>> import param
        >>> def produce(v):
        ...     node = param.current_node()
        ...     node.rx.meta['trace'] = {'v': v, 'generation': node.rx.generation}
        ...     return v * 10
        >>> expr = param.rx(1).rx.pipe(produce)
        >>> expr.rx.value
        10
        >>> expr.rx.meta['trace']['generation'] == expr.rx.generation
        True

        A superseded asynchronous run may write a stamp that matches the
        generation of the run replacing it.

        Returns
        -------
        int
            The node's generation.
        """
        rxi = self._reactive
        if not isinstance(rxi, rx):
            raise AttributeError(
                "'.rx.generation' is only available on `rx` nodes, not on "
                f"the `.rx` namespace of a {type(rxi).__name__!r} object."
            )
        if _current_node.get() is rxi:
            return rxi._settle_count + 1
        return rxi._settle_count

    @property
    def overrides(self) -> InputOverrides:
        """
        A mutable mapping of overrides for the inputs of this node.

        Allows assigning values in the mapping addressed by keyword
        name or positional index. Setting one makes this node compute
        as if that input held the given value, leaving the input
        itself, and therefore its other consumers, untouched. Deleting
        the key unmasks the original input.

        >>> import param
        >>> fx = param.rx(2)
        >>> expr = param.rx(10).rx.pipe(lambda value, fx: value * fx, fx=fx)
        >>> expr.rx.overrides['fx'] = 1
        >>> expr.rx.value
        10
        >>> del expr.rx.overrides['fx']
        >>> expr.rx.value
        20

        An override may also be a reference, e.g. a ``Parameter``, an expression, a
        bound function, a widget, which the node then follows:

        >>> expr.rx.overrides['fx'] = param.rx(3)
        >>> expr.rx.value
        30

        Positional indices follow the call the operation makes, so they count
        the value it is applied to: in ``a.rx.pipe(f, b)`` index 0 is ``a`` and
        index 1 is ``b``, and in ``a * b`` index 0 is ``a``. A reflected operator
        swaps them, ``1 + a`` calls ``add(1, a)``, so ``a`` is index 1.

        >>> expr.rx.overrides[0] = 100
        >>> expr.rx.value
        300

        A positional input of a function applied with :meth:`pipe` may also
        be addressed by its parameter name, if the function's signature allows
        passing it by keyword; the override is still stored under its index.
        A keyword input of the same name takes precedence.

        ``.args`` and ``.kwargs`` give the positional and keyword overrides as
        separate mappings, and assigning to either replaces all of its
        overrides at once, invalidating the node a single time:

        >>> expr.rx.overrides.args = (5,)
        >>> expr.rx.overrides.kwargs = {}
        >>> expr.rx.value
        10

        The override stands in for the input and is resolved in its place, ahead
        of the guards the input would have faced, i.e. it even overrides input
        holding errors or undefined values. Any value masks the input, including
        ``None``, so an override that follows a reference keeps masking when that
        reference happens to hold ``None``.

        Overrides are node-local, like ``.rx.meta``: a derived node
        (``expr + 1``) has its own, empty mapping.

        Returns
        -------
        InputOverrides
            The mutable mapping of overridden inputs for this node.

        Raises
        ------
        AttributeError
            If the ``.rx`` namespace does not belong to an ``rx`` node, or if
            the node has no inputs because it is the input of an expression.
        """
        rxi = self._reactive
        if not isinstance(rxi, rx):
            raise AttributeError(
                "'.rx.overrides' is only available on `rx` nodes, not on "
                f"the `.rx` namespace of a {type(rxi).__name__!r} object."
            )
        if rxi._operation is None:
            raise AttributeError(
                "'.rx.overrides' is only available on a node that applies an "
                "operation to inputs. This node is the input of an expression; "
                "set its value with '.rx.value' instead."
            )
        return InputOverrides(rxi)

    def not_(self) -> 'rx':
        """
        Perform a logical NOT operation on the current reactive value.

        This method computes the logical negation (``not``) of the current reactive
        expression and returns the result as a new reactive expression.

        Returns
        -------
        rx
            A new reactive expression representing the result of the NOT operation.

        Examples
        --------
        Apply a logical NOT operation to a reactive boolean:

        >>> import param
        >>> rx_bool = param.rx(True)
        >>> rx_not = rx_bool.rx.not_()
        >>> rx_not.rx.value
        False

        Update the reactive value and observe the change:

        >>> rx_bool.rx.value = False
        >>> rx_not.rx.value
        True
        """
        return self._as_rx()._apply_operator(operator.not_)

    def or_(self, other)-> 'rx':
        """
        Perform a logical OR operation with the given operand.

        This method computes a logical OR (``or``) operation between the current
        reactive value and the provided operand. The result is returned as a new
        reactive expression.

        Parameters
        ----------
        other : any
            The operand to combine with the current value using the OR operation.

        Returns
        -------
        rx
            A new reactive expression representing the result of the OR operation.

        Examples
        --------
        Combine two reactive boolean values using OR:

        >>> import param
        >>> rx_bool1 = param.rx(False)
        >>> rx_bool2 = param.rx(True)
        >>> rx_or = rx_bool1.rx.or_(rx_bool2)
        >>> rx_or.rx.value
        True

        Combine a reactive value with a static boolean:

        >>> rx_or_static = rx_bool1.rx.or_(True)
        >>> rx_or_static.rx.value
        True

        Update the reactive value and observe the change:

        >>> rx_bool1.rx.value = True
        >>> rx_or.rx.value
        True
        """
        return self._as_rx()._apply_operator(lambda obj, other: obj or other, other)

    def pipe(self, func, /, *args, process_failures=False, **kwargs)-> 'rx':
        """
        Apply a chainable function to the current reactive value.

        This method allows applying a custom function to the current reactive
        expression. The result is returned as a new reactive expression, making
        it possible to create dynamic and chainable pipelines.

        Parameters
        ----------
        func : callable
            The function to apply to the current value.
        *args : iterable, optional
            Positional arguments to pass to the function.
        process_failures : bool, optional
            Whether ``func`` runs on inputs holding a :class:`ReactiveError`
            instead of passing the failure through. Defaults to False.
        **kwargs : dict, optional
            Keyword arguments to pass to the function.

        Returns
        -------
        rx
            A new reactive expression representing the result of applying
            ``func``. It is in "propagate" mode if this expression, or any
            ``rx`` argument, is.

        Examples
        --------
        Apply a custom function to transform a reactive value:

        >>> import param
        >>> rx_value = param.rx(10)
        >>> rx_result = rx_value.rx.pipe(lambda x: x * 2)
        >>> rx_result.rx.value
        20

        Use positional arguments with the function:

        >>> def add(x, y):
        ...     return x + y
        >>> rx_result = rx_value.rx.pipe(add, 5)
        >>> rx_result.rx.value
        15

        Use keyword arguments with the function:

        >>> def multiply(x, factor=1):
        ...     return x * factor
        >>> rx_result = rx_value.rx.pipe(multiply, factor=3)
        >>> rx_result.rx.value
        30
        """
        new = self._as_rx()._apply_operator(
            func, *args, process_failures=process_failures, **kwargs
        )
        # Only names of user-supplied functions are public override keys.
        t.cast('dict', new._operation)['named_inputs'] = True
        return new

    def redefine(self, new, *, dispose: builtins.bool = False) -> 'rx':
        """
        Redefine what this node computes as ``new``, rewiring the graph in place.

        The node keeps its identity, so everything reading it follows the new
        definition: expressions built from it, :meth:`watch` callbacks,
        ``Parameter(allow_refs=True)`` references and :func:`bind` consumers,
        none of which is rebuilt. Unlike :attr:`overrides`, the node is cut
        from its old inputs: their parameters are no longer watched and its
        operation and overrides are dropped. If the new value equals the
        previous one, only :meth:`on_redefine` listeners are notified.

        ``new`` may be an expression, any other reference (a ``Parameter``, a
        bound function, a widget) or a plain value. It may also be a plain
        Python function, lambda or method, called with a copy of the current
        definition detached from the node, that returns the new definition;
        this wraps the existing computation without creating a cycle.
        Functions returned by :func:`bind` or decorated with :func:`depends`
        are references, not transforms. Any other callable, such as a class,
        a builtin like ``operator.neg``, a ``functools.partial``, a
        ``ParameterizedFunction`` or an object defining ``__call__``, becomes
        the new value like any other object; to apply one as a transform,
        wrap it as ``lambda old: old.rx.pipe(f)``:

        >>> import param
        >>> a, b = param.rx(1), param.rx(10)
        >>> mid = a + 1
        >>> out = mid * 2
        >>> out.rx.value
        4
        >>> _ = mid.rx.redefine(b - 3)
        >>> out.rx.value
        14
        >>> _ = mid.rx.redefine(lambda old: old.rx.pipe(lambda v: v * 100))
        >>> out.rx.value
        1400

        A redefined root no longer wraps a value and cannot be set; update
        the sources of the new definition or call ``redefine`` again. Consumers outside param that
        watch the flattened :attr:`dependencies` should re-resolve them from
        :meth:`on_redefine`.

        Parameters
        ----------
        new : rx, reference, value or callable
            The new definition, or a plain Python function, lambda or
            method returning it from the detached current definition.
        dispose : bool, optional
            Whether to dispose of old inputs nothing else reads anymore, as
            :meth:`dispose` would, instead of leaving them to be collected.

        Returns
        -------
        rx
            This node, now computing ``new``.

        Raises
        ------
        ValueError
            If ``new`` reads from this node, which would create a cycle.

        .. versionadded:: 2.6.0
        """
        rxi = self._reactive
        if not isinstance(rxi, rx):
            raise AttributeError(
                "'.rx.redefine' is only available on `rx` nodes, not on "
                f"the `.rx` namespace of a {type(rxi).__name__!r} object."
            )
        rxi._redefine(new, dispose=dispose)
        return rxi

    def resolve(self, nested=True, recursive=False) -> 'rx':
        """
        Resolve references held by the reactive expression.

        This method resolves references within the reactive expression, replacing
        any references with their actual values. For example, if the expression
        contains a list of reactive parameters, this operation returns a list of
        their resolved values.

        Parameters
        ----------
        nested : bool, optional
            Whether to resolve references within nested objects such as tuples,
            lists, sets, and dictionaries. Default is True.
        recursive : bool, optional
            Whether to recursively resolve references. If a resolved reference
            itself contains further references, this option enables resolving
            them until no references remain. Default is False.

        Returns
        -------
        rx
            A new reactive expression containing the fully resolved values.

        Examples
        --------
        Resolve a simple reactive list of values:

        >>> import param
        >>> rx_list = param.rx([param.rx(1), param.rx(2), param.rx(3)])
        >>> resolved = rx_list.rx.resolve()
        >>> resolved.rx.value
        [1, 2, 3]

        Enable recursive resolution for deeper references:

        >>> rx_nested = param.rx({'key': param.rx([param.rx(10), param.rx(20)])})
        >>> resolved_nested = rx_nested.rx.resolve(recursive=True)
        >>> resolved_nested.rx.value
        {'key': [10, 20]}
        """
        resolver_type = NestedResolver if nested else Resolver
        resolver = resolver_type(object=self._reactive, recursive=recursive)
        return resolver.param.value.rx()

    @property
    def awaiting(self) -> builtins.bool:
        """
        Whether any asynchronous operation in this expression is still resolving.

        ``True`` from the moment an asynchronous operation is scheduled until it
        produces a value for the current inputs. While a node is awaiting,
        ``.rx.value`` keeps reporting the value it computed from the previous
        inputs (or :obj:`param.Undefined` if no value has been produced yet);
        ``awaiting`` is what lets you tell that value is stale and still
        resolving, as opposed to final or the result of a deliberate skip.

        The whole graph feeding the expression is considered, not just the node
        it is accessed on, so a synchronous operation downstream of an
        asynchronous one reports ``True`` while its input resolves.

        Reading this does not itself schedule anything, so an expression whose
        value has never been requested reports ``False`` until something asks
        for it.

        Both routes an asynchronous callable can take are tracked: one applied
        as an operation, e.g. passed to ``.rx.pipe``, and one passed to ``rx``
        as the object itself after declaring it a reference with
        ``param.bind``, which is held on a parameter and resolved by the
        reference machinery. A generator settles on each value it yields, so it
        reports ``True`` only until its next value arrives rather than until it
        is exhausted. Accessed on a parameter rather than an expression this is
        always ``False``.

        Returns
        -------
        bool
            ``True`` while an asynchronous operation has not yet produced a
            value for the current inputs, ``False`` otherwise.

        Examples
        --------
        Pipe through a coroutine function and observe the expression settle:

        >>> import asyncio, param
        >>> async def double(value):
        ...     await asyncio.sleep(0.1)
        ...     return value * 2
        >>> expr = param.rx(1).rx.pipe(double) + 1

        Requesting the value schedules the operation:

        >>> expr.rx.value is param.Undefined
        True
        >>> expr.rx.awaiting
        True

        Once the coroutine has resolved the expression reports a value again:

        >>> expr.rx.awaiting  # doctest: +SKIP
        False
        """
        reactive = self._reactive
        if not isinstance(reactive, rx):
            return False
        return any(node._settling for node in reactive._upstream())

    @property
    def stale(self) -> builtins.bool:
        """
        Whether the expression has not yet produced a value for its current inputs.

        ``True`` from the moment an input invalidates the expression until it
        recomputes, and before the first evaluation of an expression whose value
        has never been requested. An asynchronous operation stays stale after it
        has been scheduled, since scheduling is not the same as producing a
        value, so ``stale`` and not ``.rx.awaiting`` means the next request for
        the value recomputes it synchronously.

        Returns
        -------
        bool
            ``True`` while the current value does not reflect the current
            inputs, ``False`` otherwise.

        Examples
        --------
        An expression is stale until its value is requested, and again once an
        input changes:

        >>> import param
        >>> a = param.rx(1)
        >>> expr = a + 1
        >>> expr.rx.stale
        True
        >>> expr.rx.value
        2
        >>> expr.rx.stale
        False
        >>> a.rx.value = 2
        >>> expr.rx.stale
        True
        """
        reactive = self._reactive
        if not isinstance(reactive, rx):
            return False
        return any(
            node._dirty or node._obj_dirty or node._settling
            for node in reactive._upstream()
        )

    def upstream(self) -> Iterator['rx']:
        """
        Iterate over the ``rx`` nodes this expression derives its value from,
        directly or transitively, excluding itself. Pipeline edges count:
        ``.rx.pipe``/operator chaining, a branch (``expr[0]``), an ``rx``
        passed as an operation argument, and an ``rx`` reached through a
        ``Parameter(allow_refs=True)``. An input masked by ``.rx.overrides``,
        including the one chained from, is replaced by its override. A
        dependency reached only through ``bind()``, ``.rx.when``, or
        ``.rx.where`` is not included.

        Traversal order is unspecified and may change between calls as the
        pipeline is extended. Do not use ``in`` on the iterator to test
        membership: ``rx.__eq__`` builds a comparison expression rather than a
        bool, so ``x in upstream()`` is not a reliable membership test. Use
        ``x in set(upstream())`` instead.

        Returns
        -------
        Iterator[rx]
            Empty if the ``.rx`` namespace does not belong to an ``rx`` node.

        Examples
        --------
        >>> import param
        >>> a = param.rx(1)
        >>> b = a.rx.pipe(lambda x, y: x + y, y=param.rx(2))
        >>> a in set(b.rx.upstream())
        True
        """
        reactive = self._reactive
        if not isinstance(reactive, rx):
            return
        upstream = reactive._upstream()
        next(upstream, None)  # Skip itself.
        yield from map(_expose, upstream)

    def inputs(self) -> dict[int | str, 'rx']:
        """
        Return the ``rx`` nodes this node's operation is applied to.

        Keys match ``.rx.overrides``: keyword arguments by name, positional
        arguments by their position in the call, which includes the node this
        one was piped from. An input overridden by an ``rx`` node reports that
        node; one overridden by a plain value is left out. Not included:
        non-``rx`` arguments, ``rx`` nodes nested in a container, and the
        arguments of a ``bind()`` function.

        Inside an operation, ``param.current_node().rx.inputs()`` gives the
        nodes that fed it, e.g. to read their ``.rx.meta`` (see
        ``.rx.generation``).

        Returns
        -------
        dict[int | str, rx]
            A new dict on every call; empty for a node without an operation.

        Examples
        --------
        >>> import param
        >>> a, b = param.rx(1), param.rx(2)
        >>> expr = a.rx.pipe(lambda x, *, y: x + y, y=b)
        >>> expr.rx.inputs()[0] is a, expr.rx.inputs()['y'] is b
        (True, True)
        """
        reactive = self._reactive
        if not isinstance(reactive, rx):
            raise AttributeError(
                "'.rx.inputs()' is only available on `rx` nodes, not on "
                f"the `.rx` namespace of a {type(reactive).__name__!r} object."
            )
        operation = reactive._operation
        if not operation:
            return {}
        overrides = operation.get('overrides') or {}
        args = operation.get('args') or ()
        prev = reactive._prev
        source = None if prev is None else _unmirror(prev)
        candidates = [
            *(
                (key, source if index is None else args[index])
                for key, index in enumerate(_positional_layout(operation))
            ),
            *(operation.get('kwargs') or {}).items(),
        ]
        inputs: dict[int | str, rx] = {}
        for key, arg in candidates:
            if key in overrides:
                arg = overrides[key]
            if isinstance(arg, rx):
                inputs[key] = _expose(arg)
        return inputs

    def downstream(self) -> Iterator['rx']:
        """
        Iterate over the ``rx`` nodes that derive their value from this
        expression, directly or transitively, excluding itself. The reverse
        of :meth:`upstream`, but not a perfect mirror of its scope: a node
        that installed this expression as its ``.rx.overrides`` replacement
        is included, same as :meth:`upstream`, but a node that only reaches
        this one through ``bind()``, ``.rx.when``, ``.rx.where``, or a
        ``Parameter(allow_refs=True)`` is not. The owning ``Parameterized``
        keeps a ref'd expression alive on its own, so it is deliberately
        excluded from the reader bookkeeping this method (and
        :meth:`dispose`'s cascade) relies on.

        Readers are held weakly, so this reflects only what is currently
        alive, and traversal order is unspecified. As with :meth:`upstream`,
        use ``set(downstream())`` rather than ``in`` on the iterator directly.

        Returns
        -------
        Iterator[rx]
            Empty if the ``.rx`` namespace does not belong to an ``rx`` node,
            or if nothing currently reads from it.

        Examples
        --------
        >>> import param
        >>> a = param.rx(1)
        >>> b = a.rx.pipe(lambda x: x + 1)
        >>> b in set(a.rx.downstream())
        True
        """
        reactive = self._reactive
        if not isinstance(reactive, rx):
            return
        downstream = reactive._downstream()
        next(downstream, None)  # Skip itself.
        yield from map(_expose, downstream)

    def updating(self) -> 'rx':
        """
        Return a new expression that indicates whether the current expression is updating.

        This method creates a reactive expression that evaluates to ``True`` while the
        current expression is in the process of updating and ``False`` otherwise. This
        can be useful for tracking or reacting to the update state of an expression,
        such as displaying loading indicators or triggering conditional logic.

        Also tracks asynchronous operations feeding the expression (e.g. via
        ``.rx.pipe``) for the whole time ``.rx.awaiting`` is ``True``, not just the
        instant the operation is scheduled or finishes, including one reached only
        through an ``.rx.overrides`` replacement or a ``Parameter(allow_refs=True)``
        anywhere upstream - as a direct operation argument, inherited from ``_prev``,
        or nested in a ``bind()``/``@param.depends`` argument - even if the
        override/ref is set after this method was called.

        Returns
        -------
        ReactiveExpression
            A reactive expression that is ``True`` while the current expression is updating
            and ``False`` otherwise.

        Examples
        --------
        Create a reactive expression and track its update state:

        >>> import param
        >>> rx_value = param.rx(1)

        Create an updating tracker:

        >>> updating = rx_value.rx.updating()
        >>> updating.rx.value
        False

        Simulate an update and observe the change in the updating tracker:

        >>> rx_value.rx.value = 2
        >>> updating.rx.value  # Becomes True during the update process, then False.
        False
        """
        reactive = self._reactive
        # `WeakSet` comparisons can invoke `rx.__eq__`.
        tracked: weakref.WeakValueDictionary[int, 'rx'] = weakref.WeakValueDictionary()
        current: set[rx] = set()
        current_refs: dict[tuple[int, str], tuple[Parameterized, str]] = {}
        ref_callbacks: dict[tuple[int, str], Callable[[], None]] = {}
        settling: set[int | tuple[int, str]] = set()

        def mark_settling(node: 'rx') -> None:
            if node not in current:
                return
            if node._awaiting:
                settling.add(id(node))
            else:
                settling.discard(id(node))
            wrapper.param.update(object=bool(settling))

        def mark_ref_settling(key: tuple[int, str]) -> None:
            ref = current_refs.get(key)
            if ref is None:
                return
            owner, name = ref
            if owner.param._awaiting_ref(name):
                settling.add(key)
            else:
                settling.discard(key)
            wrapper.param.update(object=bool(settling))

        def subscribe(node: 'rx') -> None:
            node_id = id(node)
            if node_id in tracked:
                return
            tracked[node_id] = node
            node._watch_settle_change(mark_settling)
            node._watch_graph_change(rederive)

        def rederive() -> None:
            if isinstance(reactive, rx):
                nonlocal current, current_refs, settling
                new_current = set(reactive._upstream())
                for node in new_current:
                    subscribe(node)
                current = new_current
                new_refs = {
                    (id(owner), name): (owner, name)
                    for node in current for owner, name in node._settle_ref_params
                }
                for key in ref_callbacks.keys() - new_refs.keys():
                    del ref_callbacks[key]
                for key, (owner, name) in new_refs.items():
                    if key in ref_callbacks:
                        continue
                    callback = partial(mark_ref_settling, key)
                    ref_callbacks[key] = callback
                    _watch_async_ref_settle_change(owner, name, callback)
                current_refs = new_refs
                new_settling: set[int | tuple[int, str]] = {
                    id(node) for node in current if node._awaiting
                }
                new_settling.update(
                    key for key, (owner, name) in current_refs.items()
                    if owner.param._awaiting_ref(name)
                )
                settling = new_settling
                wrapper.param.update(object=bool(settling))

        wrapper = t.cast('Callable', Wrapper)(object=False)
        wrapper._rederive = rederive
        wrapper._mark_settling = mark_settling

        self._watch(lambda e: wrapper.param.update(object=True))
        self._watch(lambda e: wrapper.param.update(object=False))

        rederive()

        return wrapper.param.object.rx()

    def when(self, *dependencies, initial=Undefined) -> 'rx':
        """
        Create a reactive expression that updates only when specified dependencies change.

        This method creates a new reactive expression that emits the value of the
        current expression only when one of the provided dependencies changes. If
        all dependencies are of type :class:`param.Event` and an initial value is provided,
        the expression will not be evaluated until the first event is triggered.

        Parameters
        ----------
        dependencies : Parameter or reactive expression rx
            Dependencies that trigger an update in the reactive expression.
        initial : object, optional
            A placeholder value that is used until a dependency event is triggered.
            Defaults to ``Undefined``.

        Returns
        -------
        rx
            A reactive expression that updates when the specified dependencies change.

        Examples
        --------
        Use ``.when`` to control when a reactive expression updates:

        >>> import param
        >>> from param import rx
        >>> from time import sleep

        Define an expensive function:

        >>> def expensive_function(a, b):
        ...     print(f'multiplying {a=} and {b=}')
        ...     sleep(1)
        ...     return a * b

        Create reactive values:

        >>> a = rx(1)
        >>> b = rx(2)

        Define a state with an event parameter:

        >>> class State(param.Parameterized):
        ...     submit = param.Event()

        >>> state = State()

        Create a gated reactive expression that only updates when the ``submit`` event is triggered:

        >>> gated_expr = rx(expensive_function)(a, b).rx.when(state.param.submit, initial="Initial Value")
        >>> gated_expr.rx.value
        'Initial Value'

        Trigger the update by setting the `submit` event:

        >>> state.submit = True
        >>> gated_expr.rx.value
        multiplying a=1 and b=2
        2
        """
        deps = [p for d in dependencies for p in resolve_ref(d, flat=False)]
        use_initial = initial is not Undefined and all(isinstance(dep, Event) for dep in _expand_inputs(deps))

        def evaluate(*_):
            nonlocal use_initial
            if use_initial:
                use_initial = False
                return initial
            return self.value

        gated = rx(_bind_trigger(evaluate, deps))
        if use_initial:
            # Cache the placeholder now so the first event invalidates it even
            # when nobody has read the gated expression yet.
            gated._resolve()
        return gated

    def where(self, x, y) -> 'rx':
        """
        Return either ``x`` or ``y`` depending on the current state of the expression.

        This method implements a reactive version of a ternary conditional expression.
        It evaluates the current reactive expression as a condition and returns ``x``
        if the condition is ``True``, or ``y`` if the condition is ``False``.

        Parameters
        ----------
        x : object
            The value to return if the reactive condition evaluates to ``True``.
        y : object
            The value to return if the reactive condition evaluates to ``False``.

        Returns
        -------
        rx
            A reactive expression that evaluates to ``x`` or ``y`` based on the current
            state of the condition.

        Examples
        --------
        Use ``.where`` to implement a reactive conditional:

        >>> import param
        >>> rx_value = param.rx(True)
        >>> rx_result = rx_value.rx.where("Condition is True", "Condition is False")

        Check the result when the condition is ``True``:

        >>> rx_result.rx.value
        'Condition is True'

        Change the reactive condition and observe the updated result:

        >>> rx_value.rx.value = False
        >>> rx_result.rx.value
        'Condition is False'

        Combine ``.where`` with reactive expressions for dynamic updates:

        >>> rx_num = param.rx(10)
        >>> rx_condition = rx_num > 5
        >>> rx_result = rx_condition.rx.where("Above 5", "5 or below")
        >>> rx_result.rx.value
        'Above 5'

        Update the reactive value and see the conditional result change:

        >>> rx_num.rx.value = 3
        >>> rx_result.rx.value
        '5 or below'
        """
        _warn_bare_async_inputs(x, y)
        xrefs = resolve_ref(x, flat=False)
        yrefs = resolve_ref(y, flat=False)
        params = resolve_ref(self._reactive, flat=False)
        trigger = Trigger(parameters=params + xrefs + yrefs)
        if xrefs:
            def trigger_x(*args):
                if t.cast("bool", self.value):
                    trigger.param.trigger('value')
            watch_ref(x, trigger_x)
        if yrefs:
            def trigger_y(*args):
                if not t.cast("bool", self.value):
                    trigger.param.trigger('value')
            watch_ref(y, trigger_y)

        def ternary(condition, _):
            return _resolve_operand(x) if condition else _resolve_operand(y)
        return rx(bind(ternary, self._reactive, trigger.param.value))

    def distinct(self, fn=None) -> 'rx':
        """
        Return a new expression that skips a recompute that leaves the value unchanged.

        Every time the current expression recomputes, its new value is compared
        against the previous one; if they compare equal the new expression does
        not update, so its own readers neither see a new value nor recompute.
        Without ``.rx.distinct()`` an expression propagates on every upstream
        invalidation regardless of whether the recomputed value actually
        differs, which matters once a node's body is expensive.

        This is unrelated to the ``onlychanged`` already applied by
        :meth:`watch`: that only filters what a terminal callback is *told*,
        it does not stop an intermediate node from recomputing. ``.rx.distinct()``
        stops the propagation itself, so downstream nodes do not recompute either.

        Like the rest of the pipeline, this stays lazy and does no work up
        front. The very first recompute has nothing yet to compare against,
        so it always goes through.

        Parameters
        ----------
        fn : callable, optional
            A function of two arguments, ``(old, new)``, returning ``True``
            if they should be considered equal. Defaults to
            :meth:`param.parameterized.Comparator.is_equal`. An exception
            raised by ``fn`` propagates rather than being treated as "not
            equal".

        Returns
        -------
        rx
            A new reactive expression that updates only when its value
            actually changes.

        .. versionadded:: 2.5.0

        Examples
        --------
        Skip a downstream recompute when an intermediate value repeats:

        >>> import param
        >>> calls = []
        >>> trigger = param.rx(0)
        >>> parity = trigger.rx.pipe(lambda v: v % 2).rx.distinct()
        >>> _ = parity.rx.pipe(lambda v: calls.append(v)).rx.value
        >>> trigger.rx.value = 2  # same parity, distinct() skips the recompute
        >>> trigger.rx.value = 3  # parity flips, so this one does propagate
        >>> calls
        [0, 1]
        """
        is_equal = Comparator.is_equal if fn is None else fn
        gate = _EqualityGate(is_equal)

        def _distinct(new):
            if not gate.changed(new):
                raise Skip
            return new

        return self._as_rx()._apply_operator(_distinct)

    # Operations to get the output and set the input of an expression

    def set(self, value):
        """
        Set the input of the pipeline to a new value. Equivalent
        to ``.rx.value = value``.

        Parameters
        ----------
        value : object
            The value to set the pipeline input to.
        """
        self.value = value

    @property
    def value(self):
        """
        Get or set the current state of the reactive expression.

        When getting the value it evaluates the reactive expression, resolving all operations
        and dependencies to return the current value. The value reflects the
        latest state of the expression after applying all transformations or updates.

        Returns
        -------
        any
            The current value of the reactive expression, resolved based on the
            operations and dependencies in its pipeline.

        Examples
        --------
        Access the value of a basic reactive expression:

        >>> import param
        >>> rx_value = param.rx(10)
        >>> rx_value.rx.value
        10

        Update the reactive expression and retrieve the updated value:

        >>> rx_value.rx.value = 20
        >>> rx_value.rx.value
        20

        Evaluate a reactive pipeline:

        >>> rx_pipeline = rx_value.rx.pipe(lambda x: x * 2)
        >>> rx_pipeline.rx.value
        40
        """
        if isinstance(self._reactive, rx):
            return self._reactive._resolve()
        elif isinstance(self._reactive, Parameter):
            owner = self._reactive.owner
            name = self._reactive.name
            if owner is None or name is None:
                return None
            return getattr(owner, name)
        else:
            return self._reactive()

    @value.setter
    def value(self, new):
        """
        Get or set the current state of the reactive expression.

        When getting the value it evaluates the reactive expression, resolving all operations
        and dependencies to return the current value. The value reflects the
        latest state of the expression after applying all transformations or updates.

        Returns
        -------
        any
            The current value of the reactive expression, resolved based on the
            operations and dependencies in its pipeline.

        Examples
        --------
        Access the value of a basic reactive expression:

        >>> import param
        >>> rx_value = param.rx(10)
        >>> rx_value.rx.value
        10

        Update the reactive expression and retrieve the updated value:

        >>> rx_value.rx.value = 20
        >>> rx_value.rx.value
        20

        Evaluate a reactive pipeline:

        >>> rx_pipeline = rx_value.rx.pipe(lambda x: x * 2)
        >>> rx_pipeline.rx.value
        40
        """
        if isinstance(self._reactive, Parameter):
            raise AttributeError(
                "`Parameter.rx.value = value` is not supported. Cannot override "
                "parameter value."
            )
        elif not isinstance(self._reactive, rx):
            raise AttributeError(
                "`bind(...).rx.value = value` is not supported. Cannot override "
                "the output of a function."
            )
        elif self._reactive._root is not self._reactive:
            if self._reactive._was_redefined:
                raise AttributeError(
                    "This expression was redefined with `.rx.redefine`, so its "
                    "value cannot be set. Update the new definition's sources or "
                    "call `.rx.redefine(...)` again."
                )
            raise AttributeError(
                "The value of a derived expression cannot be set. Ensure you "
                "set the value on the root node wrapping a concrete value, e.g.:"
                "\n\n    a = rx(1)\n    b = a + 1\n    a.rx.value = 2\n\n "
                "is valid but you may not set `b.rx.value = 2`."
            )
        if self._reactive._wrapper is None:
            raise AttributeError(
                "Setting the value of a reactive expression is only "
                "supported if it wraps a concrete value. A reactive "
                "expression wrapping a Parameter or another dynamic "
                "reference cannot be updated."
            )
        _warn_bare_async_inputs(new)
        wrapper = self._reactive._wrapper
        value = _resolve_operand(new)
        if isinstance(wrapper, GenWrapper) and _held_as_value(transform_reference(value)):
            value = _HeldValue(value)
        wrapper.object = value

    def watch(self, fn=None, onlychanged=True, queued=False, precedence=0, process_failures=False):
        """
        Add a callback to observe changes in the reactive expression's output.

        This method allows you to attach a callable function (``fn``) that will be
        invoked whenever the output of the reactive expression changes. The callback
        can be either a regular or asynchronous function. If no callable is provided,
        the expression is eagerly evaluated whenever it updates.

        Parameters
        ----------
        fn : callable or coroutine function, optional
            The function to be called whenever the reactive expression changes.
            For function should accept a single argument, which is the new value
            of the reactive expression. If no function provided, the expression
            is simply evaluated eagerly.
        queued : bool, optional
            Defer callbacks triggered by writes to the same source until the
            current event has been handled.
        precedence : int, optional
            Lower values run first. Defaults to 0.
        process_failures : bool, optional
            If True, pass propagated ReactiveError values to the callback.
            Otherwise, skip the callback when the output is a ReactiveError.

        Returns
        -------
        list[param.parameterized.Watcher]
            The watcher(s) this call registered. Pass to :meth:`unwatch` to
            stop just this callback.

        Raises
        ------
        ValueError
            If ``precedence`` is negative, as negative precedences are reserved
            for internal watchers.

        Examples
        --------
        Attach a regular callback to print the updated value:

        >>> import param
        >>> rx_value = param.rx(10)
        >>> watcher = rx_value.rx.watch(lambda v: print(f"Updated value: {v}"))

        Update the reactive value to trigger the callback:

        >>> rx_value.rx.value = 20
        Updated value: 20

        Attach an asynchronous callback:

        >>> import asyncio
        >>> async def async_callback(value):
        ...     await asyncio.sleep(1)
        ...     print(f"Async updated value: {value}")
        >>> _ = rx_value.rx.watch(async_callback)

        Trigger the async callback:

        >>> rx_value.rx.value = 30
        Async updated value: 30  # Printed after a 1-second delay.
        """
        if precedence < 0:
            raise ValueError("User-defined watch callbacks must declare "
                             "a positive precedence. Negative precedences "
                             "are reserved for internal Watchers.")
        return self._watch(
            fn, onlychanged=onlychanged, queued=queued, precedence=precedence,
            process_failures=process_failures
        )

    def _watch(self, fn=None, onlychanged=True, queued=False, precedence=0, process_failures=False):
        gate = _EqualityGate() if onlychanged else None
        reactive = self._reactive
        # Like bind, pass a bound generator through without converting it to async.
        bound = hasattr(reactive, '__bound_function__')
        resolve = eval_function_with_deps if bound else resolve_value
        inputs = resolve_ref(reactive, flat=False) if bound else ()

        def notify(*events):
            from .parameterized import async_executor
            if inputs:
                _check_bind_events(inputs, events)
            elif isinstance(reactive, rx) and reactive._skip_watch():
                return
            value = resolve(reactive)
            if fn is None or (not process_failures and isinstance(value, ReactiveError)):
                return
            if gate is not None and not gate.changed(value):
                return
            if iscoroutinefunction(fn):
                async_executor(partial(fn, value))
            else:
                fn(value)

        if isinstance(reactive, rx):
            return [reactive._subscribe(notify, precedence=precedence, queued=queued)]
        return watch_ref(reactive, notify, precedence=precedence, queued=queued)

    def unwatch(self, watcher) -> None:
        """
        Undo a previous call to :meth:`watch`.

        Parameters
        ----------
        watcher : param.parameterized.Watcher or list[param.parameterized.Watcher]
            The value :meth:`watch` returned.

        Examples
        --------
        >>> import param
        >>> rx_value = param.rx(10)
        >>> watcher = rx_value.rx.watch(lambda v: print(f"Updated value: {v}"))
        >>> rx_value.rx.unwatch(watcher)
        >>> rx_value.rx.value = 20  # No longer prints anything.
        """
        watchers = watcher if isinstance(watcher, list) else [watcher]
        for w in watchers:
            w.remove()

    def dispose(self, cascade: builtins.bool = True) -> None:
        """
        Release the invalidation watchers this expression attached to its
        upstream ``Parameterized`` sources, instead of waiting for it to be
        garbage collected.

        Raises if the expression still has a reader, another node built
        from it or a live :meth:`watch` on it (call :meth:`unwatch` first),
        rather than leaving that reader looking at a value that has stopped
        updating. If this was the only reader of one of its inputs, that
        input is disposed too; one still read elsewhere is left alone.
        ``cascade=False`` disposes only this expression, never its inputs,
        though it stops reading them so they can be disposed next. Use it
        for a reader ``dispose()`` cannot see, e.g. a ``Parameter`` with
        ``allow_refs=True``, or a :func:`bind`/``pn.bind`` consumer. Either
        way, using a disposed expression afterwards (reading its value, or
        building a new one from it) raises rather than returning a stale
        value.

        Whether an input actually gets disposed can depend on
        ``gc.collect()`` having run first: branching (``b = a + 1``) clones
        the input into a hidden reader that sits in a reference cycle only
        the cyclic collector can break.

        A no-op if ``self`` does not wrap an ``rx`` expression, or if called
        more than once.

        Examples
        --------
        >>> import param
        >>> a = param.rx(1)
        >>> b = a + 1
        >>> b.rx.dispose()
        """
        if isinstance(self._reactive, rx):
            self._reactive._dispose(cascade=cascade)


def _first_reactive_error(args, kwargs):
    for a in args:
        if isinstance(a, ReactiveError):
            return a
    for v in kwargs.values():
        if isinstance(v, ReactiveError):
            return v
    return None


@t.overload
def bind(
    function: Callable[_P, Generator[_Y, t.Any, t.Any]], *args: t.Any,
    watch: bool = False, process_failures: bool = False, **kwargs: t.Any
) -> _BoundFunction[_P, Generator[_Y, t.Any, t.Any]]: ...


@t.overload
def bind(
    function: Callable[_P, AsyncGenerator[_Y, t.Any]], *args: t.Any,
    watch: bool = False, process_failures: bool = False, **kwargs: t.Any
) -> _BoundFunction[_P, AsyncGenerator[_Y, t.Any]]: ...


@t.overload
def bind(
    function: Callable[_P, Coroutine[t.Any, t.Any, _R]], *args: t.Any,
    watch: bool = False, process_failures: bool = False, **kwargs: t.Any
) -> _BoundFunction[_P, Coroutine[t.Any, t.Any, _R]]: ...


@t.overload
def bind(
    function: Callable[_P, _R], *args: t.Any,
    watch: bool = False, process_failures: bool = False, **kwargs: t.Any
) -> _BoundFunction[_P, _R]: ...


def bind(
    function: Callable[..., t.Any], *args: t.Any, watch: bool = False,
    process_failures: bool = False, **kwargs: t.Any
) -> Callable[..., t.Any]:
    """
    Bind constant values, parameters, bound functions or reactive expressions to a function.

    This function creates a wrapper around the given ``function``, binding some or
    all of its arguments to constant values, :class:`Parameter` objects, or
    reactive expressions. The resulting function automatically reflects updates
    to any bound parameters or reactive expressions, ensuring that its output
    remains up-to-date.

    Similar to :func:`functools.partial`, arguments can also be bound to constants,
    leaving a simple callable object. When ``watch=True``, the function is
    automatically evaluated whenever any bound parameter or reactive expression changes.

    Parameters
    ----------
    function : callable, generator, async generator, or coroutine
        The function or coroutine to bind constant, dynamic, or reactive arguments to.
        It can be:

        - A standard callable (e.g., a regular function).
        - A generator function (producing iterables).
        - An async generator function (producing asynchronous iterables).
        - A coroutine function (producing awaitables).
    *args : object, Parameter, bound function or reactive expression rx
        Positional arguments to bind to the function. These can be constants,
        `param.Parameter` objects, bound functions or reactive expressions.
    watch : bool, optional
        If `True`, the function is automatically evaluated whenever a bound
        parameter or reactive expression changes. Defaults to `False`.
    process_failures : bool, optional
        If `False` (the default), a bound argument that resolves to a
        `ReactiveError` short-circuits the call: `function` is not invoked
        and the `ReactiveError` is returned (or yielded) unchanged. If
        `True`, the `ReactiveError` is passed to `function` like any other
        value. Defaults to `False`.

        .. versionadded:: 2.5.0
    **kwargs : object, Parameter, bound function or reactive expression rx
        Keyword arguments to bind to the function. These can also be constants,
        `param.Parameter` objects, bound functions or reactive expressions.

    Returns
    -------
    callable, generator, async generator, or coroutine
        A new function with the bound arguments, annotated with all dependencies.
        The function reflects changes to bound parameters or reactive expressions.

    Notes
    -----
    `process_failures` is consumed by `bind` itself, so a `function` that
    expects its own keyword argument literally named `process_failures` will
    no longer have it forwarded from `**kwargs`; rename that argument on
    `function` to avoid the collision.

    Examples
    --------
    Bind parameters to a function:

    >>> import param
    >>> class Example(param.Parameterized):
    ...     a = param.Number(1)
    ...     b = param.Number(2)
    >>> example = Example()
    >>> def add(a, b):
    ...     return a + b
    >>> bound_add = param.bind(add, example.param.a, example.param.b)
    >>> bound_add()
    3

    Update a parameter and observe the updated result:

    >>> example.a = 5
    >>> bound_add()
    7

    Automatically evaluate the function when bound arguments change:

    >>> bound_watch = param.bind(print, example.param.a, example.param.b, watch=True)
    >>> example.a = 1  # Triggers automatic evaluation
    1 2
    """
    dependencies = {}

    # If the wrapped function has a dependency add it
    fn_dep = transform_reference(function)
    if isinstance(fn_dep, Parameter) or hasattr(fn_dep, '_dinfo'):
        dependencies['__fn'] = fn_dep

    # Keep rx inputs for value resolution. _depends_impl transforms them
    # into references for dependency tracking.
    bound_args = []
    for i, arg in enumerate(args):
        if not isinstance(arg, rx):
            arg = transform_reference(arg)
        bound_args.append(arg)
        if isinstance(arg, (Parameter, rx)) or hasattr(arg, '_dinfo'):
            dependencies[f'__arg{i}'] = arg
    args = tuple(bound_args)
    for kw, arg in kwargs.items():
        if not isinstance(arg, rx):
            kwargs[kw] = arg = transform_reference(arg)
        if isinstance(arg, Parameter):
            dependencies[kw] = arg
        elif isinstance(arg, rx) or hasattr(arg, '_dinfo'):
            dependencies[f'__kwarg_{kw}'] = arg

    def combine_arguments(wargs, wkwargs, asynchronous=False):
        combined_args = [_resolve_bound_arg(arg) for arg in args]
        combined_args.extend(wargs)
        combined_kwargs = {kw: _resolve_bound_arg(arg) for kw, arg in kwargs.items()}
        for kw, arg in wkwargs.items():
            if asynchronous:
                if kw.startswith('__arg'):
                    index = kw[5:]
                    if index.isdigit():
                        combined_args[int(index)] = arg
                elif kw.startswith('__kwarg'):
                    substring = kw[8:]
                    if substring in combined_kwargs:
                        combined_kwargs[substring] = arg
                continue
            elif kw.startswith('__arg') or kw.startswith('__kwarg') or kw.startswith('__fn'):
                continue
            combined_kwargs[kw] = arg
        return combined_args, combined_kwargs

    def eval_fn():
        if callable(function):
            fn = function
        else:
            p = transform_reference(function)
            if isinstance(p, Parameter):
                if p.owner is None or p.name is None:
                    raise ValueError("Referenced Parameter is unbound.")
                fn = getattr(p.owner, p.name)
            else:
                fn = eval_function_with_deps(p)
        return fn

    wrapped: Callable[..., t.Any]
    if inspect.isgeneratorfunction(function):
        def wrapped_gen(*wargs, **wkwargs):
            combined_args, combined_kwargs = combine_arguments(
                wargs, wkwargs, asynchronous=True
            )
            if not process_failures:
                err = _first_reactive_error(combined_args, combined_kwargs)
                if err is not None:
                    yield err
                    return
            evaled: Iterable[t.Any] = eval_fn()(*combined_args, **combined_kwargs)
            for val in evaled:
                yield val
        wrapped = wrapped_gen
    elif inspect.isasyncgenfunction(function):
        async def wrapped_async_gen(*wargs, **wkwargs):
            combined_args, combined_kwargs = combine_arguments(
                wargs, wkwargs, asynchronous=True
            )
            if not process_failures:
                err = _first_reactive_error(combined_args, combined_kwargs)
                if err is not None:
                    yield err
                    return
            evaled: t.Any = eval_fn()(*combined_args, **combined_kwargs)
            async for val in evaled:
                yield val
        wrapped = wrapped_async_gen
    elif iscoroutinefunction(function):
        async def wrapped_coro(*wargs, **wkwargs):
            combined_args, combined_kwargs = combine_arguments(
                wargs, wkwargs, asynchronous=True
            )
            if not process_failures:
                err = _first_reactive_error(combined_args, combined_kwargs)
                if err is not None:
                    return err
            evaled: t.Any = eval_fn()(*combined_args, **combined_kwargs)
            return await evaled
        wrapped = wrapped_coro
    else:
        def wrapped_sync(*wargs, **wkwargs):
            combined_args, combined_kwargs = combine_arguments(wargs, wkwargs)
            if not process_failures:
                err = _first_reactive_error(combined_args, combined_kwargs)
                if err is not None:
                    return err
            return eval_fn()(*combined_args, **combined_kwargs)
        wrapped = wrapped_sync
    t.cast('t.Any', wrapped).__bound_function__ = function
    wrapper_fn = _depends_impl(wrapped, watch=watch, **dependencies)
    t.cast('t.Any', wrapped)._dinfo = wrapper_fn._dinfo
    t.cast('t.Any', wrapped)._watchers = wrapper_fn._watchers
    t.cast('t.Any', wrapped).rx = reactive_ops(wrapped)
    _reactive_display_objs.add(wrapped)
    for name, accessor in _display_accessors.items():
        setattr(wrapped, name, t.cast('Callable', accessor)(wrapped))
    return wrapped


def _check_bind_events(inputs, events):
    """Skip a watched call only if every input that woke it skipped."""
    skipped = set()
    for dep in inputs:
        if isinstance(dep, rx):
            if dep._skip_watch():
                skipped.add(id(dep))
                continue
            dep._resolve_as_input()
            if _settle_state(dep)[1]:
                skipped.add(id(dep))
    if not skipped:
        return
    # Reference relays report the node itself, whereas watch_ref passes
    # source events. Expand only when a skipped input has a live sibling.
    for dep in inputs:
        if isinstance(dep, rx):
            if id(dep) in skipped:
                continue
            if any(e.obj is dep for e in events):
                return
            sources = _bind_event_sources(dep)
        else:
            sources = (dep,)
        if any(e.obj is p.owner and e.name == p.name for p in sources for e in events):
            return
    raise Skip


def _bind_event_sources(dep):
    # The static params include masked sources and omit active overrides.
    seen = set()
    stack = [dep]
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if node._override_channel is not None:
            yield node._override_channel.param.value
        if node._trigger is not None:
            yield node._trigger.param.value
        for source in node._active_inputs():
            if isinstance(source, rx):
                stack.append(source)
            else:
                yield source


def _resolve_dependency(dep):
    # depends stores the transformed reference, not the original rx argument.
    info = getattr(dep, '_dinfo', None)
    if isinstance(info, _LiveDependencyInfo) and isinstance(info.refs, _RxRefs):
        return info.refs.raw['__node']._resolve_as_input()
    return resolve_value(dep)


def _resolve_bound_arg(arg):
    if isinstance(arg, rx):
        return arg._resolve_as_input()
    if hasattr(arg, '_dinfo'):
        return eval_function_with_deps(arg)
    if isinstance(arg, Parameter) and arg.owner is not None and arg.name is not None:
        return getattr(arg.owner, arg.name)
    return arg


def _bind_trigger(fn, inputs):
    # These inputs only wake the callback. Reading their values here would
    # eagerly evaluate a gate or let a skipped input suppress the callback.
    trigger = _depends_impl(bind(fn), **{f'__arg{i}': dep for i, dep in enumerate(inputs)})
    t.cast('t.Any', trigger)._trigger_only = True
    return trigger


def _remove_watchers(invalidator_ref: weakref.ref[_WeakInvalidator]) -> None:
    # A finalizer must not hold its target alive via a watcher and its owner.
    invalidator = invalidator_ref()
    if invalidator is not None:
        for watcher in invalidator._watchers:
            watcher.remove()


async def _close_stale(obj):
    """
    Discard an awaitable or async generator whose result is no longer needed.

    Closing a coroutine that was never awaited also suppresses the warning
    Python emits when it is garbage collected.
    """
    try:
        if inspect.isasyncgen(obj):
            await obj.aclose()
        elif inspect.iscoroutine(obj):
            obj.close()
    except (StopAsyncIteration, GeneratorExit):
        pass
    except Exception:
        logger.debug(
            "Ignoring close error for stale reactive task.",
            exc_info=True,
        )


def _collect_marker(*args, **kwargs):
    """Serve as a placeholder `fn` for a `collect` operation; `_eval_collect` never calls it."""
    raise NotImplementedError


def _channel_event(channel):
    """Event delivered to the consumers of an rx node through its override channel."""
    return _ParameterEvent('value', 'value', channel, type(channel), False, True, None)


def _safe_is_equal(a, b):
    """
    Like `Comparator.is_equal`, but never lets a value's own `==` (e.g. a
    numpy array's, which is elementwise and not a bool) raise or produce a
    non-bool result; either case is treated as "not equal" so it doesn't
    wrongly skip publishing a genuinely changed slot.
    """
    if a is b:
        return True
    try:
        return bool(Comparator.is_equal(a, b))
    except Exception:
        return False


Collected = namedtuple('Collected', ['args', 'kwargs'])


def collect(*args, error_mode='raise', **kwargs) -> 'rx':
    """
    Combine several inputs into a :class:`Collected` namedtuple of
    whichever have settled, without waiting for the slowest one.

    ``args``/``kwargs`` fields hold each positional/keyword input's latest
    value, and can be piped further, e.g. ``collect(a, b).args.rx.pipe(sum)``.
    A slot keeps its last value while its input is unsettled again, or
    holds ``Undefined`` if it has never settled; a downstream function fed
    an unsettled slot should account for that, e.g. by checking
    ``.rx.awaiting`` first.

    Parameters
    ----------
    *args, **kwargs : any
        The inputs to collect, typically ``rx`` expressions. A
        non-reactive value is included immediately. ``error_mode`` is
        reserved and can't be one of the collected keyword inputs.
    error_mode : {"raise", "propagate"}, default "raise"
        With "propagate", a failing input resolves to a
        :class:`ReactiveError` in its slot instead of failing every other
        slot too. With "raise" (the default), a failing input fails the
        whole node.

    Returns
    -------
    rx
        A reactive :class:`Collected` namedtuple of the inputs' latest
        values.

    Examples
    --------
    >>> import param
    >>> a, b = param.rx(1), param.rx(2)
    >>> collected = param.reactive.collect(a, b)
    >>> collected.rx.value
    Collected(args=(1, 2), kwargs=mappingproxy({}))
    >>> collected.args.rx.pipe(sum).rx.value
    3
    """
    _warn_bare_async_inputs(*args, *kwargs.values())
    operation = {
        'fn': _collect_marker,
        'args': args,
        'kwargs': kwargs,
    }
    return rx(None, operation=operation, _current=Undefined, error_mode=error_mode)


# When we only support python >= 3.11 we should exchange 'rx' with Self type annotation below.
# See https://peps.python.org/pep-0673/

_current_node: contextvars.ContextVar[rx | None] = contextvars.ContextVar(
    '_current_node', default=None
)


def current_node() -> rx | None:
    """
    Return the node currently being resolved, or ``None``.

    Set only while a node's own operation function is actually running, using
    a ``contextvars.ContextVar``, so concurrent async nodes on the same event
    loop each see their own node. Not set while an operation's arguments are
    being resolved, nor while watchers are notified of a new value, so it
    never leaks into an unrelated function's execution.

    Only meaningful when called from inside the body of a function passed
    to an operation (``.rx.pipe``, ``bind``, an arithmetic operator, etc.)
    while that operation is being evaluated for a specific node. Lets a
    body attach data to ``.rx.meta`` on the exact node its computation
    belongs to, without that node being passed to it as an argument:

    >>> def kernel(price, fx):
    ...     node = param.current_node()
    ...     if node is not None:
    ...         node.rx.meta['trace'] = {'fx_used': fx}
    ...     return price * fx

    ``node.rx.inputs()`` gives the nodes that fed the operation.

    Returns ``None`` outside of any operation body (including in plain user
    code, tests, or a REPL), so callers should guard rather than chain
    straight through to ``.rx.meta``.

    Returns
    -------
    rx | None
        The node being resolved, or ``None`` if called outside of an
        operation's evaluation.
    """
    node = _current_node.get()
    return None if node is None else _expose(node)


def _expose(node):
    """Mark ``node`` as reachable by user code, so disposing a reader leaves it alone."""
    node._hidden = False
    return node


_PREV_GENERATION = object()


def _untracked_reference(value) -> bool:
    """Whether settle counts cannot prove this reference unchanged."""
    value = transform_reference(value)
    if isinstance(value, rx):
        return False
    if isinstance(value, (list, tuple, dict, slice)):
        return any(_iter_rx(value)) or bool(resolve_ref(value, recursive=True))
    if hasattr(value, '_dinfo'):
        return True
    if _is_async_fn(value):
        return not _held_as_value(value)
    return isinstance(value, Parameter) and value.name is not None


def _unmirror(node):
    """Return the node a copied clone mirrors, which computes its value."""
    while node._shared is not None and node._method is node._shared._method is None:
        node = node._shared
    return node


# Bumped whenever a node's `_awaiting` flips or a node gains or loses a reader,
# since either can change the answer `_upstream_awaiting` memoises for every
# node downstream. `next()` on a count does not lose concurrent bumps the way
# `+= 1` can; this relies on the GIL or on CPython's per-object locking.
_awaiting_counter = count(1)
_awaiting_epoch = [0]


def _bump_awaiting_epoch() -> None:
    _awaiting_epoch[0] = next(_awaiting_counter)


# Nodes with an asynchronous resolution in flight, by id: rx overloads ``==``,
# so a WeakSet cannot hold them. While it is empty nothing can be awaiting.
_awaiting_nodes: dict[int, weakref.ref] = {}


def _track_awaiting(node, awaiting: bool) -> None:
    key = id(node)
    if awaiting:
        def forget(_: weakref.ref) -> None:
            _awaiting_nodes.pop(key, None)
        _awaiting_nodes[key] = weakref.ref(node, forget)
    else:
        _awaiting_nodes.pop(key, None)


def _upstream_awaiting(node):
    """
    Whether ``node`` or anything it derives from awaits an async operation.

    A sync node downstream of an in-flight async node still reports its
    last value, so readers must look past it to avoid computing with it.
    Async refs are not considered: they write their value before they
    settle, so the update that delivers the value would be skipped.
    The walk stops at ``collect`` nodes, which report partial results
    while their inputs are still pending.

    The answer is memoised until a node's awaiting state, readers or refs
    change. Mutating a list or dict passed as an operation argument in place
    to add an ``rx`` is not tracked.
    """
    if not _awaiting_nodes:
        return False
    epoch = (_awaiting_epoch[0], _ref_epoch[0])
    node = _unmirror(node)
    cached = node._upstream_awaiting_cache
    if cached is not None and cached[0] == epoch:
        return cached[1]
    # Iterative post-order, memoising every node visited, so one resolve pass
    # costs O(graph) in total instead of a walk per node. Only final answers
    # are written to the shared cache, so another thread, or a walk that
    # raises midway, never sees one that is still pending.
    final: dict[int, bool] = {}
    pending: set[int] = set()
    stack: list[tuple[rx, list[rx] | None]] = [(node, None)]

    def answer(inp):
        result = final.get(id(inp))
        if result is not None:
            return result
        cached = inp._upstream_awaiting_cache
        if cached is not None and cached[0] == epoch:
            return cached[1]
        # Only reachable on a cycle, which param cannot build.
        return False

    while stack:
        current, inputs = stack.pop()
        key = id(current)
        if inputs is None:
            if key in final or key in pending:
                continue
            cached = current._upstream_awaiting_cache
            if cached is not None and cached[0] == epoch:
                continue
            operation = current._operation
            if current._awaiting:
                result = True
            elif operation is not None and operation['fn'] is _collect_marker:
                result = False
            else:
                inputs = [*current._direct_inputs(), *current._ref_inputs()]
                pending.add(key)
                stack.append((current, inputs))
                for inp in inputs:
                    if id(inp) not in final and id(inp) not in pending:
                        stack.append((inp, None))
                continue
        else:
            pending.discard(key)
            result = any(answer(inp) for inp in inputs)
        final[key] = result
        current._upstream_awaiting_cache = (epoch, result)
    return answer(node)


def _settle_state(node):
    """Use the shared source before its clone resolves independently."""
    source = _unmirror(node)
    if source is not node and not (node._dirty or node._obj_dirty):
        # A clean clone holds the value it adopted; the source may already
        # have settled again before the clone is told it is stale.
        return node._adopted_settle_count, node._skipped
    return source._settle_count, source._skipped


class rx:
    """
    A class for creating reactive expressions by wrapping objects.

    The ``rx`` class allows you to wrap objects and operate on them interactively,
    recording any operations applied. These recorded operations form a pipeline
    that can be replayed dynamically when an operand changes. This makes ``rx``
    particularly useful for building reactive workflows, such as real-time data
    processing or dynamic user interfaces.

    Parameters
    ----------
    obj : any
        The object to wrap, such as a number, string, list, or any supported
        data structure.
    lazy : bool, optional
        Whether the expression defers evaluation until its value is read or
        watched. A non-lazy expression evaluates a derived node when a further
        operation is chained onto it, so mistakes surface while the pipeline
        is being built. Derived expressions inherit the setting. Defaults to
        ``param.reactive.lazy_default``, which is ``False``.
    error_mode : {"raise", "propagate"}, default "raise"
        Whether exceptions raised while evaluating the expression should be
        re-raised or represented as :class:`ReactiveError` values. A derived
        expression is in "propagate" mode if the expression it is derived
        from, or any ``rx`` argument of its operation, is.
    process_failures : bool, default False
        When ``obj`` is a function, whether calling the expression runs the
        function on arguments holding a :class:`ReactiveError` instead of
        passing the failure through, like ``.rx.pipe(..., process_failures=True)``.
        Not inherited by derived expressions.

        .. versionadded:: 2.5.0
    label : str, optional
        An optional human-readable label for this node. Read back via
        ``expr.rx.error.label`` on a `ReactiveError` this node (or a node
        derived from it while inheriting the label) produced. `None` if
        never set. Can also be read and set after construction via
        ``expr.rx.label``.

        .. versionadded:: 2.5.0

    References
    ----------
    For more details, see the user guide:
    https://param.holoviz.org/user_guide/Reactive_Expressions.html

    Examples
    --------
    Instantiate :class:`rx` from an object:

    >>> from param import rx
    >>> reactive_float = rx(3.14)

    Perform operations on the reactive object:

    >>> reactive_result = reactive_float * 2
    >>> reactive_result.value
    6.28

    Update the original value and see the updated result:

    >>> reactive_float.value = 1
    >>> reactive_result.rx.value
    2

    Create a reactive list and compute its length reactively:

    >>> reactive_list = rx([1, 2, 3])
    >>> reactive_length = reactive_list.rx.len()
    >>> reactive_length.rx.value
    3
    """

    _accessors: dict[str, tuple[Callable[[t.Any], t.Any], Callable[[t.Any], bool] | None, bool]] = {}

    _display_options: tuple[str, ...] = ()

    _display_handlers: dict[type, tuple[t.Any, dict[str, t.Any]]] = {}

    _method_handlers: dict[str, Callable] = {}

    # Declared on the class so a node using none of this allocates nothing.
    _override_channel: Trigger | None = None

    _readers: list[weakref.ref] | None = None

    # A bind reads the value but does not own the input: these edges carry
    # invalidation only, not public graph traversal or disposal cascades.
    _bind_readers: weakref.WeakValueDictionary[tuple[int, t.Any], t.Any] | None = None

    _params_cache: list[Parameter] | None = None

    _adopted_settle_count: int = 0
    _bound_counts: dict[Self, int] | None = None
    _bound_param_changed = False

    _ref_binding: Callable[..., t.Any] | None = None

    # Weak refs to targets notified when this node schedules async work.
    _settle_watchers: set[weakref.ref] | None = None

    _graph_watchers: set[weakref.ref] | None = None
    _redefine_handles: dict[object, Callable[[], t.Any]] | None = None
    _redefined: bool = False
    _was_redefined: bool = False

    # This node's own invalidation watchers, run early by `_dispose()`.
    _finalizers: list[weakref.finalize] | None = None

    # Only paths to active subscriptions need to retain their readers.
    _subscribers: dict[int, Self | _RxWatcher] | None = None
    _source_invalidators: list[_WeakInvalidator] | None = None

    _disposed: bool = False

    # Set on the intermediate node an operator builds from its input, which
    # only the operator's result reads, so disposing that result releases it.
    # Cleared once public introspection hands the node out (``_expose``),
    # since a caller may then hold it and it is no longer private.
    _hidden: bool = False

    # `__eq__` builds an expression, not a bool, so it can't disagree with a
    # hash; restored explicitly so a node can be a `dict` key or `set` member.
    __hash__ = object.__hash__

    @classmethod
    def register_accessor(
        cls, name: str, accessor: Callable[[t.Any], t.Any],
        predicate: Callable[[t.Any], bool] | None = None,
        memoize: bool = True
    ):
        """
        Register an accessor that extends ``rx`` with custom behavior.

        Accessors are instantiated lazily the first time it is accessed on a given
        node. If a ``predicate`` is provided it is evaluated against the node's
        current value at that point in time. If it does not evaluate as true the first
        time, e.g. because the value has not yet settled, it may still be created on
        subsequent accesses.

        Parameters
        ----------
        name: str
          The name of the accessor will be attribute-accessible under.
        accessor: Callable[[rx], any]
          A callable that will return the accessor namespace object
          given the ``rx`` object it is registered on.
        predicate: Callable[[Any], bool] | None
          Called with the node's current value the first time ``name`` is
          accessed on that node; the accessor is only instantiated if a
          callable returns True or if ``predicate`` is None.
        memoize: bool
          Whether to cache the instantiated accessor on the node after the
          first successful access (the default). If ``False`` the accessor
          is re-instantiated, and its ``predicate`` re-evaluated against the
          node's current value, on every access.

        """
        cls._accessors[name] = (accessor, predicate, memoize)

    @classmethod
    def register_display_handler(cls, obj_type, handler, **kwargs):
        """
        Register a display handler for a specific type of object.

        Makes it possible to define custom display options for
        specific objects.

        Parameters
        ----------
        obj_type: type | callable
          The type to register a custom display handler on.
        handler: Viewable | callable
          A Viewable or callable that is given the object to be displayed
          and the custom keyword arguments.
        kwargs: dict[str, Any]
          Additional display options to register for this type.

        """
        cls._display_handlers[obj_type] = (handler, kwargs)

    @classmethod
    def register_method_handler(cls, method, handler):
        """
        Register a handler that is called when a specific method on
        an object is called.
        """
        cls._method_handlers[method] = handler

    def __new__(cls, obj=None, **kwargs):
        wrapper = None
        obj = transform_reference(obj)
        if kwargs.get('fn'):
            # rx._clone codepath
            fn = kwargs.pop('fn')
            wrapper = kwargs.pop('_wrapper', None)
        elif _is_async_fn(obj) and not _held_as_value(obj):
            # Resolves generator and coroutine functions lazily
            if _is_bare_async_ref(obj):
                _warn_bare_async_ref(obj)
            wrapper = t.cast('Callable', GenWrapper)(object=obj)
            fn = bind(_unbox_held, wrapper.param.object)
            obj = Undefined
        elif isinstance(obj, (FunctionType, MethodType)) and hasattr(obj, '_dinfo'):
            # Bound functions and methods are resolved on access
            fn = obj
            obj = None
        elif isinstance(obj, Parameter):
            fn = bind(lambda obj: obj, obj)
            if obj.owner is not None and obj.name is not None:
                obj = getattr(obj.owner, obj.name)
            else:
                obj = None
        else:
            # For all other objects wrap them so they can be updated
            # via .rx.value property
            wrapper = t.cast('Callable', Wrapper)(object=obj)
            fn = bind(lambda obj: obj, wrapper.param.object)
        inst = super(rx, cls).__new__(cls)
        inst._fn = fn
        inst._shared_obj = kwargs.get('_shared_obj', None if obj is None else [obj])
        inst._wrapper = wrapper
        return inst

    def __init__(
        self, obj=None, operation=None, fn=None, depth=0, method=None, prev=None, lazy=None,
        _shared_obj=None, _current=None, _wrapper=None, _shared=None, error_mode='raise',
        label=None, process_failures=False,
        **kwargs
    ):
        # _init is used to prevent to __getattribute__ to execute its
        # specialized code.
        self._init = False
        display_opts = {}
        for _, opts in self._display_handlers.values():
            for k, o in opts.items():
                display_opts[k] = o
        display_opts.update({
            dopt: kwargs.pop(dopt) for dopt in self._display_options + tuple(display_opts)
            if dopt in kwargs
        })
        self._display_opts = display_opts
        self._lazy = lazy_default if lazy is None else lazy
        self._method = method
        self._operation = operation
        self._depth = depth
        self._dirty = _current is None or _current is Undefined
        self._dirty_obj = False
        self._current_task = None
        self._resolve_generation_ = 0
        self._finished_generation_ = 0
        self._upstream_awaiting_cache: tuple[tuple[int, int], bool] | None = None
        self._ancestor_params_cache: dict[int, Parameter] | None = None
        self._skipped = False
        self._settle_count = 0
        self._input_generations: dict[t.Any, int] | None = None
        self._error_state = None
        self._error_mode = error_mode
        if error_mode not in ('raise', 'propagate'):
            raise ValueError("error_mode must be either 'raise' or 'propagate'")
        self._label = label
        self._process_failures = process_failures
        self._current_ = _current
        self._meta: dict[t.Any, t.Any] | None = None  # Do not allocate unless needed
        # _shared is used for branching rx pipelines where we clone the input.
        # Here we store the original shared input, which makes it possible to
        # cache the input value as long as the shared instance does not store
        # a diverging _method accessor.
        self._shared = _shared
        if isinstance(obj, rx) and not prev:
            self._prev = obj
        else:
            self._prev = t.cast('rx', prev)
        for inp in self._direct_inputs():
            inp._register_reader(self)

        # Define special trigger parameter if operation has to be lazily evaluated
        self._trigger: Trigger | None
        if operation and _is_async_operation(operation):
            self._trigger = Trigger(internal=True)
            self._current_ = Undefined
            self._dirty = True  # Otherwise current will be stuck as Undefined.
        else:
            self._trigger = None
        self._root = self._compute_root()
        self._setup_invalidations()
        self._kwargs = kwargs
        self._rx = reactive_ops(self)
        self._init = True
        for name, accessor in _display_accessors.items():
            setattr(self, name, t.cast('Callable', accessor)(self))

    @property
    def rx(self) -> reactive_ops:
        """
        The reactive operations namespace.

        Provides reactive versions of operations that cannot be made reactive through
        operator overloading. This includes operations such as ``.rx.and_`` and ``.rx.bool``.

        References
        ----------
        For more details, see the user guide:
        https://param.holoviz.org/user_guide/Reactive_Expressions.html#special-methods-on-rx

        Examples
        --------
        Create a reactive expression:

        >>> import param
        >>> rx_expression = param.rx(1)

        Retrieve the current value reactively:

        >>> a_value = rx_expression.rx.value

        Use special methods from the reactive ops namespace for reactive operations:

        >>> condition = rx_expression.rx.and_(True)
        >>> piped = rx_expression.rx.pipe(lambda x: x * 2)
        """
        return self._rx

    @property
    def _obj(self):
        if self._shared_obj is None:
            token = _current_node.set(self)
            try:
                self._obj = self._eval_root()
                self._dirty_obj = False
            finally:
                _current_node.reset(token)
        elif self._shared_obj[0] is _UNEVALUATED or self._root._dirty_obj:
            root = self._root
            token = _current_node.set(root)
            try:
                root._shared_obj[0] = root._eval_root()
            finally:
                _current_node.reset(token)
            t.cast('t.Any', root)._dirty_obj = False
        shared_obj = self._shared_obj
        if shared_obj is None:
            raise RuntimeError("Reactive shared object could not be initialized.")
        return shared_obj[0]

    @_obj.setter
    def _obj(self, obj):
        if self._shared_obj is None:
            self._shared_obj: t.Any = [obj]
        else:
            self._shared_obj[0] = obj

    def _skip_watch(self, deferred=None):
        """Defer an unread bound branch until an input changes or it is read explicitly."""
        if self._settle_count:
            return False
        counts = self._bound_counts
        if not counts or self._bound_param_changed:
            return False
        # Probe only invalidated edges, once per node in a diamond. An
        # untouched sibling cannot make a skipped update fresh.
        if deferred is None:
            deferred = {}
        for dep in counts:
            if dep not in deferred:
                deferred[dep] = dep._skip_watch(deferred)
        if (
            self._operation and not self._operation.get('bound_inputs')
            and not any(deferred[d] for d in counts)
        ):
            return False
        for dep, previous in counts.items():
            if deferred[dep]:
                continue
            dep._resolve()
            count, skipped = _settle_state(dep)
            if not skipped or count != previous:
                return False
        return True

    def _check_bound_inputs(self):
        changed = self._bound_param_changed or not self._settle_count
        for dep, previous in (self._bound_counts or {}).items():
            dep._resolve_as_input()
            count, skipped = _settle_state(dep)
            changed |= not skipped or count != previous
        self._bound_counts = None
        self._bound_param_changed = False
        if not changed:
            self._dirty_obj = False
            raise Skip

    def _eval_root(self):
        if self._shared is not None:
            # A copied root shares the function result and its skip decision.
            self._shared._resolve()
            if self._shared._skipped:
                self._dirty_obj = False
                raise Skip
            return self._shared._current_
        if self._bound_counts is not None or self._bound_param_changed:
            # Keep invalidations while an input is pending, but consume them
            # before calling user code, which can itself skip or raise.
            self._check_bound_inputs()
            self._dirty_obj = False
        return eval_function_with_deps(self._fn)

    def _cut_from_root(self) -> bool:
        """Whether a masked source on this node's chain hides the root from it."""
        node = self
        while node is not None:
            if _source_masked(node._operation):
                return True
            node = node._prev
        return False

    def _peek(self) -> t.Any:
        """
        Return the value of a lazy node if it is known without evaluating
        anything, else ``Undefined``. Methods are looked up statically, so calling a
        lazy expression can tell whether it calls an async function.
        """
        if not (self._dirty or self._obj_dirty):
            return self._current_
        operation = self._operation
        if operation is None and self._prev is None and isinstance(self._wrapper, Wrapper):
            return self._wrapper.object
        if operation is not None and operation['fn'] is _lazy_getattr and self._prev is not None:
            owner = self._prev._peek()
            if owner is not Undefined:
                try:
                    value = inspect.getattr_static(owner, operation['args'][0])
                except AttributeError:
                    return Undefined
                # A static lookup returns the descriptor itself rather than
                # what attribute access produces, so unwrap the ones that
                # wrap a function.
                if isinstance(value, (staticmethod, classmethod)):
                    return value.__func__
                if isinstance(value, partialmethod):
                    return value.func
                return value
        return Undefined

    @property
    def _obj_dirty(self) -> bool:
        """
        Whether the function feeding the pipeline changed in a way that
        reaches this node. The flag stays set until a node the root is not
        cut off from reads ``_obj``.
        """
        return self._root._dirty_obj and not self._cut_from_root()

    @property
    def _is_async(self) -> bool:
        if not self._operation:
            return False
        return _is_async_operation(self._operation)

    @property
    def _resolve_generation(self) -> int:
        return self._resolve_generation_

    @_resolve_generation.setter
    def _resolve_generation(self, value: int) -> None:
        was_awaiting = self._resolve_generation_ != self._finished_generation_
        self._resolve_generation_ = value
        if (value != self._finished_generation_) != was_awaiting:
            _track_awaiting(self, not was_awaiting)
            _bump_awaiting_epoch()

    @property
    def _finished_generation(self) -> int:
        return self._finished_generation_

    @_finished_generation.setter
    def _finished_generation(self, value: int) -> None:
        was_awaiting = self._resolve_generation_ != self._finished_generation_
        self._finished_generation_ = value
        if (self._resolve_generation_ != value) != was_awaiting:
            _track_awaiting(self, not was_awaiting)
            _bump_awaiting_epoch()

    @property
    def _awaiting(self) -> bool:
        """
        Whether an asynchronous resolution is in flight that has not yet
        produced a value for the current generation.

        While a node is awaiting, the cached ``_current_`` value was computed
        from inputs that have since been superseded, so resolving the node
        skips instead of reporting the stale value as if it were current.
        """
        return self._resolve_generation != self._finished_generation

    @property
    def _awaiting_ref(self) -> bool:
        """
        Whether an asynchronous reference feeding this node has not yet
        produced a value for the current inputs.

        A coroutine or generator function declared a reference with
        ``param.bind`` and passed to ``rx`` as the object rather than as an
        operation is held on a parameter and resolved by the reference
        machinery, so its settlement is tracked there instead of by this
        node's own generations.
        """
        for owner, name in self._settle_ref_params:
            if owner.param._awaiting_ref(name):
                return True
        return False

    @property
    def _settling(self) -> bool:
        """Whether this node is waiting on an asynchronous result of its own."""
        return self._awaiting or self._awaiting_ref

    def _direct_inputs(self) -> Iterator[t.Any]:
        """
        Yield ``rx`` nodes this node reads directly from and reader-tracks.

        Excludes ``_ref_inputs()`` so disposing a view cannot dispose the
        ref held by its owning ``Parameterized``.
        """
        operation = self._operation
        if _source_masked(operation):
            operation = t.cast('dict', operation)
            yield from _iter_rx(operation['overrides'][_source_key(operation)])
        elif isinstance(self._prev, rx):
            yield self._prev
        if isinstance(self._shared, rx):
            yield self._shared
        if operation:
            overrides = operation.get('overrides') or {}
            args = operation.get('args') or ()
            kwargs = operation.get('kwargs') or {}
            if overrides:
                args = [
                    overrides.get(_arg_key(operation, i), a) for i, a in enumerate(args)
                ]
                kwargs = {k: overrides.get(k, v) for k, v in kwargs.items()}
            yield from _iter_rx((operation['fn'], args, kwargs))

    def _ref_inputs(self) -> Iterator[t.Any]:
        """
        Yield ``rx`` nodes backing ``Parameter(allow_refs=True)`` references.

        Only ``_upstream()`` uses these; they are not reader-tracked.
        """
        for owner, name in self._ref_capable_params:
            ref = owner._param__private.refs.get(name)
            if ref is not None:
                yield from _iter_rx(ref)

    def _upstream(self) -> Iterator[t.Any]:
        """Yield this node and every ``rx`` node it derives its value from, transitively."""
        seen: set[int] = set()
        stack: list[rx] = [self]
        while stack:
            node = stack.pop()
            if (id_node := id(node)) in seen:
                continue
            seen.add(id_node)
            yield node
            stack.extend(node._direct_inputs())
            stack.extend(node._ref_inputs())

    def _downstream(
        self, *seeds: t.Any, invalidated: set[int] | None = None, settled: bool = False
    ) -> Iterator[t.Any]:
        """
        Yield this node (or ``seeds``, if given) and every ``rx`` node that
        derives its value from them, transitively. The reverse of
        ``_upstream()``, walking ``_readers`` instead of ``_direct_inputs()``.
        Only invalidation follows bind edges. Public traversal and override
        notifications stop at the bind, whose consumers watch its inputs.
        """
        seen = set() if invalidated is None else invalidated
        stack: list[t.Any] = list(seeds) if seeds else [self]
        while stack:
            node = stack.pop()
            if (id_node := id(node)) in seen:
                continue
            seen.add(id_node)
            yield node
            for reader in node._reader_nodes(invalidated is not None):
                # Async copies publish their own trigger after adopting the result.
                if settled and node is self and reader._shared is self:
                    continue
                stack.append(reader)

    def _record_bound_input(self, dep):
        # Keep the earliest generation: a lazy reader can miss a change
        # followed by a skip before it next evaluates the function.
        if self._bound_counts is None:
            self._bound_counts = {}
        self._bound_counts.setdefault(dep, _settle_state(dep)[0])

    def _reader_nodes(self, include_binds, structure=False):
        for ref in tuple(self._readers or ()):
            reader = ref()
            if reader is not None and not (include_binds and reader._disposed):
                if (
                    include_binds and not structure and not reader._settle_count
                    and (
                        self._bound_counts or reader._operation_inputs
                        or (reader._operation and reader._operation.get('overrides'))
                    )
                ):
                    reader._record_bound_input(self)
                yield reader
        if include_binds and self._bind_readers:
            for (_, key), reader in tuple(self._bind_readers.items()):
                if not structure and key is not None and key in reader._operation.get('overrides', {}):
                    continue
                if not structure and (
                    (reader._prev is None and key is None and not getattr(reader._fn, '_trigger_only', False))
                    or (not reader._settle_count and reader._operation and reader._operation.get('bound_inputs'))
                ):
                    reader._record_bound_input(self)
                yield reader

    def _operation_siblings(self) -> Iterator[t.Any]:
        """Yield ``rx`` nodes sharing this node's ``_operation`` by identity."""
        operation = self._operation
        if operation is None:
            return
        for ref in tuple(operation.get('_shared_nodes', ())):
            node = ref()
            if node is not None and node is not self and node._operation is operation and not node._disposed:
                yield node

    def _check_disposed(self) -> None:
        if self._disposed:
            raise RuntimeError(
                f"{self!r} has been disposed by .rx.dispose() and can no "
                "longer be resolved, read, or extended with new operations."
            )

    @property
    def _current(self):
        self._check_disposed()
        if self._error_state:
            raise self._error_state
        elif not self._lazy and (self._dirty or self._obj_dirty):
            self._resolve()
        return self._current_

    def _compute_root(self):
        if self._prev is None:
            return self
        root = self
        while root._prev is not None:
            root = root._prev
        return root

    @cached_property
    def _fn_params(self) -> list[Parameter]:
        # Inputs sharing an ancestor repeat its parameters, and keeping the
        # repeats would double them at every diamond in the graph.
        # Deduplicate by identity: distinct Parameters may compare equal or
        # be unhashable.
        return list({id(p): p for p in _expand_inputs(self._fn_inputs)}.values())

    @cached_property
    def _ref_capable_params(self) -> list[tuple[Parameterized, str]]:
        """
        Return the parameters whose reference reassignment can change this
        node's graph, including those inherited from ``rx`` inputs.

        Avoid ``resolve_ref`` for operation arguments: resolving an ``rx``
        creates its override channel.
        """
        params = []
        inherited = []
        for dep in self._fn_inputs:
            if isinstance(dep, rx):
                inherited.extend(dep._settle_ref_params)
            else:
                params.append(dep)
        operation = self._operation
        if operation is not None:
            for ref in resolve_ref(operation['fn']):
                if ref not in params:
                    params.append(ref)
            for arg in chain(operation.get('args', ()), operation.get('kwargs', {}).values()):
                for ref in _iter_leaves(arg):
                    if isinstance(ref, Parameter) and ref not in params:
                        params.append(ref)
        return inherited + [
            (p.owner, p.name) for p in params
            if p.name is not None and isinstance(p.owner, Parameterized)
        ]

    @cached_property
    def _internal_params(self) -> list[Parameter]:
        ps = list(self._fn_params)
        if self._trigger:
            ps.append(self._trigger.param.value)
        seen = {id(p) for p in ps}
        for key, p in self._ancestor_params.items():
            if key not in seen:
                seen.add(key)
                ps.append(p)
        for ref in _expand_inputs(dep for _, dep in self._operation_inputs):
            if id(ref) not in seen:
                seen.add(id(ref))
                ps.append(ref)
        return ps

    @property
    def _params(self) -> list[Parameter]:
        # Fill the cache bottom up so introspecting a long chain doesn't
        # recurse through every input.
        if self._params_cache is not None:
            return self._params_cache
        stack: list[tuple[rx, bool]] = [(self, False)]
        while stack:
            node, ready = stack.pop()
            if node._params_cache is not None:
                continue
            if not ready:
                stack.append((node, True))
                if node._prev is not None:
                    stack.append((node._prev, False))
                for dep in chain(node._fn_inputs, (dep for _, dep in node._operation_inputs)):
                    if isinstance(dep, rx):
                        stack.append((dep, False))
                continue
            params = node._internal_params
            node._params_cache = [
                p for p in params if not isinstance(p.owner, Trigger) or p.owner.internal
                or any(source not in params for source in _expand_inputs(t.cast('t.Any', p.owner).parameters))
            ]
        return t.cast('list[Parameter]', self._params_cache)

    @property
    def _ancestor_params(self) -> dict[int, Parameter]:
        """
        The ``_params`` of every node along ``_prev``, nearest first.

        Cached per node so each node merges only its parent's union rather
        than walking the whole chain; ``_params`` is filtered per node, so
        the parent's own list does not already hold its ancestors'.
        """
        cached = self._ancestor_params_cache
        if cached is not None:
            return cached
        prev = self._prev
        if prev is None:
            union: dict[int, Parameter] = {}
        else:
            union = {id(p): p for p in prev._params}
            union.update(prev._ancestor_params)
        self._ancestor_params_cache = union
        return union

    def _register_bind_reader(self, reader, key):
        if self._bind_readers is None:
            self._bind_readers = weakref.WeakValueDictionary()
        self._bind_readers[id(reader), key] = reader

    def _setup_invalidations(self):
        """Snapshot direct inputs without flattening their rx dependencies."""
        params = []

        def connect(dep, key=None):
            if isinstance(dep, rx):
                dep._register_bind_reader(self, key)
            else:
                params.append(dep)

        # Copies and pipeline steps inherit the function's dependencies for
        # introspection, but receive invalidations through the existing edge.
        if self._prev is not None and self._prev._fn is self._fn:
            self._fn_inputs = self._prev._fn_inputs
        elif self._shared is not None:
            self._fn_inputs = self._shared._fn_inputs
        else:
            owner = get_method_owner(self._fn)
            if owner is not None and not isinstance(getattr(self._fn, '_dinfo', None), _LiveDependencyInfo):
                self._fn_inputs = tuple(d.pobj for d in owner.param._method_dependencies(self._fn.__name__))
            else:
                self._fn_inputs = tuple(_dependency_inputs(self._fn))
            for dep in self._fn_inputs:
                if dep is not self._prev:
                    connect(dep)

        self._operation_inputs = []
        if self._operation is not None:
            for key, arg in _operation_values(self._operation):
                if isinstance(arg, rx):
                    # Bare rx operands already registered through _direct_inputs.
                    self._operation_inputs.append((key, arg))
                    continue
                for dep in _dependency_inputs(arg):
                    if (
                        isinstance(dep, rx) and self._operation['fn'] is not _collect_marker
                        and key not in self._operation.get('overrides', {})
                    ):
                        self._operation['bound_inputs'] = True
                    self._operation_inputs.append((key, dep))
                    connect(dep, key)
        self._refresh_settle_refs()
        if self._trigger is not None:
            params.append(self._trigger.param.value)
        self._watch_sources(params)

    def _refresh_settle_refs(self):
        refs: dict[tuple[int, str], tuple[Parameterized, str]] = {}
        inputs = (self._prev,) if self._prev is not None else self._fn_inputs
        for dep in chain(inputs, (dep for _, dep in self._operation_inputs)):
            if isinstance(dep, rx):
                for owner, name in dep._settle_ref_params:
                    refs[id(owner), name] = (owner, name)
            elif dep.allow_refs and dep.name is not None and isinstance(dep.owner, Parameterized):
                refs[id(dep.owner), dep.name] = (dep.owner, dep.name)
        self._settle_ref_params = tuple(refs.values())

    def _watch_sources(self, params):
        if not params:
            return
        invalidator, _ = self._watch_invalidation(params, self._invalidate_current, unbatched=True)
        if self._source_invalidators is None:
            self._source_invalidators = []
        self._source_invalidators.append(invalidator)
        if self._subscribers:
            invalidator._keepalive = self

    def _watch_invalidation(
        self, inputs, method, unbatched: bool = False
    ) -> tuple[_WeakInvalidator, weakref.finalize]:
        invalidator = _WeakInvalidator(method, unbatched)
        invalidator._watchers = _watch_inputs(inputs, invalidator, False, -1)
        finalizer = weakref.finalize(self, _remove_watchers, weakref.ref(invalidator))
        finalizers = self._finalizers
        if finalizers is None:
            finalizers = self._finalizers = []
        finalizers.append(finalizer)
        return invalidator, finalizer

    def _subscribe(self, fn, precedence=0, queued=False, what='rx'):
        self._check_disposed()
        watcher = _RxWatcher(
            inst=self, cls=type(self), fn=fn, mode='args', onlychanged=True,
            parameter_names=(str(id(self)),), what=what, queued=queued, precedence=precedence,
        )
        self._update_subscribers(watcher, True)
        return watcher

    def _subscription_parents(self):
        # Notifications follow the original inputs even while masked: a watch
        # with onlychanged=False still receives the unchanged value on a tick.
        if self._shared is not None and self._trigger is None:
            yield self._shared
        elif self._prev is not None:
            yield self._prev
        else:
            yield from (dep for dep in self._fn_inputs if isinstance(dep, rx))
        yield from (dep for _, dep in self._operation_inputs if isinstance(dep, rx))

    def _update_subscribers(self, subscriber, add):
        """Retain one edge per direct input on the first subscription, release it on the last."""
        with _subscriber_lock:
            stack: list[tuple[rx, t.Any]] = [(self, subscriber)]
            while stack:
                node, reader = stack.pop()
                if add:
                    if node._subscribers is None:
                        node._subscribers = {}
                    first = not node._subscribers
                    node._subscribers[id(reader)] = reader
                    if not first:
                        continue
                else:
                    if not node._subscribers:
                        continue
                    node._subscribers.pop(id(reader), None)
                    if node._subscribers:
                        continue
                    if node._disposed:
                        node._release_watchers()
                for invalidator in node._source_invalidators or ():
                    invalidator._keepalive = node if add else None
                stack.extend((parent, node) for parent in node._subscription_parents())

    def _collect_subscribers(self, invalidation: _Invalidation) -> None:
        if not self._subscribers:
            return
        stack = [self]
        while stack:
            node = stack.pop()
            if id(node) in invalidation.notified:
                continue
            invalidation.notified.add(id(node))
            # Inline invalidators can unsubscribe during the walk.
            subscribers = node._subscribers
            if not subscribers:
                continue
            for reader in subscribers.copy().values():
                if not isinstance(reader, _RxWatcher):
                    stack.append(reader)
                elif isinstance(reader.fn, _WeakInvalidator) and reader.fn._unbatched:
                    reader.fn(node, invalidation)
                else:
                    invalidation.subscribers.append(reader)

    def _invalidate_current(self, event, invalidation: _Invalidation):
        self._collect_subscribers(invalidation)
        if self._disposed:
            return
        if event.obj is self._trigger:
            self._mark_dirty(invalidation.dirty, settled=True)
            return
        if self._operation and (overrides := self._operation.get('overrides')):
            # Reader edges already account for masks. Only direct parameters
            # (including those inherited on disposal) need filtering here.
            inputs = (
                dep for key, dep in self._operation_inputs
                if key not in overrides and (isinstance(dep, Parameter) or dep._disposed)
            )
            if not any(p.owner is event.obj and p.name == event.name for p in _expand_inputs(inputs)):
                return
        if self._root is self and len(self._fn_inputs) > 1:
            self._bound_param_changed = True
        elif self._operation:
            if self._operation.get('bound_inputs'):
                self._input_generations = None
            self._bound_param_changed = not self._settle_count
        self._mark_dirty(invalidation.dirty)

    def _mark_dirty(self, invalidated, *seeds, settled=False, redefined=False):
        current = _param_batch.get()
        if current is not None and not current.active:
            current = None
        for node in self._downstream(*seeds, invalidated=invalidated, settled=settled):
            # An async completion invalidates readers, not the result just published.
            if settled and node is self:
                continue
            if current is not None and node._subscribers and not node._dirty:
                # An intermediate read can overwrite the last settled value.
                current.rx_values.setdefault(node, node._current_)
            if redefined and not node._dirty and node._error_state is None:
                node._redefined = True
            if node._prev is None and node._operation is None:
                node._dirty_obj = True
            node._dirty = True
            node._error_state = None

    def _register_reader(self, reader: Self):
        """
        Record that ``reader`` computes its value from this node, for
        ``_invalidate_overrides``, ``_downstream()``, and ``_dispose()``.
        Weak, so a node is not kept alive by the node it derives from.
        """
        _bump_awaiting_epoch()
        readers = self._readers
        if readers is None:
            readers = self._readers = []
        readers.append(weakref.ref(reader, readers.remove))

    def _drop_reader(self, reader: Self) -> bool:
        """
        Drop one ``reader`` occurrence and return whether readers remain.

        Mutate in place: weakref callbacks retain the original list.
        """
        _bump_awaiting_epoch()
        readers = self._readers
        if readers is None:
            return False
        dropped = False
        kept = []
        for ref in readers:
            target = ref()
            if target is None:
                continue
            elif target is reader and not dropped:
                dropped = True
            else:
                kept.append(ref)
        readers[:] = kept
        return bool(kept)

    def _reachable(self) -> set[int]:
        """Follow direct inputs, including masked inputs, binds and chains of references."""
        seen: set[int] = set()
        params: set[tuple[int, str]] = set()
        stack: list[t.Any] = [self]
        while stack:
            node = stack.pop()
            if isinstance(node, Parameter):
                owner, name = node.owner, node.name
                if not node.allow_refs or not isinstance(owner, Parameterized) or name is None or (id(owner), name) in params:
                    continue
                params.add((id(owner), name))
                ref = owner._param__private.refs.get(name)
                if ref is not None:
                    stack.extend(resolve_ref(ref, recursive=True, flat=False))
                continue
            if id(node) in seen:
                continue
            seen.add(id(node))
            if node._prev is not None:
                stack.append(node._prev)
            if node._shared is not None:
                stack.append(node._shared)
            if node._prev is None:
                stack.extend(node._fn_inputs)
            stack.extend(dep for _, dep in node._operation_inputs)
            for value in (node._operation or {}).get('overrides', {}).values():
                stack.extend(resolve_ref(value, recursive=True, flat=False))
        return seen

    def _detached_copy(self) -> Self:
        """Return a new node computing what this node computes now, overrides included."""
        shared = self._shared
        operation = self._operation
        if shared is not None and operation is shared._operation:
            old = shared._clone(copy=True)
            old._method = self._method
            return old
        if operation is not None:
            operation = {
                k: v for k, v in operation.items()
                if k not in ('overrides', 'override_watchers', '_shared_nodes')
            }
        old = type(self)(
            None, operation=operation, fn=self._fn, depth=self._depth, method=self._method,
            prev=self._prev, lazy=self._lazy, _shared_obj=self._shared_obj,
            _wrapper=self._wrapper, _shared=shared, error_mode=self._error_mode,
            label=self._label, process_failures=self._process_failures,
            **dict(self._display_opts, **self._kwargs)
        )
        for key, value in ((self._operation or {}).get('overrides') or {}).items():
            InputOverrides(old)._set(key, value)
        return old

    def _replace_inputs(self, new, shared=None):
        """Keep the node's subscribers, moving only its own upstream edges."""
        for node in self._direct_inputs():
            node._drop_reader(self)
        self._drop_bind_edges()
        self._release_watchers()
        if self._current_task is not None:
            self._current_task.cancel()
            self._current_task = None
        self._resolve_generation += 1
        self._finished_generation = self._resolve_generation
        with _subscriber_lock:
            if self._subscribers:
                for parent in self._subscription_parents():
                    parent._update_subscribers(self, False)
            self._trigger = self._operation = self._input_generations = self._bound_counts = None
            self._bound_param_changed = False
            self._operation_inputs = []
            self._prev = new
            self._shared = shared
            self._was_redefined = True
            if shared is None:
                self._method = None
            for node in self._direct_inputs():
                node._register_reader(self)
            if self._subscribers:
                for parent in self._subscription_parents():
                    parent._update_subscribers(self, True)

    def _structure_order(self):
        # Reverse postorder visits both inputs of a diamond before its join.
        seen = set()
        order = []
        stack = [(self, False)]
        while stack:
            node, ready = stack.pop()
            if ready:
                order.append(node)
            elif id(node) not in seen:
                seen.add(id(node))
                stack.append((node, True))
                stack.extend((reader, False) for reader in node._reader_nodes(True, structure=True))
        return reversed(order)

    def _refresh_definition(self):
        prev = self._prev
        if prev is not None:
            self._root = prev._root
            self._fn = prev._fn
            self._fn_inputs = prev._fn_inputs
            self._shared_obj = prev._shared_obj
            self._wrapper = prev._wrapper
        self._params_cache = self._ancestor_params_cache = None
        for key in ('_fn_params', '_internal_params', '_ref_capable_params'):
            self.__dict__.pop(key, None)
        self._refresh_settle_refs()

    def _fire_redefine(self):
        error = None
        for ref in tuple((self._redefine_handles or {}).values()):
            callback = ref()
            if callback is not None:
                try:
                    callback(self)
                except Exception as exc:
                    if error is None:
                        error = exc
        if error is not None:
            raise error

    def _publish_redefine(self, snapshots):
        subscribers = []
        for node, (before, generation, watchers) in snapshots.items():
            live = node._subscribers or {}
            active = [w for w in watchers if id(w) in live]
            if not active:
                continue
            try:
                value = node._resolve()
            except Exception:
                # Deliver errors through the same callbacks as a source write.
                pass
            else:
                if generation == node._settle_count or _safe_is_equal(before, value):
                    continue
                # A read inside the batch can have consumed the new generation.
                node._skipped = False
            subscribers.extend(active)
        if subscribers:
            channel = self._ensure_override_channel()
            channel.param._dispatch_subscribers(subscribers, event=_channel_event(channel), redefining=True)

    def _redefine(self, new: t.Any, dispose: bool = False) -> None:
        """See ``reactive_ops.redefine``."""
        self._check_disposed()
        if isinstance(new, (FunctionType, MethodType)) and not hasattr(new, '_dinfo'):
            new = new(self._detached_copy())
        if not isinstance(new, rx):
            new = rx(new)
        new = t.cast('Self', new)
        new._check_disposed()
        upstream = new._reachable()
        if id(self) in upstream:
            raise ValueError(
                f"Cannot redefine {self!r} as an expression that reads from it. "
                "To build on the current definition, pass a function, e.g. "
                "node.rx.redefine(lambda old: old.rx.pipe(f)), which receives a "
                "copy of it detached from the node."
            )
        old_inputs = list(self._direct_inputs())
        before = self._peek()

        # Branch copies alias the operation and its inputs. Once detached they
        # mirror the new value, retaining any attribute access on the copy.
        nodes = list(self._structure_order())
        mirrors = {self}
        for node in nodes:
            if node is self:
                node._replace_inputs(new)
            elif node._shared in mirrors:
                mirrors.add(node)
                node._replace_inputs(new, node._shared)
            node._refresh_definition()
        _bump_ref_epoch()
        invalidation = _Invalidation()
        self._collect_subscribers(invalidation)
        current = _param_batch.get()
        if current is not None and not current.active:
            current = None
        snapshots: dict[rx, tuple[t.Any, int, list[_RxWatcher]]] = {}
        publish = partial(self._publish_redefine, snapshots)
        for watcher in invalidation.subscribers:
            if current is not None:
                if watcher._order in current.redefinitions:
                    continue
                current.redefinitions[watcher._order] = publish
            node = watcher.inst
            if node not in snapshots:
                previous = before if node is self else node._peek()
                if current is not None:
                    previous = current.rx_values.get(node, previous)
                snapshots[node] = (previous, node._settle_count, [])
            snapshots[node][2].append(watcher)
        self._mark_dirty(invalidation.dirty, redefined=True)
        if dispose:
            for node in old_inputs:
                node._dispose(_cascaded=True, _protected=upstream)

        if current is not None:
            for node in nodes:
                if node._redefine_handles:
                    current.structure[node] = node._fire_redefine
            self._notify_graph_change()
            return
        error = None
        listeners = (node._fire_redefine for node in nodes if node._redefine_handles)
        for notify in (self._notify_graph_change, publish, *listeners):
            try:
                notify()
            except Exception as exc:
                if error is None:
                    error = exc
        if error is not None:
            raise error

    def _drop_bind_edges(self):
        if self._operation and _source_masked(self._operation) and self._prev._bind_readers:
            self._prev._bind_readers.pop((id(self), _source_key(self._operation)), None)
        for key, dep in chain(((None, dep) for dep in self._fn_inputs), self._operation_inputs):
            if isinstance(dep, rx) and dep._bind_readers:
                dep._bind_readers.pop((id(self), key), None)

    def _dispose(self, cascade: bool = True, _cascaded: bool = False, _protected=frozenset()) -> None:
        """
        See ``reactive_ops.dispose``; a plain method, not ``dispose``, so it
        does not shadow a same-named method on the wrapped value. Raises if
        called directly with a reader still present; reached via a cascade
        instead, it is left alone rather than raising.
        """
        if self._disposed or id(self) in _protected:
            return
        if _protected and (self._subscribers or self._bind_readers):
            return
        if self._readers or (self._subscribers and any(
            isinstance(reader, _RxWatcher) and reader.what == 'rx' and not reader._is_ref_relay
            for reader in self._subscribers.copy().values()
        )):
            if _cascaded:
                return
            raise RuntimeError(
                f"Cannot dispose {self!r}: it is still read by another node "
                "and/or has an active .rx.watch() callback. Dispose the "
                "reader(s) first, or call .rx.unwatch() to remove the watch."
            )
        self._disposed = True
        if self._bind_readers:
            # Bind inputs can be disposed independently. A later source write
            # must still force a read of the disposed node rather than leave
            # the reader serving its cached value indefinitely.
            for reader in tuple(self._bind_readers.values()):
                reader._watch_sources(self._params)
            self._bind_readers.clear()
        self._drop_bind_edges()
        self._finished_generation = self._resolve_generation
        task = self._current_task
        if task is not None and not task.done():
            task.cancel()
        # A reference does not block disposal, but must still raise on
        # the next write until its owner disconnects it.
        if not self._subscribers:
            self._release_watchers()
        for node in self._direct_inputs():
            if not node._drop_reader(self) and (cascade or node._hidden):
                node._dispose(cascade=cascade, _cascaded=True, _protected=_protected)
        prev = self._prev
        if (
            _source_masked(self._operation) and isinstance(prev, rx) and prev._hidden
            and not any(sibling._prev is prev for sibling in self._operation_siblings())
        ):
            # The private copy of the masked source is unused while masked
            # but still reads that source, so release it, without cascading
            # into the source: that is not an active input of this node.
            prev._dispose(cascade=False, _cascaded=True, _protected=_protected)
        self._notify_settle_change()

    def _release_watchers(self):
        finalizers, self._finalizers = self._finalizers, None
        for finalizer in finalizers or ():
            finalizer()
        self._source_invalidators = None

    def _ensure_override_channel(self) -> Trigger:
        """
        Return this node's override channel, creating it on first use.

        Consumers subscribe before the first override, so ``_RxRefs`` includes
        the channel when a consumer first reads the node's dependencies.
        """
        if self._override_channel is None:
            self._override_channel = Trigger(internal=True)
        return self._override_channel

    def _override_dependents(self) -> tuple[list[t.Any], list[t.Any]]:
        """
        Return the nodes an override change on this node affects.

        Overrides belong to the operation, so every node sharing it and
        everything reading those nodes must see the change.
        """
        seeds = [self, *self._operation_siblings()]
        return seeds, list(self._downstream(*seeds))

    def _dirty_overrides(self, event, invalidation: _Invalidation):
        seeds = (self, *self._operation_siblings())
        for node in seeds:
            if isinstance(event, rx):
                if not node._settle_count:
                    node._record_bound_input(event)
            else:
                node._input_generations = None
                node._bound_param_changed = event is not None and not node._settle_count
                if event is None:
                    node._bound_counts = None
            node._collect_subscribers(invalidation)
        self._mark_dirty(invalidation.dirty, *seeds)

    def _notify_overrides(self, *events):
        """Notify the consumers watching the override channels of this node and its readers."""
        seeds, nodes = self._override_dependents()
        for node in seeds:
            node._notify_graph_change()
        for node in nodes:
            channel = node._override_channel
            if channel is not None:
                channel.param.trigger('value')

    def _invalidate_overrides(self, *events):
        """Invalidate this node and its readers, then notify their consumers."""
        invalidation = _Invalidation()
        self._dirty_overrides(None, invalidation)
        self._notify_overrides()
        if invalidation.subscribers:
            channel = self._ensure_override_channel()
            channel.param._dispatch_subscribers(invalidation.subscribers, event=_channel_event(channel))

    def _watch_override(self, refs) -> list[weakref.finalize]:
        """
        Watch the references an override is set to.

        They cannot join the node's parameters, which are fixed when it is
        constructed, so they are watched separately. Dirtying happens at write
        time, but notifying the consumers is an ordinary watcher, so it is
        deferred by any batch on the reference's owner: otherwise
        ``.param.update()`` would let a consumer on another object see the new
        override value combined with the old value of an input not yet flushed.
        The finalizers are returned so unmasking or replacing the override can
        fire and drop them right away, instead of leaving them to accumulate in
        ``_finalizers`` until this node is disposed of.
        """
        return [
            self._watch_invalidation(refs, method, unbatched=unbatched)[1]
            for method, unbatched in ((self._dirty_overrides, True), (self._notify_overrides, False))
        ]

    def _watch_settle_change(self, callback: Callable[[t.Any], None]) -> None:
        """
        Run ``callback(self)`` when this node schedules or settles its own
        asynchronous resolution.
        """
        watchers = self._settle_watchers
        if watchers is None:
            watchers = self._settle_watchers = set()
        _register_weak_listener(watchers, callback)

    def _notify_settle_change(self) -> None:
        """Notify targets registered through `_watch_settle_change`."""
        _notify_weak_listeners(self._settle_watchers, self)

    def _watch_graph_change(self, callback: Callable[[], None]) -> None:
        """
        Register ``callback`` to run when this node's own direct inputs may
        have changed shape: an override set/cleared, or an
        ``allow_refs=True`` param reassigned. Lets ``.rx.updating()``
        extend its subscriptions to a node that enters the graph later,
        instead of only seeing ``_upstream()`` as it was at construction time.
        """
        watchers = self._graph_watchers
        if watchers is None:
            watchers = self._graph_watchers = set()
            # Also register per ref-capable param: `_invalidate_current`
            # alone would miss a reassignment to a fresh async ref, which
            # resolves to `Undefined` and never fires a normal watcher.
            for owner, name in self._ref_capable_params:
                _watch_ref_change(owner, name, self._notify_graph_change)
        _register_weak_listener(watchers, callback)

    def _notify_graph_change(self) -> None:
        """Notify targets registered through `_watch_graph_change`."""
        _notify_weak_listeners(self._graph_watchers)

    async def _resolve_async(self, obj=None, generation: int = 0):
        import asyncio

        def stale():
            return generation != self._resolve_generation

        if stale():
            # A newer resolution was requested before this task was scheduled,
            # so nothing has awaited obj yet and the operation has not begun.
            # Close it instead of computing a result that is already superseded.
            # This must happen before _current_task is claimed below, otherwise
            # the finally clause would clear the genuinely current task and hide
            # it from the next _lazy_resolve.
            await _close_stale(obj)
            return
        trigger = self._trigger
        if trigger is None:
            return
        self._current_task = task = asyncio.current_task()
        try:
            if obj is None:
                shared = self._shared
                if shared is None:
                    return
                if shared._current_task:
                    await shared._current_task
                if stale():
                    return
                self._current_ = shared.rx.value
                self._skipped = False
                self._settle_count += 1
                self._adopted_settle_count = shared._settle_count
                self._finished_generation = generation
                trigger.param.trigger('value')
            elif inspect.isasyncgen(obj):
                # Manually drive generator (as opposed to async for) to ensure
                # current_node is only set while generator body is advancing
                broke = False
                while True:
                    token = _current_node.set(self)
                    try:
                        val = await obj.__anext__()
                    except StopAsyncIteration:
                        break
                    finally:
                        _current_node.reset(token)
                    if stale():
                        await _close_stale(obj)
                        broke = True
                        break
                    self._current_ = val
                    self._skipped = False
                    self._settle_count += 1
                    self._finished_generation = generation
                    trigger.param.trigger('value')
                    self._wake_copies()
                if not broke and not stale() and self._finished_generation != generation:
                    # The generator did not yield anything, so we skip and keep
                    # the previous output
                    self._skipped = True
                    self._finished_generation = generation
            else:
                token = _current_node.set(self)
                try:
                    value = await obj
                finally:
                    _current_node.reset(token)
                if stale():
                    return
                self._current_ = value
                self._skipped = False
                self._settle_count += 1
                self._finished_generation = generation
                trigger.param.trigger('value')
                self._wake_copies()
        except asyncio.CancelledError:
            return
        except Exception as e:
            if stale():
                return
            self._finished_generation = generation
            if self._dirty or self._obj_dirty:
                # Ignoring as the inputs were invalidated while the async operation was running
                return
            if self._error_mode == 'propagate':
                self._current_ = ReactiveError(e, self)
                self._skipped = False
                self._settle_count += 1
                trigger.param.trigger('value')
                self._wake_copies()
                return
            # Mirror the synchronous path in _resolve.
            # For an async generator an raised exception ends the stream.
            # Not delivered to downstream watchers, so no copies to wake.
            self._error_state = e
            trigger.param.trigger('value')
        finally:
            if self._current_task is task:
                self._current_task = None
            # `_settling` may have just flipped False; a value-changed
            # watcher won't fire if the recompute produced the same value,
            # so `.rx.updating()` needs this to hear about it regardless.
            self._notify_settle_change()

    def _wake_copies(self):
        # Deferred so a copy resolving through the regular path catches up first.
        if not self._readers:
            return
        import asyncio
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if loop is getattr(_thread_state, 'event_loop', None):
            # The landing is synchronous with the read that started it.
            return
        from .parameterized import async_executor
        async_executor(self._wake_stale_copies)

    async def _wake_stale_copies(self):
        # Unwatched copies are woken too; finding watchers means walking the
        # whole downstream graph.
        for ref in tuple(self._readers or ()):
            copy = ref()
            if (
                copy is not None and copy._shared is self
                and copy._trigger is not None and copy._current_task is None
                and copy._adopted_settle_count != self._settle_count
            ):
                copy._lazy_resolve()

    def _lazy_resolve(self, obj = None):
        from .parameterized import async_executor
        if inspect.isgenerator(obj):
            obj = _to_async_gen(obj)
        self._resolve_generation += 1
        generation = self._resolve_generation
        previous_task = self._current_task
        if previous_task is not None and not previous_task.done():
            previous_task.cancel()
        self._notify_settle_change()
        async_executor(partial(self._resolve_async, obj, generation))

    def _resolve(self):
        self._check_disposed()
        if self._error_state:
            raise self._error_state
        elif self._dirty or self._obj_dirty:
            redefined, self._redefined = self._redefined, False
            try:
                operation = self._operation
                masked = _source_masked(operation)
                if masked:
                    operation = t.cast('dict', operation)
                    if operation.get('bound_inputs'):
                        self._check_bound_operands()
                    obj = self._resolve_input(operation['overrides'][_source_key(operation)])
                elif self._prev is None:
                    obj = self._obj
                else:
                    obj = self._prev._resolve()
                if (
                    isinstance(obj, ReactiveError)
                    and not (operation or {}).get('process_failures')
                    # Must adopt the shared settle count, or downstream skips the error
                    and not (
                        self._shared is not None and
                        self._method is None and
                        self._shared._method is None
                    )
                ):
                    self._current_ = obj
                    self._skipped = False
                    self._settle_count += 1
                    self._dirty = False
                    return obj
                if obj is Skip or obj is Undefined:
                    if not redefined:
                        self._current_ = Undefined
                    raise Skip
                elif (
                    not masked and self._prev is not None
                    and _settle_state(self._prev)[1] and _settle_state(self._prev)[0] == 0
                ):
                    raise Skip
                elif (
                    self._shared is not None and
                    self._method is None and
                    self._shared._method is None
                ):
                    # If this rx is cloned from an shared input then we make use
                    # of the shared.rx.value to ensure branching pipelines do
                    # not have to recompute the inputs multiple times.
                    shared = self._shared
                    value = shared.rx.value # triggers async resolve
                    if self._is_async and (
                        shared._awaiting or shared._current_task is not None
                    ):
                        # The shared node is still processing, resolve when finished
                        self._lazy_resolve()
                        raise Skip
                    # Returns instead of raising Skip because this path does
                    # resolve to a value, so it must mirror the shared node's
                    # skip state rather than be marked skipped by the handler.
                    self._current_ = value
                    self._skipped = shared._skipped
                    self._settle_count = self._adopted_settle_count = shared._settle_count
                    if self._is_async:
                        # The value was adopted without scheduling a task, so
                        # claim a generation for it. This supersedes a task an
                        # earlier operation may have scheduled and still awaits a resolution.
                        self._resolve_generation += 1
                        self._finished_generation = self._resolve_generation
                    self._dirty = False
                    return self._current_
                generations: dict[t.Any, int] | None
                if masked:
                    # Like a masked argument, the override is not settle-tracked.
                    generations, fresh = None, True
                elif self._prev is None:
                    generations, fresh = {}, False
                elif _upstream_awaiting(self._prev):
                    # Like an argument, a previous node still awaiting an
                    # async result holds a stale value; wait for it to land.
                    raise Skip
                else:
                    count, skipped = _settle_state(self._prev)
                    generations, fresh = {_PREV_GENERATION: count}, not skipped
                if operation:
                    obj = self._eval_operation(obj, operation, generations, fresh)
                    if self._is_async:
                        self._lazy_resolve(obj)
                        if self._finished_generation == self._resolve_generation:
                            # Handle case where async call is resolved synchronously
                            # e.g. when there is no running event loop. _resolve_async
                            # has already settled the node.
                            self._dirty = False
                            return self._current_
                        obj = Skip
                    if obj is Skip:
                        raise Skip
                elif generations and self._nothing_new(generations, fresh):
                    raise Skip
                else:
                    self._input_generations = generations
            except Skip:
                # An async replacement can publish later, after the redefine
                # dispatch. Keep comparing with the last settled value until then.
                if redefined and (_upstream_awaiting(self) or self._awaiting_ref):
                    self._redefined = True
                self._dirty = False
                self._skipped = True
                return self._current_
            except Exception as e:
                if self._error_mode == 'propagate':
                    self._current_ = ReactiveError(e, self)
                    self._dirty = False
                    self._skipped = False
                    self._settle_count += 1
                    return self._current_
                self._error_state = e
                raise e
            if not redefined or not _safe_is_equal(self._current_, obj):
                count = self._settle_count
                if not count and operation and not operation.get('bound_inputs'):
                    self._bound_counts = None
                    self._bound_param_changed = False
                self._settle_count = count + 1
                self._skipped = False
            self._current_ = current = obj
        else:
            current = self._current_
            # A node awaiting an asynchronous result still holds the value it
            # computed from the previous inputs; report it as skipped so it is
            # not propagated as if it were current. Preserve an explicit skip
            # across rereads so a second watcher cannot publish that value.
            self._skipped = self._skipped or self._awaiting
        self._dirty = False
        if self._method:
            # E.g. `pi = dfi.A` leads to `pi._method` equal to `'A'`.
            current = getattr(current, self._method, current)
        if hasattr(current, '__call__'):
            self.__call__.__func__.__doc__ = self.__call__.__doc__
        return current

    def _transform_output(self, obj):
        """Apply custom display handlers before their output."""
        applies = False
        for predicate, (handler, opts) in self._display_handlers.items():
            display_opts = {
                k: v for k, v in self._display_opts.items() if k in opts
            }
            display_opts.update(self._kwargs)
            try:
                applies = predicate(obj, **display_opts)
            except TypeError:
                applies = predicate(obj)
            if applies:
                new = handler(obj, **display_opts)
                if new is not obj:
                    return new
        return obj

    @property
    def _callback(self) -> Callable[..., t.Any]:
        gate = _EqualityGate()
        def evaluate(*args, **kwargs):
            if self._lazy:
                # A callback reads the value, so a lazy node resolves here
                self._resolve()
            out = self._current
            if self._skipped:
                raise Skip
            if self._method:
                out = getattr(out, self._method)
            out = self._transform_output(out)
            if not gate.changed(out):
                raise Skip
            return out
        return _bind_trigger(evaluate, [self])

    def _clone(self, operation=None, copy=False, **kwargs) -> Self:
        # Aliases `self._operation` by identity rather than copying it,
        # which `_operation_siblings()` needs to know about below.
        reuse = operation is None and self._operation is not None
        operation = operation or self._operation
        depth = self._depth + 1
        if copy:
            if any(node._is_async for node in self._upstream()):
                current = self._current_
            else:
                current = self._current
            kwargs = dict(
                self._kwargs, _current=current, method=self._method,
                prev=self._prev, _shared=self, **kwargs
            )
        else:
            kwargs = dict(prev=self, **dict(self._kwargs, **kwargs))
        kwargs = t.cast('dict[str, t.Any]', dict(self._display_opts, **kwargs))
        error_mode = t.cast('str', kwargs.pop('error_mode', self._error_mode))
        if not reuse and operation is not None:
            _warn_bare_async_inputs(*operation.get('args', ()), *(operation.get('kwargs') or {}).values())
        if not reuse and error_mode == 'raise' and operation is not None:
            inputs = (*operation.get('args', ()), *(operation.get('kwargs') or {}).values())
            if any(isinstance(arg, rx) and arg._error_mode == 'propagate' for arg in inputs):
                error_mode = 'propagate'
        label = kwargs.pop('label', self._label)
        if self._lazy and self._root is self and self._shared_obj is None:
            # A function root has not evaluated yet. Leave it dirty so the
            # first read evaluates it instead of the clone doing so.
            self._shared_obj = [_UNEVALUATED]
        if not self._lazy:
            obj = self._obj
        elif self._shared_obj is not None:
            obj = self._shared_obj[0]
        else:
            # A lazy rx wrapping another rx has no shared object; reading
            # _obj here would evaluate the wrapped root, which may be a lazy fn.
            obj = None
        new = type(self)(
            obj, operation=operation, depth=depth, fn=self._fn, lazy=self._lazy,
            _shared_obj=self._shared_obj, _wrapper=self._wrapper,
            error_mode=error_mode, label=label,
            **kwargs
        )
        if reuse and operation is not None:
            siblings = operation.setdefault('_shared_nodes', [])
            if not siblings:
                siblings.append(weakref.ref(self, siblings.remove))
            siblings.append(weakref.ref(new, siblings.remove))
        if copy:
            # The copy holds the value the source had settled to just now.
            new._adopted_settle_count = self._settle_count
        return new

    def __dir__(self):
        resolved = self._peek() if self._lazy else self._current
        known = resolved is not Undefined
        current = resolved
        if self._method:
            current = getattr(current, self._method)
        extras = {attr for attr in dir(current) if not attr.startswith('_')} if known else set()
        # Explicitly list registered but uninstantiated accessors
        accessor_names = {
            name for name, (_, predicate, memoize) in rx._accessors.items()
            if (name not in self.__dict__ or not memoize)
            and (predicate is None or (known and predicate(resolved)))
        }
        try:
            return sorted(set(super().__dir__()) | extras | accessor_names)
        except Exception:
            return sorted(set(dir(type(self))) | set(self.__dict__) | extras | accessor_names)

    def _resolve_accessor(self) -> Self:
        if not self._method:
            # No method is yet set, as in `dfi.A`, so return a copied clone.
            new = self._clone(copy=True)
            new._hidden = True
            return new
        # This is executed when one runs e.g. `dfi.A > 1`, in which case after
        # dfi.A the _method 'A' is set (in __getattribute__) which allows
        # _resolve_accessor to record the attribute access as an operation.
        operation = {
            'fn': getattr,
            'args': (self._method,),
            'kwargs': {},
            'reverse': False
        }
        self._method = None
        new = self._clone(operation)
        new._hidden = True
        return new

    def __getattribute__(self, name):
        # Private names and the namespace never proxy; checking them before
        # reading __dict__ keeps rx's own internal attribute reads cheap.
        if name.startswith('_') or name == 'rx':
            return super().__getattribute__(name)
        self_dict = super().__getattribute__('__dict__')
        if not self_dict.get('_init'):
            return super().__getattribute__(name)
        if self_dict.get('_disposed'):
            super().__getattribute__('_check_disposed')()
        # Class-defined names (e.g. a subclass's properties) never proxy to
        # the value, so serve them without resolving or deferring.
        if name not in rx._accessors and any(name in klass.__dict__ for klass in type(self).__mro__):
            return super().__getattribute__(name)

        current = self_dict['_current_']
        dirty = self_dict['_dirty']
        if self_dict['_lazy']:
            owner = self._peek()
            if name in rx._accessors:
                # An accessor belongs to rx, not the value, so it is never
                # deferred; only a predicate needs the value.
                if owner is Undefined and rx._accessors[name][1] is not None:
                    self._resolve()
                    owner = self_dict['_current_']
                current, dirty = owner, False
            elif owner is not Undefined and not _may_have_attr(owner, name):
                # Like the eager path, so hasattr() and protocol probes
                # (e.g. numpy reductions trying `.min`) see it is missing.
                return super().__getattribute__(name)
            else:
                operation = {'fn': _lazy_getattr, 'args': (name,), 'kwargs': {}}
                return self._clone(operation)

        if dirty:
            self._resolve()
            current = self_dict['_current_']

        # Capture uninstantiated accessor access
        if name in rx._accessors and (name not in self_dict or not rx._accessors[name][2]):
            accessor, predicate, memoize = rx._accessors[name]
            if predicate is None or predicate(current):
                value = accessor(self)
                if memoize:
                    # Bypass __setattr__ (which blocks reassignment of
                    # registered accessor names) to cache the instantiated
                    # accessor directly on the instance.
                    self_dict[name] = value
                return value

        method = self_dict['_method']
        if method:
            current = getattr(current, method)
        # Getting all the public attributes available on the current object,
        # e.g. `sum`, `head`, etc.
        extras = [d for d in dir(current) if not d.startswith('_')]
        if (name in extras or current is Undefined) and name not in super().__dir__():
            new = self._resolve_accessor()
            new._hidden = False
            # Setting the method name for a potential use later by e.g. an
            # operator or method, as in `dfi.A > 2`. or `dfi.A.max()`
            new._method = name
            try:
                new.__doc__ = getattr(current, name).__doc__
            except Exception:
                pass
            return new
        return super().__getattribute__(name)

    def __call__(self, *args, **kwargs):
        new = self._clone(copy=True)
        new._hidden = True
        method = new._method or '__call__'
        if method == '__call__' and self._depth == 0 and not hasattr(self._current, '__call__') and not self._lazy:
            return self.set_display(*args, **kwargs)

        if method in rx._method_handlers:
            handler = rx._method_handlers[method]
            method = handler(self)
            callee = None
        elif new._method:
            callee = getattr(new._current_, new._method, None)
        elif self._lazy:
            callee = self._peek()
        else:
            callee = new._current_
        new._method = None
        kwargs = dict(kwargs)
        operation = {
            'fn': method,
            'args': args,
            'kwargs': kwargs,
            'reverse': False,
            'process_failures': self._process_failures,
        }
        if _is_async_fn(callee):
            operation['async'] = True
        return new._clone(operation)

    #----------------------------------------------------------------
    # rx pipeline APIs
    #----------------------------------------------------------------

    def __array_ufunc__(self, ufunc, method, *args, **kwargs) -> Self:
        new = self._resolve_accessor()
        operation = {
            'fn': getattr(ufunc, method),
            'args': args[1:],
            'kwargs': kwargs,
            'reverse': False
        }
        return new._clone(operation)

    def _apply_operator(
        self, operator: Callable, *args, reverse: bool = False, process_failures=False,
        **kwargs
    ) -> Self:
        new = self._resolve_accessor()
        operation = {
            'fn': operator,
            'args': args,
            'kwargs': kwargs,
            'reverse': reverse
        }
        operation['process_failures'] = process_failures
        return new._clone(operation)

    # Builtin functions

    def __abs__(self):
        return self._apply_operator(abs)

    def __str__(self):  # type: ignore[bad-override]
        return self._apply_operator(str)

    def __round__(self, ndigits=None):
        args = () if ndigits is None else (ndigits,)
        return self._apply_operator(round, *args)

    # Unary operators
    def __ceil__(self):
        return self._apply_operator(math.ceil)
    def __floor__(self):
        return self._apply_operator(math.floor)
    def __invert__(self):
        return self._apply_operator(operator.inv)
    def __neg__(self):
        return self._apply_operator(operator.neg)
    def __pos__(self):
        return self._apply_operator(operator.pos)
    def __trunc__(self):
        return self._apply_operator(math.trunc)

    # Binary operators
    def __add__(self, other):
        return self._apply_operator(operator.add, other)
    def __and__(self, other):
        return self._apply_operator(operator.and_, other)
    def __contains_(self, other):
        return self._apply_operator(operator.contains, other)
    def __divmod__(self, other):
        return self._apply_operator(divmod, other)
    def __eq__(self, other):  # type: ignore[bad-override]
        return self._apply_operator(operator.eq, other)
    def __floordiv__(self, other):
        return self._apply_operator(operator.floordiv, other)
    def __ge__(self, other):
        return self._apply_operator(operator.ge, other)
    def __gt__(self, other):
        return self._apply_operator(operator.gt, other)
    def __le__(self, other):
        return self._apply_operator(operator.le, other)
    def __lt__(self, other):
        return self._apply_operator(operator.lt, other)
    def __lshift__(self, other):
        return self._apply_operator(operator.lshift, other)
    def __matmul__(self, other):
        return self._apply_operator(operator.matmul, other)
    def __mod__(self, other):
        return self._apply_operator(operator.mod, other)
    def __mul__(self, other):
        return self._apply_operator(operator.mul, other)
    def __ne__(self, other):  # type: ignore[bad-override]
        return self._apply_operator(operator.ne, other)
    def __or__(self, other):
        return self._apply_operator(operator.or_, other)
    def __rshift__(self, other):
        return self._apply_operator(operator.rshift, other)
    def __pow__(self, other):
        return self._apply_operator(operator.pow, other)
    def __sub__(self, other):
        return self._apply_operator(operator.sub, other)
    def __truediv__(self, other):
        return self._apply_operator(operator.truediv, other)
    def __xor__(self, other):
        return self._apply_operator(operator.xor, other)

    # Reverse binary operators
    def __radd__(self, other):
        return self._apply_operator(operator.add, other, reverse=True)
    def __rand__(self, other):
        return self._apply_operator(operator.and_, other, reverse=True)
    def __rdiv__(self, other):
        return self._apply_operator(operator.truediv, other, reverse=True)
    def __rdivmod__(self, other):
        return self._apply_operator(divmod, other, reverse=True)
    def __rfloordiv__(self, other):
        return self._apply_operator(operator.floordiv, other, reverse=True)
    def __rlshift__(self, other):
        return self._apply_operator(operator.lshift, other, reverse=True)
    def __rmod__(self, other):
        return self._apply_operator(operator.mod, other, reverse=True)
    def __rmul__(self, other):
        return self._apply_operator(operator.mul, other, reverse=True)
    def __ror__(self, other):
        return self._apply_operator(operator.or_, other, reverse=True)
    def __rpow__(self, other):
        return self._apply_operator(operator.pow, other, reverse=True)
    def __rsub__(self, other):
        return self._apply_operator(operator.sub, other, reverse=True)
    def __rtruediv__(self, other):
        return self._apply_operator(operator.truediv, other, reverse=True)
    def __rxor__(self, other):
        return self._apply_operator(operator.xor, other, reverse=True)

    def __getitem__(self, other):
        return self._apply_operator(operator.getitem, other)

    def __iter__(self):
        if isinstance(self._current, Iterator):
            while True:
                try:
                    new = self._apply_operator(next)
                    new.rx.value
                except RuntimeError:
                    break
                yield new
            return
        elif not isinstance(self._current, Iterable):
            if self._lazy:
                raise RuntimeError(
                    "Lazy rx expressions must be resolved before being iterated over. "
                    "Access the current value using .rx.value before iterating."
                )
            else:
                raise TypeError(f'Cannot unpack non-iterable {type(self._current).__name__} object.')
        elif not isinstance(self._current, Sized):
            raise TypeError(f'cannot determine length of {type(self._current).__name__} object.')
        items = self._apply_operator(list)
        for i in range(len(self._current)):
            yield items[i]

    def __bool__(self):
        # Implemented otherwise truth value testing (e.g. if rx: ...)
        # defers to __len__ which raises an error.
        return True

    def __len__(self):
        raise TypeError(
            'len(<rx_obj>) is not supported. Use `<rx_obj>.rx.len()` to '
            'obtain the length as a reactive expression, or '
            '`len(<rx_obj>.rx.value)` to obtain the length of the underlying '
            'expression value.'
        )

    def _resolve_as_input(self):
        """Return a settled input's held value even if its last update was skipped.

        A sibling may have changed. Leave it to the caller to decide whether
        to skip the whole operation, but never pass on an in-flight value.
        """
        if (_awaiting_nodes or self._settle_ref_params) and (self._settling or _upstream_awaiting(self)):
            raise Skip
        value = self._resolve()
        if value is Skip or value is Undefined:
            raise Skip
        if (_awaiting_nodes or self._settle_ref_params) and (self._settling or _upstream_awaiting(self)):
            raise Skip
        if self._skipped:
            if self._settle_count == self._adopted_settle_count == 0:
                raise Skip
            if self._method:
                return getattr(self._current_, self._method, self._current_)
        return value

    def _resolve_input(self, arg):
        if isinstance(arg, rx):
            return arg._resolve_as_input()
        if isinstance(arg, (list, tuple, dict, slice, set)) and any(
            ref._settling or _upstream_awaiting(ref) for ref in _iter_rx(arg)
        ):
            raise Skip
        val = _resolve_operand(arg, as_input=True)
        if val is Skip or val is Undefined:
            raise Skip
        return val

    def _active_inputs(self):
        operation = self._operation
        if self._prev is None:
            yield from self._fn_inputs
        elif not _source_masked(operation):
            yield self._prev
        if operation is None:
            return
        overrides = operation.get('overrides') or {}
        yield from (dep for key, dep in self._operation_inputs if key not in overrides)
        if overrides:
            yield from resolve_ref(overrides, recursive=True, flat=False)

    def _check_bound_operands(self):
        # Resolving an operand can call user code. Compare its inputs before
        # making that call, including siblings outside the bound function.
        if self._bound_counts is not None or self._bound_param_changed:
            self._check_bound_inputs()
        counts = {}
        for dep in self._active_inputs():
            if isinstance(dep, rx):
                dep._resolve_as_input()
                counts[id(dep)] = _settle_state(dep)[0]
        if counts == self._input_generations:
            raise Skip
        self._input_generations = counts

    def _track_container(self, target, key, generations, fresh):
        for i, leaf in enumerate(_iter_leaves(target, include_sets=False)):
            if isinstance(leaf, rx):
                count, skipped = _settle_state(leaf)
                generations[key, i] = count
                fresh = fresh or not skipped
            elif isinstance(leaf, set) or _untracked_reference(leaf):
                return None, fresh
        return generations, fresh

    def _nothing_new(self, generations, fresh):
        """Avoid publishing an all-skipped first evaluation."""
        if self._input_generations is None:
            return not fresh
        return generations == self._input_generations

    def _eval_operation(self, obj, operation, generations, fresh):
        if operation['fn'] is _collect_marker:
            return self._eval_collect(operation)
        fn, args, kwargs = operation['fn'], operation['args'], operation['kwargs']
        bound_inputs = operation.get('bound_inputs')
        if bound_inputs:
            # A masked source was checked before resolving its override.
            if generations is not None:
                self._check_bound_operands()
            generations = None
        elif generations is not None and _untracked_reference(fn):
            generations = None
        # Resolving an override in its input's place is what lets it mask an
        # input that failed or never arrived (see .rx.overrides).
        overrides = operation.get('overrides') or {}
        process_failures = operation.get('process_failures')
        resolved_args = []
        for i, arg in enumerate(args):
            key = _arg_key(operation, i)
            overridden = key in overrides
            target = overrides[key] if overridden else arg
            val = self._resolve_input(target)
            if isinstance(val, ReactiveError) and not process_failures:
                self._input_generations = None
                return val
            if generations is not None:
                if overridden:
                    generations = None
                elif isinstance(target, rx):
                    count, skipped = _settle_state(target)
                    generations[i] = count
                    fresh = fresh or not skipped
                elif isinstance(target, (list, tuple, dict, slice)):
                    generations, fresh = self._track_container(target, i, generations, fresh)
                elif _untracked_reference(target):
                    generations = None
            resolved_args.append(val)
        resolved_kwargs = {}
        for k, arg in kwargs.items():
            overridden = k in overrides
            target = overrides[k] if overridden else arg
            val = self._resolve_input(target)
            if isinstance(val, ReactiveError) and not process_failures:
                self._input_generations = None
                return val
            if generations is not None:
                if overridden:
                    generations = None
                elif isinstance(target, rx):
                    count, skipped = _settle_state(target)
                    generations[k] = count
                    fresh = fresh or not skipped
                elif isinstance(target, (list, tuple, dict, slice)):
                    generations, fresh = self._track_container(target, k, generations, fresh)
                elif _untracked_reference(target):
                    generations = None
            resolved_kwargs[k] = val
        if generations and self._nothing_new(generations, fresh):
            raise Skip
        token = _current_node.set(self)
        try:
            if isinstance(fn, str):
                obj = getattr(obj, fn)(*resolved_args, **resolved_kwargs)
            elif operation.get('reverse'):
                obj = fn(resolved_args[0], obj, *resolved_args[1:], **resolved_kwargs)
            else:
                obj = fn(obj, *resolved_args, **resolved_kwargs)
        finally:
            _current_node.reset(token)
        if not bound_inputs:
            self._input_generations = generations
        return obj

    def _eval_collect(self, operation):
        """
        Resolve each `collect` input independently instead of skipping the
        whole node while any one input is unsettled.
        """
        args, kwargs = operation['args'], operation['kwargs']
        overrides = operation.get('overrides') or {}
        previous = self._current_
        prev_args = previous.args if isinstance(previous, Collected) else ()
        prev_kwargs = previous.kwargs if isinstance(previous, Collected) else {}

        def resolve_one(key, arg, prev_val):
            arg = overrides[key] if key in overrides else arg
            try:
                val = self._resolve_input(arg)
            except Skip:
                # Not ready; keep the slot's previous value (or Undefined).
                return prev_val
            except Exception as e:
                if self._error_mode != 'propagate':
                    raise
                return ReactiveError(e, self)
            if isinstance(val, ReactiveError) and self._error_mode != 'propagate':
                raise val.exception  # upstream propagated; this node doesn't
            return val

        new_args = tuple(
            resolve_one(i, arg, prev_args[i] if i < len(prev_args) else Undefined)
            for i, arg in enumerate(args)
        )
        new_kwargs = {
            k: resolve_one(k, arg, prev_kwargs.get(k, Undefined))
            for k, arg in kwargs.items()
        }
        if (
            isinstance(previous, Collected)
            and len(new_args) == len(prev_args)
            and all(map(_safe_is_equal, new_args, prev_args))
            and new_kwargs.keys() == prev_kwargs.keys()
            and all(_safe_is_equal(v, prev_kwargs[k]) for k, v in new_kwargs.items())
        ):
            raise Skip  # nothing changed; don't republish the same value
        # A read-only view, so a watcher mutating a slot in place (a user
        # error) can't corrupt the previous-value fallback above.
        return Collected(args=new_args, kwargs=MappingProxyType(new_kwargs))

    def __setattr__(self, name, value):
        # Setting value instead of rx.value is a common user mistake.
        # They are more but we don't want to restrict __setattr__ too much
        # so only catch value and registered accessor names, for now.
        if name == "value":
            raise AttributeError(
                "'rx' has no attribute 'value', try "
                "'<reactive_expr>.rx.value = <val>'."
            )
        elif name in rx._accessors:
            raise AttributeError(
                f"{name!r} is a registered accessor and cannot be "
                "reassigned; did you mean to set an attribute on the "
                "node's value?"
            )
        super().__setattr__(name, value)


def _iter_rx(value: t.Any) -> Iterator[rx]:
    """
    Yield the reactive expressions nested anywhere inside a reference.

    Mirrors the containers ``resolve_value`` descends into, so an ``rx`` used
    as an operation argument is found wherever ``resolve_value`` would find it.
    """
    for item in _iter_leaves(value):
        if isinstance(item, rx):
            yield item


if sys.version_info >= (3, 14):
    import annotationlib

    # Annotations are irrelevant here and evaluating them can raise, e.g. on
    # names only imported under TYPE_CHECKING.
    _signature = partial(inspect.signature, annotation_format=annotationlib.Format.FORWARDREF)
else:
    _signature = inspect.signature


def _lazy_getattr(obj, name):
    # A dedicated function rather than getattr, so _peek can recognise
    # attribute lookups by identity.
    return getattr(obj, name)


def _may_have_attr(obj, attr):
    """Whether ``obj`` may have ``attr``, without running any of its code."""
    try:
        inspect.getattr_static(obj, attr)
    except AttributeError:
        return hasattr(type(obj), '__getattr__')
    return True


def _is_async_operation(operation: dict[str, t.Any]) -> bool:
    """
    Whether an operation produces an awaitable or (async) generator, either
    because its fn is async or because it calls an async function.
    """
    return operation.get('async', False) or _is_async_fn(operation['fn'])


def _held_as_value(fn: t.Any) -> bool:
    """
    Whether rx keeps a bare coroutine or generator function as a value,
    because it cannot be called without arguments to resolve it.
    """
    if hasattr(fn, '_dinfo') or not _is_async_fn(fn):
        return False
    try:
        sig = _signature(fn)
    except (TypeError, ValueError):
        return False
    return any(
        p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)
        for p in sig.parameters.values()
    )


def _resolve_operand(value: t.Any, as_input: bool = False) -> t.Any:
    """
    ``resolve_value`` for rx inputs, keeping functions that require
    arguments as values instead of calling them.
    """
    if as_input and isinstance(value, rx):
        return value._resolve_as_input()
    if isinstance(value, (list, tuple)):
        return type(value)(_resolve_operand(v, as_input) for v in value)
    elif isinstance(value, dict):
        return type(value)((_resolve_operand(k, as_input), _resolve_operand(v, as_input)) for k, v in value.items())
    elif isinstance(value, slice):
        return slice(
            _resolve_operand(value.start, as_input),
            _resolve_operand(value.stop, as_input),
            _resolve_operand(value.step, as_input)
        )
    if _held_as_value(transform_reference(value)):
        return value
    return resolve_value(value, recursive=False)


def _warn_bare_async_inputs(*values: t.Any) -> None:
    """
    Warn about bare coroutine and generator functions an rx operation would
    call, descending into the containers ``resolve_value`` descends into.
    """
    for value in values:
        if isinstance(value, rx):
            continue
        elif isinstance(value, (list, tuple)):
            _warn_bare_async_inputs(*value)
        elif isinstance(value, dict):
            _warn_bare_async_inputs(*value.keys(), *value.values())
        elif isinstance(value, slice):
            _warn_bare_async_inputs(value.start, value.stop, value.step)
        elif _is_bare_async_ref(value := transform_reference(value)) and not _held_as_value(value):
            _warn_bare_async_ref(value, operand=True)


def _iter_leaves(value: t.Any, include_sets: bool = True) -> Iterator[t.Any]:
    if isinstance(value, dict):
        value = chain.from_iterable(value.items())
    elif isinstance(value, slice):
        value = (value.start, value.stop, value.step)
    elif not isinstance(value, (list, tuple)) and not (include_sets and isinstance(value, set)):
        yield value
        return
    for item in value:
        yield from _iter_leaves(item, include_sets)


def _operation_values(operation: dict) -> Iterator[tuple[int | str | None, t.Any]]:
    yield None, operation['fn']
    for i, arg in enumerate(operation.get('args', ())):
        for value in _iter_leaves(arg):
            yield _arg_key(operation, i), value
    for key, arg in operation.get('kwargs', {}).items():
        for value in _iter_leaves(arg):
            yield key, value


def _dependency_inputs(value: t.Any) -> Iterator[Parameter | rx]:
    """Walk the raw bind/depends arguments, stopping at an rx boundary."""
    if isinstance(value, (Parameter, rx)):
        yield value
        return
    ref = transform_reference(value)
    info = getattr(ref, '_dinfo', None)
    if isinstance(ref, Parameter):
        yield ref
    elif info is None:
        return
    elif (owner := get_method_owner(ref)) is not None and isinstance(owner, Parameterized):
        yield from (dep.pobj for dep in owner.param._method_dependencies(ref.__name__))
    elif not isinstance(info, _LiveDependencyInfo):
        yield from resolve_ref(ref)
    elif isinstance(info.refs, _RxRefs):
        yield info.refs.raw['__node']
    else:
        for arg in chain(info.args, info.refs.raw.values()):
            if isinstance(arg, str):
                yield from _resolve_dep(ref, arg)
            else:
                yield from _dependency_inputs(arg)


def _expand_inputs(inputs: Iterable[Parameter | rx]) -> Iterator[Parameter]:
    for dep in inputs:
        if isinstance(dep, rx):
            yield from dep._params
            yield dep._ensure_override_channel().param.value
        else:
            yield dep


class _RxRefs(_FlatRefs):
    """The override channel must be visible even before the first override."""

    __slots__ = ()

    def parameters(self):
        node = self.raw['__node']
        return [*node._params, node._ensure_override_channel().param.value]

    def _dynamic(self):
        return False

    def _flatten(self):
        return {f'__arg{i}': p for i, p in enumerate(self.parameters())}, False


def _rx_transform(obj):
    if not isinstance(obj, rx):
        return obj
    binding = obj._ref_binding
    if binding is not None:
        return binding
    def resolve(*_):
        value = obj.rx.value
        if obj._skipped or value is Skip or value is Undefined:
            raise Skip
        return value
    binding = bind(resolve, process_failures=True)
    info = t.cast('t.Any', binding)._dinfo
    info['kw'] = info.refs = _RxRefs({'__node': obj})
    obj._ref_binding = binding
    return binding

register_reference_transform(_rx_transform)
