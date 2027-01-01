"""WP-05 SQLite read model. The coordinator alone owns the writer."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from v2.shared import config as c
from v2.shared import types as t
from v2.shared.validation import RUN, matches, validate

from .checks import require, validate_frame, validate_info, validate_map

_SCHEMA = (
    "CREATE TABLE runs (run_id TEXT NOT NULL PRIMARY KEY, info_json TEXT NOT NULL, map_json TEXT NOT NULL)",
    "CREATE TABLE ticks (run_id TEXT NOT NULL REFERENCES runs(run_id), tick INTEGER NOT NULL, time_s INTEGER NOT NULL, committed_at TEXT NOT NULL, PRIMARY KEY (run_id,tick))",
    "CREATE TABLE junctions (run_id TEXT NOT NULL, tick INTEGER NOT NULL, junction_id TEXT NOT NULL, status_json TEXT NOT NULL, observation_json TEXT NOT NULL, PRIMARY KEY (run_id,tick,junction_id), FOREIGN KEY (run_id,tick) REFERENCES ticks(run_id,tick))",
    "CREATE TABLE vehicles (run_id TEXT NOT NULL, tick INTEGER NOT NULL, vehicle_id TEXT NOT NULL, vehicle_json TEXT NOT NULL, PRIMARY KEY (run_id,tick,vehicle_id), FOREIGN KEY (run_id,tick) REFERENCES ticks(run_id,tick))",
    "CREATE TABLE outcomes (run_id TEXT NOT NULL, tick INTEGER NOT NULL, vehicle_id TEXT NOT NULL, outcome_json TEXT NOT NULL, PRIMARY KEY (run_id,tick,vehicle_id), FOREIGN KEY (run_id,tick) REFERENCES ticks(run_id,tick))",
    "CREATE TABLE events (run_id TEXT NOT NULL, tick INTEGER NOT NULL, event_id TEXT NOT NULL, event_json TEXT NOT NULL, PRIMARY KEY (run_id,tick,event_id), FOREIGN KEY (run_id,tick) REFERENCES ticks(run_id,tick))",
)
_COLUMNS = {
    "runs": ("run_id", "info_json", "map_json"),
    "ticks": ("run_id", "tick", "time_s", "committed_at"),
    "junctions": ("run_id", "tick", "junction_id", "status_json", "observation_json"),
    "vehicles": ("run_id", "tick", "vehicle_id", "vehicle_json"),
    "outcomes": ("run_id", "tick", "vehicle_id", "outcome_json"),
    "events": ("run_id", "tick", "event_id", "event_json"),
}


def _json(record: dict) -> str:
    return json.dumps(
        record,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _objects(connection: sqlite3.Connection) -> list[tuple[str, str]]:
    return connection.execute(
        "SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()


def _schema_ok(connection: sqlite3.Connection) -> bool:
    if connection.execute("PRAGMA user_version").fetchone()[0] != c.SCHEMA_VERSION:
        return False
    objects = _objects(connection)
    if {name for kind, name in objects if kind == "table"} != set(_COLUMNS):
        return False
    for name, expected in _COLUMNS.items():
        columns = connection.execute(f"PRAGMA table_info({name})").fetchall()
        if tuple(row[1] for row in columns) != expected or not all(
            row[3] for row in columns
        ):
            return False
        pk_count = 1 if name == "runs" else 2 if name == "ticks" else 3
        if [row[5] for row in columns] != list(range(1, pk_count + 1)) + [0] * (
            len(columns) - pk_count
        ):
            return False
        if any(
            row[2].upper() != ("INTEGER" if row[1] in ("tick", "time_s") else "TEXT")
            for row in columns
        ):
            return False
        foreign = connection.execute(f"PRAGMA foreign_key_list({name})").fetchall()
        wanted = (
            set()
            if name == "runs"
            else {("runs", "run_id", "run_id")}
            if name == "ticks"
            else {("ticks", "run_id", "run_id"), ("ticks", "tick", "tick")}
        )
        if {(row[2], row[3], row[4]) for row in foreign} != wanted or any(
            row[5] != "NO ACTION" or row[6] != "NO ACTION" for row in foreign
        ):
            return False
        if (
            foreign
            and name not in ("runs", "ticks")
            and len({row[0] for row in foreign}) != 1
        ):
            return False  # One composite FK, not two independent ones.
    return True


def _configure(connection: sqlite3.Connection, *, reader: bool = False) -> None:
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute(f"PRAGMA busy_timeout={c.BUSY_TIMEOUT_MS}")
    if reader:
        connection.execute("PRAGMA query_only=ON")


def _empty(connection: sqlite3.Connection) -> bool:
    return connection.execute("PRAGMA user_version").fetchone()[
        0
    ] == 0 and not _objects(connection)


def _open_reader(path: str, *, allow_empty: bool = False) -> sqlite3.Connection:
    connection = sqlite3.connect(
        Path(path).resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=c.BUSY_TIMEOUT_MS / 1000,
        isolation_level=None,
    )
    try:
        _configure(connection, reader=True)
        if not _schema_ok(connection) and not (allow_empty and _empty(connection)):
            raise ValueError("Not an approved V2 SQLite database")
        return connection
    except BaseException:
        connection.close()
        raise


@contextmanager
def read_transaction(
    path: str, *, allow_empty: bool = False
) -> Iterator[sqlite3.Connection]:
    """One independent, pinned read transaction; never opens a writer."""
    connection = _open_reader(path, allow_empty=allow_empty)
    try:
        connection.execute("BEGIN")
        yield connection
    finally:
        if connection.in_transaction:
            connection.rollback()
        connection.close()


def read_run(
    connection: sqlite3.Connection, run_id: str
) -> tuple[t.RunInfo, t.Map] | None:
    row = connection.execute(
        "SELECT info_json,map_json FROM runs WHERE run_id=?", (run_id,)
    ).fetchone()
    if row is None:
        return None
    info, network = json.loads(row[0]), json.loads(row[1])
    validate_map(network)
    validate_info(info, network)
    require(info["spec"]["run_id"] == run_id, "Run key differs from JSON")
    return info, network


def read_frame(
    connection: sqlite3.Connection, run_id: str, tick: int | None = None
) -> t.Frame | None:
    """Reconstruct a complete snapshot from a caller-owned read transaction."""
    if tick is None:
        row = connection.execute(
            "SELECT tick,time_s,committed_at FROM ticks WHERE run_id=? ORDER BY tick DESC LIMIT 1",
            (run_id,),
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT tick,time_s,committed_at FROM ticks WHERE run_id=? AND tick=?",
            (run_id, tick),
        ).fetchone()
    if row is None:
        return None
    tick, time_s, committed_at = row
    junctions = connection.execute(
        "SELECT junction_id,status_json,observation_json FROM junctions WHERE run_id=? AND tick=? ORDER BY junction_id",
        (run_id, tick),
    ).fetchall()
    statuses, observations = [], []
    run = read_run(connection, run_id)
    require(
        run is not None
        and [r[0] for r in junctions] == [j["id"] for j in run[1]["junctions"]],
        "Incomplete committed junction set",
    )
    for j, status_json, observation_json in junctions:
        status, observation = json.loads(status_json), json.loads(observation_json)
        require(
            validate(c.topic(run_id, j, "status"), status)
            and validate(c.topic(run_id, j, "sensors"), observation)
            and status["tick"] == tick
            and observation["tick"] == tick,
            "Invalid committed junction row",
        )
        statuses.append(status)
        observations.append(observation)

    def records(table, key, json_column, record_key):
        result = []
        for row_id, raw in connection.execute(
            f"SELECT {key},{json_column} FROM {table} WHERE run_id=? AND tick=? ORDER BY {key}",
            (run_id, tick),
        ):
            value = json.loads(raw)
            require(
                isinstance(value, dict) and value.get(record_key) == row_id,
                "Committed row ID differs from JSON",
            )
            result.append(value)
        return result

    frame = dict(
        v=2,
        run_id=run_id,
        tick=tick,
        time_s=time_s,
        committed_at=committed_at,
        statuses=statuses,
        observations=observations,
        vehicles=records("vehicles", "vehicle_id", "vehicle_json", "id"),
        outcomes=records("outcomes", "vehicle_id", "outcome_json", "id"),
        events=records("events", "event_id", "event_json", "event_id"),
    )
    require(matches(frame, t.Frame) and time_s == tick + 1, "Invalid committed frame")
    return frame


class Store:
    """Contract §3. Instantiate before the coordinator thread; opens lazily there."""

    def __init__(self, path: str) -> None:
        if type(path) is not str or not path or "\0" in path or path == ":memory:":
            raise ValueError("V2 requires a nonempty file-backed SQLite path")
        self._path = str(Path(path).resolve())
        self._connection: sqlite3.Connection | None = None
        self._closed = False
        # Reject existing V1 or unidentified data before opening a write connection.
        if Path(self._path).is_file() and Path(self._path).stat().st_size:
            try:
                reader = _open_reader(self._path, allow_empty=True)
                reader.close()
            except sqlite3.Error as exc:
                raise ValueError("Not an approved V2 SQLite database") from exc

    def _writer(self) -> sqlite3.Connection:
        if self._closed:
            raise RuntimeError("Store is closed")
        if self._connection is not None:
            return self._connection
        connection = sqlite3.connect(
            self._path, timeout=c.BUSY_TIMEOUT_MS / 1000, isolation_level=None
        )
        try:
            _configure(connection)
            empty = _empty(connection)
            require(
                empty or _schema_ok(connection), "Not an approved V2 SQLite database"
            )
            require(
                connection.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower()
                == "wal",
                "Could not enable SQLite WAL",
            )
            if empty:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    for ddl in _SCHEMA:
                        connection.execute(ddl)
                    connection.execute(f"PRAGMA user_version={c.SCHEMA_VERSION}")
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise
            self._connection = connection
            return connection
        except BaseException:
            connection.close()
            raise

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Rollback on every failure, including errors late in a child insert."""
        try:
            connection = self._writer()
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        except (ValueError, sqlite3.Error, OSError) as exc:
            raise RuntimeError(f"V2 storage transaction failed: {exc}") from exc

    def start(self, info: t.RunInfo, network: t.Map) -> None:
        validate_map(network)
        validate_info(info, network)
        require(info["state"] == "running", "New run must be running")
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO runs VALUES (?,?,?)",
                (info["spec"]["run_id"], _json(info), _json(network)),
            )

    def write(self, frame: t.Frame) -> None:
        with self._transaction() as connection:
            if not isinstance(frame, dict) or not isinstance(frame.get("run_id"), str):
                raise ValueError("Invalid frame run identity")
            run_id = frame["run_id"]
            run = read_run(connection, run_id)
            require(
                run is not None and run[0]["state"] == "running",
                "Frame requires an active run",
            )
            info, network = run
            previous = read_frame(connection, run_id)
            validate_frame(frame, info, network, previous)
            tick = frame["tick"]
            connection.execute(
                "INSERT INTO ticks VALUES (?,?,?,?)",
                (run_id, tick, frame["time_s"], frame["committed_at"]),
            )
            connection.executemany(
                "INSERT INTO junctions VALUES (?,?,?,?,?)",
                (
                    (run_id, tick, s["junction_id"], _json(s), _json(o))
                    for s, o in zip(frame["statuses"], frame["observations"])
                ),
            )
            for table, records, key in (
                ("vehicles", frame["vehicles"], "id"),
                ("outcomes", frame["outcomes"], "id"),
                ("events", frame["events"], "event_id"),
            ):
                connection.executemany(
                    f"INSERT INTO {table} VALUES (?,?,?,?)",
                    ((run_id, tick, r[key], _json(r)) for r in records),
                )

    def finish(self, info: t.RunInfo) -> None:
        with self._transaction() as connection:
            if (
                not isinstance(info, dict)
                or not isinstance(info.get("spec"), dict)
                or not isinstance(info["spec"].get("run_id"), str)
            ):
                raise ValueError("Invalid terminal run identity")
            run_id = info["spec"]["run_id"]
            current = read_run(connection, run_id)
            require(current is not None, "Unknown run")
            old, network = current
            validate_info(info, network)
            require(
                info["state"] in ("finished", "failed"), "Terminal run status required"
            )
            require(
                all(
                    info[k] == old[k]
                    for k in (
                        "spec",
                        "started_at",
                        "revision",
                        "sumo_version",
                        "input_hash",
                    )
                ),
                "Run identity or benchmark metadata changed",
            )
            if old["state"] != "running":
                require(info == old, "Terminal run cannot change")
                return
            latest = read_frame(connection, run_id)
            require(
                latest is None or info["ended_at"] >= latest["committed_at"],
                "Terminal timestamp precedes the last frame",
            )
            connection.execute(
                "UPDATE runs SET info_json=? WHERE run_id=?", (_json(info), run_id)
            )

    def latest(self, run_id: str) -> t.Frame | None:
        if type(run_id) is not str or not RUN.fullmatch(run_id):
            raise ValueError("Invalid run ID")
        if not Path(self._path).exists() or Path(self._path).stat().st_size == 0:
            return None
        try:
            with read_transaction(self._path, allow_empty=True) as connection:
                return None if _empty(connection) else read_frame(connection, run_id)
        except (ValueError, sqlite3.Error, OSError) as exc:
            raise RuntimeError(f"V2 read failed: {exc}") from exc

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        self._closed = True
