"""Cooperative cancellation primitives shared by the agent, tools and UI."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable


class OperationCancelled(Exception):
    """Raised when a long-running operation is stopped by the user."""


class CancellationToken:
    """A thread-safe cancellation flag with optional callbacks.

    Tokens are intentionally simple: async tasks and worker threads poll
    :attr:`cancelled`, while subprocess wrappers register callbacks that
    terminate running child processes immediately.
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        self._callbacks: list[Callable[[], None]] = []
        self._lock = threading.Lock()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        if self._event.is_set():
            return
        self._event.set()
        with self._lock:
            callbacks = list(self._callbacks)
        for callback in callbacks:
            try:
                callback()
            except Exception:  # pragma: no cover - defensive cleanup
                pass

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise OperationCancelled("Operation cancelled")

    def on_cancel(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register a callback. Returns a function that unregisters it."""
        with self._lock:
            self._callbacks.append(callback)
        if self._event.is_set():
            try:
                callback()
            except Exception:  # pragma: no cover
                pass

        def _remove() -> None:
            with self._lock:
                if callback in self._callbacks:
                    self._callbacks.remove(callback)

        return _remove

    def reset(self) -> None:
        self._event.clear()

    async def wait_cancelled(self) -> None:
        while not self._event.is_set():
            await asyncio.sleep(0.05)

    async def sleep(self, seconds: float) -> None:
        """Sleep, waking early if cancelled."""
        step = 0.05
        remaining = max(0.0, seconds)
        while remaining > 0:
            self.raise_if_cancelled()
            await asyncio.sleep(min(step, remaining))
            remaining -= step
        self.raise_if_cancelled()

    async def run(self, awaitable: Awaitable) -> object:
        """Await something while rejecting as soon as cancellation fires."""
        task = asyncio.ensure_future(awaitable)
        cancel_task = asyncio.ensure_future(self.wait_cancelled())
        done, pending = await asyncio.wait(
            {task, cancel_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for p in pending:
            p.cancel()
        if cancel_task in done and task not in done:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            raise OperationCancelled("Operation cancelled")
        return await task
