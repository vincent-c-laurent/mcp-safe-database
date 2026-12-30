"""Reads policy.toml, the single list of what the assistant may see."""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Table:
    name: str
    about: str
    columns: dict[str, str]
    hidden: dict[str, str]


@dataclass(frozen=True)
class Policy:
    schema: str
    role: str
    tables: dict[str, Table]
    rows: int
    timeout_seconds: float
    cell_characters: int
    sql_characters: int


def load(path: str | None = None) -> Policy:
    file = Path(path or os.environ.get("POLICY_FILE") or Path(__file__).parent.parent / "policy.toml")
    raw = tomllib.loads(file.read_text())
    tables = {n: Table(n, t["about"], t["columns"], t.get("hidden", {})) for n, t in raw["tables"].items()}
    return Policy(raw["schema"], raw["role"], tables, **raw["limits"])
