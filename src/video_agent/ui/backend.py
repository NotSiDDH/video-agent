"""Qt <-> asyncio bridge.

All long-running work (agent runs, renders, media import/analysis, network
calls) executes on a dedicated asyncio event loop thread. Results and UI
callbacks are marshalled back to the Qt main thread through a queued signal,
so widgets are only ever touched from the GUI thread and the window never
freezes.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot

from ..cancellation import OperationCancelled


class _Dispatcher(QObject):
    """Lives on the main thread; executes callables posted from any thread."""

    invoke = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.invoke.connect(self._run, Qt.QueuedConnection)

    @Slot(object)
    def _run(self, fn: Callable[[], None]) -> None:
        try:
            fn()
        except RuntimeError as exc:  # widget deleted while queued call was in flight
            if "already deleted" not in str(exc).lower():
                traceback.print_exc()
        except Exception:
            traceback.print_exc()


class AsyncWorker(QThread):
    """Background thread running an asyncio event loop."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.loop = asyncio.new_event_loop()
        self.dispatcher = _Dispatcher()
        self._ready = threading.Event()

    def run(self) -> None:  # noqa: D401
        asyncio.set_event_loop(self.loop)
        self._ready.set()
        try:
            self.loop.run_forever()
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(self.loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            except Exception:  # pragma: no cover - best-effort loop teardown
                pass
            self.loop.close()

    def ensure_started(self) -> None:
        if not self.isRunning():
            self.start()
            self._ready.wait(5.0)

    def submit(
        self,
        coro,
        *,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        on_cancelled: Callable[[], None] | None = None,
    ) -> concurrent.futures.Future:
        """Schedule ``coro`` on the worker loop; callbacks fire on the Qt main thread."""
        self.ensure_started()
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)

        def _callback(fut: concurrent.futures.Future) -> None:
            try:
                result = fut.result()
            except (asyncio.CancelledError, OperationCancelled):
                if on_cancelled is not None:
                    self.dispatcher.invoke.emit(on_cancelled)
                return
            except Exception as exc:  # noqa: BLE001 - delivered to the UI callback
                if on_error is not None:
                    self.dispatcher.invoke.emit(lambda exc=exc: on_error(exc))
                else:
                    traceback.print_exception(type(exc), exc, exc.__traceback__)
                return
            if on_done is not None:
                self.dispatcher.invoke.emit(lambda result=result: on_done(result))

        future.add_done_callback(_callback)
        return future

    def post(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the Qt main thread (safe to call from the worker loop)."""
        self.dispatcher.invoke.emit(fn)

    def shutdown(self) -> None:
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
        if self.isRunning():
            self.wait(6000)
