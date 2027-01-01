"""Run from the root with python -m tests.v2.foundation.typescript."""
import json
from pathlib import Path
from types import UnionType
from typing import Literal, get_args, get_origin, is_typeddict

from v2.shared import types

TARGET = Path(__file__).resolve().parents[3] / "frontend/shared/types.ts"


def ts(t):
    args = get_args(t)
    if is_typeddict(t):
        return t.__name__
    if get_origin(t) is list:
        return f"Array<{ts(args[0])}>"
    if get_origin(t) is UnionType:
        return " | ".join(map(ts, args))
    if get_origin(t) is Literal:
        return " | ".join(map(json.dumps, args))
    return {int: "number", float: "number", bool: "boolean", str: "string", type(None): "null"}[t]


def render():
    lines = ["// Generated from v2.shared.types by tests.v2.foundation.typescript."]
    for name, t in vars(types).items():
        if is_typeddict(t):
            lines.append(f"export interface {name} {{")
            for key, annotation in t.__annotations__.items():
                lines.append(f"  {key}: {ts(annotation)};")
            lines.append("}\n")
        elif get_origin(t) in (Literal, UnionType):
            lines.append(f"export type {name} = {ts(t)};")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    TARGET.write_text(render())
