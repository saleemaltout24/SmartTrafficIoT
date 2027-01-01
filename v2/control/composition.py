"""Production wiring for a validated scenario. Peers are optional at import time."""
from v2.shared import config as c
from v2.shared.types import RunInfo, Spec

from .coordinator import run


def run_scenario(spec: Spec) -> RunInfo:
    """Use the same SQLite path as Api.start inside the frozen run port."""
    from v2.backend import Api, Store
    from v2.iot import Bus
    from v2.simulation import Engine

    return run(spec, Engine(), Bus(), Store(c.DB_PATH), Api())
