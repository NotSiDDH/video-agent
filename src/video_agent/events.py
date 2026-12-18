"""Lightweight, UI-agnostic event bus."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

Event = dict[str, Any]
EventCallback = Callable[[Event], None]


class EventBus:
    """Thread-safe publish/subscribe used by the agent, tools and UI bridge."""

    def __init__(self) -> None:
        self._subscribers: list[EventCallback] = []
        self._lock = threading.Lock()
        self.recent: list[Event] = []

    def subscribe(self, callback: EventCallback) -> Callable[[], None]:
        with self._lock:
            self._subscribers.append(callback)

        def _unsubscribe() -> None:
            with self._lock:
                if callback in self._subscribers:
                    self._subscribers.remove(callback)

        return _unsubscribe

    def emit(self, event_type: str, **payload: Any) -> Event:
        event: Event = {"type": event_type, "ts": time.time(), **payload}
        with self._lock:
            subscribers = list(self._subscribers)
            self.recent.append(event)
            if len(self.recent) > 500:
                del self.recent[:-300]
        for callback in subscribers:
            try:
                callback(event)
            except Exception:
                # A broken listener must never take down an edit job.
                continue
        return event
