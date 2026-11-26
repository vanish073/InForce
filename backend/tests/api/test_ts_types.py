"""The workbench's TypeScript API types are generated from the OpenAPI schema and kept in sync."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "export_ts_types.py"


def exporter() -> ModuleType:
    spec = importlib.util.spec_from_file_location("export_ts_types", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_committed_typescript_types_match_the_api() -> None:
    module = exporter()
    committed = module.TARGET.read_text(encoding="utf-8")
    assert committed == module.generate(), (
        "web/src/api/schema.ts is out of date: run `uv run python scripts/export_ts_types.py`"
    )


def test_type_mapping() -> None:
    ts_type = exporter().ts_type
    assert ts_type({"anyOf": [{"type": "string"}, {"type": "null"}]}) == "string | null"
    assert (
        ts_type({"type": "array", "items": {"$ref": "#/components/schemas/Clause"}}) == "Clause[]"
    )
    assert ts_type({"type": "object", "additionalProperties": {"type": "integer"}}) == (
        "Record<string, number>"
    )
    assert ts_type(
        {"type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "null"}]}}
    ) == ("(string | null)[]")
