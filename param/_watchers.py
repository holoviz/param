"""Watcher helpers."""
from __future__ import annotations

import functools
import typing as t
import weakref

if t.TYPE_CHECKING:
    from .parameterized import Parameterized, Watcher


async def _noop_coro() -> None:
    return None


def _dead_ref() -> None:
    return None


class _WeakMethodCall:
    """
    Call a method on an instance that is only held weakly.

    Used for ``depends(watch=True)`` watchers registered on another
    object, so that object does not keep the instance alive. Once the
    instance is collected its ``watcher`` is removed. Such watchers are
    left out when the watched object is pickled or copied.
    """

    __slots__ = ('__weakref__', '_is_async', '_name', '_ref', 'watcher')

    def __init__(self, obj: Parameterized | None, name: str, is_async: bool):
        self._ref = _dead_ref if obj is None else weakref.ref(obj, self._release)
        self._name = name
        self._is_async = is_async
        self.watcher: Watcher | None = None

    def _release(self, ref: weakref.ref) -> None:
        watcher, self.watcher = self.watcher, None
        if watcher is not None:
            watcher.remove()

    def __call__(self) -> t.Any:
        inst = self._ref()
        if inst is None:
            return _noop_coro() if self._is_async else None
        return getattr(inst, self._name)()

    def __reduce__(self):
        # Never serialize the observing instance along with the watched object.
        return (_WeakMethodCall, (None, self._name, self._is_async))


def _is_weak_watcher(watcher: Watcher) -> bool:
    fn = watcher.fn
    return isinstance(fn, functools.partial) and isinstance(fn.keywords.get('function'), _WeakMethodCall)


def _drop_weak_watchers(watchers: dict[str, list[Watcher]]) -> dict[str, list[Watcher]]:
    return {
        what: [w for w in ws if not _is_weak_watcher(w)]
        for what, ws in watchers.items()
    }
