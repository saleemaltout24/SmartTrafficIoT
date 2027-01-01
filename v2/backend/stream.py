"""Server-only WebSocket stream of the committed SQLite read model (§8)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import suppress
from threading import Condition
from time import monotonic

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from v2.shared import config as c
from v2.shared import types as t
from v2.shared.validation import RUN, matches

from .store import read_frame, read_run, read_transaction

HEARTBEAT_S = 2.0
SEND_TIMEOUT_S = 1.5
MAX_BACKLOG = 60
SHUTDOWN_WAIT_S = 6.0
MAX_BATCH_SEND_S = 3.0


class _UnknownRun(Exception):
    pass


class _SlowConsumer(Exception):
    pass


class StreamHub:
    """Cross-thread wakeups only; frames are never cached or pushed by the writer."""

    def __init__(self) -> None:
        self._condition = Condition()
        self._listeners: dict[asyncio.Event, asyncio.AbstractEventLoop] = {}
        self._closing = False

    @property
    def closing(self) -> bool:
        with self._condition:
            return self._closing

    def subscribe(self) -> asyncio.Event | None:
        with self._condition:
            if self._closing:
                return None
            signal = asyncio.Event()
            self._listeners[signal] = asyncio.get_running_loop()
            return signal

    def unsubscribe(self, signal: asyncio.Event) -> None:
        with self._condition:
            self._listeners.pop(signal, None)
            self._condition.notify_all()

    def notify(self) -> None:
        with self._condition:
            listeners = list(self._listeners.items())
        for signal, loop in listeners:
            # The coordinator runs in another thread. A dead client loop is harmless.
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(signal.set)

    def begin_shutdown(self) -> None:
        with self._condition:
            self._closing = True
        self.notify()

    def wait_empty(self, timeout: float = SHUTDOWN_WAIT_S) -> bool:
        with self._condition:
            return self._condition.wait_for(
                lambda: not self._listeners, timeout=timeout
            )


def _read_batch(
    path: str, run_id: str, last: int | None
) -> tuple[t.RunInfo, list[t.Frame]]:
    """Pin the terminal metadata and frame batch in the same read transaction."""
    if not RUN.fullmatch(run_id):
        raise _UnknownRun
    with read_transaction(path) as db:
        run = read_run(db, run_id)
        if run is None:
            raise _UnknownRun
        info, _ = run
        if last is None:
            latest = read_frame(db, run_id)
            return info, [] if latest is None else [latest]
        ticks = [
            row[0]
            for row in db.execute(
                "SELECT tick FROM ticks WHERE run_id=? AND tick>? ORDER BY tick LIMIT ?",
                (run_id, last, MAX_BACKLOG + 1),
            )
        ]
        if len(ticks) > MAX_BACKLOG or any(
            tick != last + i + 1 for i, tick in enumerate(ticks)
        ):
            raise _SlowConsumer
        frames = []
        for tick in ticks:
            frame = read_frame(db, run_id, tick)
            if frame is None:  # Should be impossible in this pinned transaction.
                raise _SlowConsumer
            frames.append(frame)
        return info, frames


async def _send(socket: WebSocket, message: t.StreamMessage) -> None:
    if not matches(message, t.StreamMessage):
        raise ValueError("Invalid committed stream record")
    text = json.dumps(
        message, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    try:
        await asyncio.wait_for(socket.send_text(text), timeout=SEND_TIMEOUT_S)
    except TimeoutError:
        raise _SlowConsumer from None


async def _close(socket: WebSocket, code: int) -> None:
    with suppress(TimeoutError, WebSocketDisconnect, RuntimeError, OSError):
        await asyncio.wait_for(socket.close(code=code), timeout=SEND_TIMEOUT_S)


async def serve_stream(
    socket: WebSocket, path: str, run_id: str, hub: StreamHub
) -> None:
    origin = socket.headers.get("origin")
    if origin is not None and origin != c.UI_ORIGIN:
        # Reject the browser handshake; do not authorize another origin.
        await socket.close(code=1008)
        return
    await socket.accept()
    signal = hub.subscribe()
    if signal is None:
        await _close(socket, 1013)
        return
    receive = asyncio.create_task(socket.receive())
    last: int | None = (
        None  # First read uses latest; then read each strictly newer commit.
    )
    heartbeat_at = monotonic() + HEARTBEAT_S
    shutdown_rechecked = False
    try:
        while True:
            if receive.done():
                message = receive.result()
                if message["type"] != "websocket.disconnect":
                    await _close(socket, 1008)  # No client commands over this stream.
                return
            # Clear before reading: a commit during/after the DB read wakes the loop.
            signal.clear()
            info, frames = await run_in_threadpool(_read_batch, path, run_id, last)
            if last is None and not frames:
                last = -1
            batch_started = monotonic()
            for frame in frames:
                if monotonic() - batch_started > MAX_BATCH_SEND_S:
                    raise _SlowConsumer
                if receive.done():
                    message = receive.result()
                    if message["type"] != "websocket.disconnect":
                        await _close(socket, 1008)
                    return
                await _send(socket, {"v": 2, "type": "frame", "data": frame})
                last = frame["tick"]
                heartbeat_at = monotonic() + HEARTBEAT_S
            if info["state"] in ("finished", "failed"):
                await _send(socket, {"v": 2, "type": "finished", "data": info})
                await _close(socket, 1000)
                return
            if hub.closing:
                # A read may have pinned running metadata just before Store.finish.
                # Re-read once after the shutdown signal before deciding it failed.
                if not shutdown_rechecked:
                    shutdown_rechecked = True
                    continue
                await _close(socket, 1013)
                return
            now = monotonic()
            if now >= heartbeat_at:
                await _send(
                    socket,
                    {
                        "v": 2,
                        "type": "heartbeat",
                        "run_id": run_id,
                        "last_tick": last if last is not None and last >= 0 else None,
                    },
                )
                heartbeat_at = monotonic() + HEARTBEAT_S
            # Wait for a coordinator notification, a disconnect, or the next
            # heartbeat. The heartbeat also polls terminal metadata if no
            # commit notification accompanies Store.finish().
            wake = asyncio.create_task(signal.wait())
            try:
                await asyncio.wait(
                    (wake, receive),
                    timeout=max(0.0, heartbeat_at - monotonic()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                wake.cancel()
                with suppress(asyncio.CancelledError):
                    await wake
    except _UnknownRun:
        await _close(socket, 4404)
    except (_SlowConsumer, sqlite3.Error, ValueError, OSError):
        await _close(socket, 1013)
    except (WebSocketDisconnect, RuntimeError):
        # Client already disconnected or server transport has been closed.
        pass
    finally:
        receive.cancel()
        with suppress(
            asyncio.CancelledError, WebSocketDisconnect, RuntimeError, OSError
        ):
            await receive
        hub.unsubscribe(signal)


def register_stream(app: FastAPI, path: str, hub: StreamHub) -> None:
    @app.websocket(c.API_PREFIX + "/runs/{run_id}/stream")
    async def stream(socket: WebSocket, run_id: str):
        await serve_stream(socket, path, run_id, hub)
