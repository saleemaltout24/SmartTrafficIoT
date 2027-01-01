"""WP-05 FastAPI REST boundary and thread-safe coordinator event queue.

Only committed SQLite data is read. API requests never mutate traffic state,
TraCI, MQTT or SQLite; WP-01 drains the queued requests at tick boundaries.
WebSocket streaming reads the same committed snapshot transactions.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import deque
from copy import deepcopy
from pathlib import Path
from threading import Condition, Event, RLock, Thread
from time import monotonic, sleep

import uvicorn
from fastapi import FastAPI
from fastapi import Request as HttpRequest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from v2.shared import config as c
from v2.shared import types as t
from v2.shared.validation import RUN, matches

from .checks import request_fields, validate_request
from .store import read_frame, read_run, read_transaction
from .stream import StreamHub, register_stream


class ApiProblem(Exception):
    """Approved HTTP error envelope, independent of FastAPI validation defaults."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail

    def response(self) -> JSONResponse:
        return JSONResponse(
            {"code": self.code, "detail": self.detail}, status_code=self.status
        )


def invalid(detail: str) -> ApiProblem:
    return ApiProblem(422, "invalid_request", detail)


def unavailable() -> ApiProblem:
    return ApiProblem(503, "unavailable", "The committed read model is unavailable")


def check_run_id(run_id: str) -> None:
    if not RUN.fullmatch(run_id):
        raise invalid("Expected a canonical UUIDv4 run ID")


def _required_run(db: sqlite3.Connection, run_id: str) -> tuple[t.RunInfo, t.Map]:
    check_run_id(run_id)
    row = read_run(db, run_id)
    if row is None:
        raise ApiProblem(404, "unknown_run", "Run not found")
    return row


