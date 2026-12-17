"""Publish-subscribe and data-pipeline event bus."""

from __future__ import annotations

import inspect
import logging
from collections import defaultdict
from typing import Any, Callable

logger = logging.getLogger(__name__)


class EventBus:
    """Lightweight synchronous event bus supporting pub/sub and transform pipelines."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[Callable[..., Any]]] = defaultdict(list)

    def subscribe(self, event_name: str, callback: Callable[..., Any]) -> None:
        """Register a callback for ``event_name`` if not already subscribed."""
        callbacks = self._subscribers[event_name]
        if callback not in callbacks:
            callbacks.append(callback)

    def unsubscribe(self, event_name: str, callback: Callable[..., Any]) -> None:
        """Remove a previously registered callback for ``event_name``."""
        callbacks = self._subscribers.get(event_name)
        if callbacks and callback in callbacks:
            callbacks.remove(callback)

    def publish(self, event_name: str, data: Any = None) -> None:
        """Notify all subscribers of ``event_name`` with ``data``."""
        for callback in list(self._subscribers.get(event_name, ())):
            try:
                callback(data)
            except Exception:
                logger.exception("Error in subscriber %r for event %r", callback, event_name)

    def pipeline(self, event_name: str, data: Any, raw: Any = None) -> Any:
        """Pass ``data`` sequentially through all subscribers for ``event_name``.

        Subscribers may accept ``(data)`` or ``(data, raw)``. Each subscriber's
        return value (when not ``None``) becomes the input ``data`` for the next.
        """
        current = data
        for callback in list(self._subscribers.get(event_name, ())):
            try:
                sig = inspect.signature(callback)
                accepts_var_args = any(
                    p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
                    for p in sig.parameters.values()
                )
                positional_count = sum(
                    1
                    for p in sig.parameters.values()
                    if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                )
                if accepts_var_args or positional_count >= 2:
                    result = callback(current, raw)
                else:
                    result = callback(current)
                if result is not None:
                    current = result
            except Exception:
                logger.exception("Error in pipeline stage %r for event %r", callback, event_name)
        return current
