"""Run metadata and independent cleanup for the single coordinator thread."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import subprocess

from v2.shared import config as c
from v2.shared.types import RunInfo, Spec

ROOT = Path(__file__).resolve().parents[2]
INPUTS = ("demand.rou.xml", "detectors.add.xml", "network.net.xml", "run.sumocfg", "timing.json")


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def metadata(spec: Spec) -> RunInfo:
    directory = ROOT / "scenarios" / "v2" / spec["scenario"] / str(spec["seed"])
    digest = sha256()
    for name in sorted(INPUTS):
        for data in (name.encode(), (directory / name).read_bytes()):
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    return RunInfo(spec=spec, state="running", started_at=timestamp(), ended_at=None,
                   reason=None, revision=revision, sumo_version=c.SUMO_VERSION,
                   input_hash=digest.hexdigest())


def shutdown(engine, store, bus, api, info: RunInfo | None, failure: str | None) -> RunInfo | None:
    errors = []

    def attempt(name, fn, *args):
        try:
            fn(*args)
        except (Exception, KeyboardInterrupt) as error:
            errors.append(f"{name}: {error}")

    attempt("red", engine.red)
    attempt("engine close", engine.close)
    if info is not None:
        reason = failure or ("; ".join(errors) if errors else None)
        info = dict(info, state="failed" if reason else "finished", reason=reason, ended_at=timestamp())
        attempt("store finish", store.finish, info)
    attempt("bus close", bus.close)
    attempt("API close", api.close)
    attempt("store close", store.close)
    if errors:
        raise RuntimeError("Shutdown failed: " + "; ".join(errors))
    return info