def _unique_json(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return value


def _nonfinite_json(value):
    raise ValueError(f"Non-finite JSON value: {value}")


async def _body(request: HttpRequest, schema):
    if request.query_params:
        raise invalid("Unexpected query parameter")
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        raise invalid("Expected application/json")
    try:
        value = json.loads(
            (await request.body()).decode("utf-8"),
            object_pairs_hook=_unique_json,
            parse_constant=_nonfinite_json,
        )
        valid = matches(value, schema)
    except (ValueError, UnicodeError, RecursionError):
        raise invalid("Invalid UTF-8 JSON body") from None
    if not valid:
        raise invalid("Body does not match the approved V2 request fields")
    return value


def _query(
    request: HttpRequest, bounds: dict[str, tuple[int, int, int | None]]
) -> dict[str, int | None]:
    result = {key: default for key, (_, _, default) in bounds.items()}
    seen = set()
    for key, raw in request.query_params.multi_items():
        if key not in bounds or key in seen or not re.fullmatch(r"[0-9]{1,16}", raw):
            raise invalid("Unknown, repeated or invalid query parameter")
        seen.add(key)
        low, high, _ = bounds[key]
        value = int(raw)
        if not low <= value <= high:
            raise invalid(f"{key} must be between {low} and {high}")
        result[key] = value
    return result


def _compute_comparison(path: str, run_ids: list[str]) -> t.Comparison:
    from .evaluation import compare

    return compare(path, run_ids)


class Api:
    """Contract §3 synchronous coordinator boundary; one local Uvicorn worker."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._changed = Condition(self._lock)
        self._queue: deque[t.Request] = deque()
        self._accepted: dict[str, t.Request] = {}
        self._path: str | None = None
        self._run_id: str | None = None
        self._accepting = False
        self._latest_notification = -1
        self._streams = StreamHub()
        self._server: uvicorn.Server | None = None
        self._thread: Thread | None = None
        self._startup_error: BaseException | None = None
        self._server_done = Event()

    def _prepare(self, path: str, run_id: str) -> FastAPI:
        """Initialize state and construct the ASGI app (also used by isolated tests)."""
        if (
            type(path) is not str
            or not path
            or "\0" in path
            or not isinstance(run_id, str)
            or not RUN.fullmatch(run_id)
        ):
            raise ValueError("Invalid API database path or run ID")
        target = str(Path(path).resolve())
        with self._lock:
            if self._accepting or self._thread is not None:
                raise RuntimeError("API is already started")
            try:
                with read_transaction(target) as db:
                    row = read_run(db, run_id)
            except (sqlite3.Error, ValueError, OSError) as exc:
                raise RuntimeError("Could not open the V2 read model") from exc
            if row is None or row[0]["state"] != "running":
                raise ValueError("API requires the active stored run")
            self._path = target
            self._run_id = run_id
            self._accepting = True
            self._queue.clear()
            self._accepted.clear()
            self._latest_notification = -1
            self._streams = StreamHub()
        return self._app(target)

    def start(self, path: str, run_id: str) -> None:
        app = self._prepare(path, run_id)
        self._startup_error = None
        self._server_done.clear()
        self._server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=c.HOST,
                port=c.API_PORT,
                workers=1,
                reload=False,
                loop="asyncio",
                log_level="warning",
                access_log=False,
                timeout_graceful_shutdown=5,
            )
        )
        server = self._server

        def serve():
            try:
                server.run()
            except BaseException as exc:
                self._startup_error = exc
            finally:
                self._server_done.set()

        self._thread = Thread(target=serve, name="smarttraffic-v2-api", daemon=True)
        self._thread.start()
        deadline = monotonic() + 10
        while monotonic() < deadline:
            if server.started and not self._server_done.is_set():
                return
            if self._server_done.is_set():
                break
            sleep(0.02)
        failure = self._startup_error
        self.close()
        raise RuntimeError(
            "V2 API server failed to start on the local port"
        ) from failure

    def drain(self) -> list[t.Request]:
        with self._lock:
            result = list(self._queue)
            self._queue.clear()
            return result

    def committed(self, frame: t.Frame) -> None:
        """Notification only: consumers will read SQLite, never this mutable dict."""
        if not matches(frame, t.Frame) or frame["run_id"] != self._run_id:
            raise RuntimeError("Invalid API commit notification")
        with self._changed:
            if frame["tick"] > self._latest_notification:
                self._latest_notification = frame["tick"]
                self._changed.notify_all()
                self._streams.notify()

    def close(self) -> None:
        with self._changed:
            self._accepting = False
            self._queue.clear()
            self._changed.notify_all()
        # WP-01 calls Store.finish() before Api.close() with no further commit.
        # Wake streams and give them time to send final frame + finished + 1000
        # before Uvicorn starts shutting down its transport.
        self._streams.begin_shutdown()
        self._streams.wait_empty()
        server, thread = self._server, self._thread
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("API server did not stop")
        self._server = None
        self._thread = None

    def _submit(self, path: str, run_id: str, request: t.Request) -> t.Receipt:
        """Serialize duplicate checking and enqueue; coordinator still checks lateness."""
        with self._lock, read_transaction(path) as db:
            info, network = _required_run(db, run_id)
            if (
                not self._accepting
                or run_id != self._run_id
                or info["state"] != "running"
            ):
                raise ApiProblem(409, "inactive_run", "Run is not active")
            try:
                validate_request(request, network, info["spec"]["horizon"])
            except ValueError as exc:
                raise invalid(str(exc)) from None
            frame = read_frame(db, run_id)
            event_id = request["event_id"]
            receipt = {"run_id": run_id, "event_id": event_id, "state": "queued"}
            known = {r["event_id"]: r for r in info["spec"]["schedule"]}
            if frame is not None:
                known.update(
                    {e["event_id"]: request_fields(e) for e in frame["events"]}
                )
            known.update(self._accepted)
            if event_id in known:
                if known[event_id] != request:
                    raise ApiProblem(
                        409, "duplicate_id", "Event ID already has a different request"
                    )
                return receipt  # A retry never adds a second queue entry, even after drain.
            latest = -1 if frame is None else frame["tick"]
            if request["at"] < latest + 2:
                raise ApiProblem(409, "late_event", "Request arrived too late")
            self._accepted[event_id] = deepcopy(request)
            self._queue.append(deepcopy(request))
            return receipt

    def _app(self, path: str) -> FastAPI:
        app = FastAPI(
            title="SmartTrafficIoT V2", docs_url=None, redoc_url=None, openapi_url=None
        )
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[c.UI_ORIGIN],
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type"],
            allow_credentials=False,
        )

        @app.middleware("http")
        async def local_origin(request: HttpRequest, call_next):
            origin = request.headers.get("origin")
            if origin is not None and origin != c.UI_ORIGIN:
                return invalid("Browser origin is not allowed").response()
            return await call_next(request)

        @app.exception_handler(ApiProblem)
        async def problem_handler(request: HttpRequest, exc: ApiProblem):
            return exc.response()

        @app.exception_handler(StarletteHTTPException)
        async def http_error(request: HttpRequest, exc: StarletteHTTPException):
            return JSONResponse(
                {
                    "code": "invalid_request",
                    "detail": "No approved endpoint for this request",
                },
                status_code=exc.status_code,
            )

        for error_type in (sqlite3.Error, OSError, RuntimeError, ValueError):

            async def storage_error(request: HttpRequest, exc):
                return unavailable().response()

            app.add_exception_handler(error_type, storage_error)

        @app.get(c.API_PREFIX + "/runs")
        def runs(request: HttpRequest):
            _query(request, {})
            with read_transaction(path) as db:
                ids = [r[0] for r in db.execute("SELECT run_id FROM runs")]
                infos = [read_run(db, run_id)[0] for run_id in ids]
                # Stable secondary run-ID ascending, then newest start first.
                return sorted(
                    sorted(infos, key=lambda info: info["spec"]["run_id"]),
                    key=lambda info: info["started_at"],
                    reverse=True,
                )

        @app.get(c.API_PREFIX + "/runs/{run_id}")
        def run(run_id: str, request: HttpRequest):
            _query(request, {})
            with read_transaction(path) as db:
                return _required_run(db, run_id)[0]

        @app.get(c.API_PREFIX + "/runs/{run_id}/map")
        def network(run_id: str, request: HttpRequest):
            _query(request, {})
            with read_transaction(path) as db:
                return _required_run(db, run_id)[1]

        @app.get(c.API_PREFIX + "/runs/{run_id}/snapshot")
        def snapshot(run_id: str, request: HttpRequest):
            tick = _query(request, {"tick": (0, c.MAX_INT, None)})["tick"]
            with read_transaction(path) as db:
                _required_run(db, run_id)
                frame = read_frame(db, run_id, tick)
                if frame is None:
                    raise ApiProblem(
                        404, "missing_tick", "No committed frame for that tick"
                    )
                return frame

        @app.get(c.API_PREFIX + "/runs/{run_id}/history")
        def history(run_id: str, request: HttpRequest):
            q = _query(request, {"from_tick": (0, c.MAX_INT, 0), "limit": (1, 60, 60)})
            with read_transaction(path) as db:
                _required_run(db, run_id)
                ticks = db.execute(
                    "SELECT tick FROM ticks WHERE run_id=? AND tick>=? ORDER BY tick LIMIT ?",
                    (run_id, q["from_tick"], q["limit"]),
                ).fetchall()
                return [read_frame(db, run_id, tick[0]) for tick in ticks]

        @app.get(c.API_PREFIX + "/runs/{run_id}/events")
        def events(run_id: str, request: HttpRequest):
            _query(request, {})
            with read_transaction(path) as db:
                _required_run(db, run_id)
                frame = read_frame(db, run_id)
                return frame["events"] if frame is not None else []

        @app.post(c.API_PREFIX + "/runs/{run_id}/events", status_code=202)
        async def submit(run_id: str, request: HttpRequest):
            payload = await _body(request, t.Request)
            return await run_in_threadpool(self._submit, path, run_id, payload)

        @app.post(c.API_PREFIX + "/comparisons")
        async def comparisons(request: HttpRequest):
            payload = await _body(request, t.ComparisonRequest)
            run_ids = payload["run_ids"]
            if not run_ids or any(not RUN.fullmatch(r) for r in run_ids):
                raise invalid("Provide valid UUIDv4 run IDs")

            def compare_response():
                with read_transaction(path) as db:
                    for run_id in run_ids:
                        _required_run(db, run_id)
                if len(run_ids) % 3 or len(set(run_ids)) != len(run_ids):
                    raise ApiProblem(
                        409,
                        "incompatible_runs",
                        "Comparisons require complete, distinct policy trios",
                    )
                try:
                    result = _compute_comparison(path, run_ids)
                except KeyError:
                    raise ApiProblem(404, "unknown_run", "Run not found") from None
                except ValueError as exc:
                    raise ApiProblem(409, "incompatible_runs", str(exc)) from None
                if not matches(result, t.Comparison):
                    raise unavailable()
                return result

            return await run_in_threadpool(compare_response)

        register_stream(app, path, self._streams)
        return app
