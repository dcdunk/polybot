from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any, Callable, Coroutine

logger = logging.getLogger(__name__)

# Type alias for async event handlers
EventHandler = Callable[..., Coroutine[Any, Any, None]]


class EventBus:
    """Simple async publish/subscribe event bus.

    Decouples data ingestion from detection from execution.
    Handlers are called concurrently via asyncio.gather.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)

    def subscribe(self, event_type: str, handler: EventHandler) -> None:
        """Register a handler for an event type."""
        self._handlers[event_type].append(handler)

    def unsubscribe(self, event_type: str, handler: EventHandler) -> None:
        """Remove a handler for an event type."""
        handlers = self._handlers.get(event_type, [])
        if handler in handlers:
            handlers.remove(handler)

    async def publish(self, event_type: str, data: Any = None) -> None:
        """Publish an event to all registered handlers.

        Handlers are called concurrently. Exceptions in individual
        handlers are logged but do not prevent other handlers from running.
        """
        handlers = self._handlers.get(event_type, [])
        if not handlers:
            return

        tasks = [self._safe_call(h, data) for h in handlers]
        await asyncio.gather(*tasks)

    async def _safe_call(self, handler: EventHandler, data: Any) -> None:
        """Call a handler, catching and logging any exceptions."""
        try:
            await handler(data)
        except Exception:
            logger.exception(
                "Event handler %s raised an exception",
                handler.__qualname__,
            )
