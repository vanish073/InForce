"""Regenerate the parser's golden files from the section fixtures.

Usage: uv run python scripts/update_goldens.py

Each tests/fixtures/api/ecfr/full/<section>@<date>.xml gets tests/fixtures/golden/<same>.json (the
full tree). Each Federal Register text tests/fixtures/api/fr/full_text/<number>.xml gets
tests/fixtures/golden/fr/<number>.tsv, a one-line-per-node outline (``tree.outline``): the full
trees would run to megabytes.
Regenerating is a deliberate act: review the diff, because the golden files are the parser's
specification on real data.
"""

from __future__ import annotations

import json
from pathlib import Path

from inforce.parse.fr_xml import read_fr_document
from inforce.parse.tree import outline, parse_section_xml

TESTS = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
SOURCE = TESTS / "api" / "ecfr" / "full"
FR_SOURCE = TESTS / "api" / "fr" / "full_text"
GOLDEN = TESTS / "golden"
FR_GOLDEN = GOLDEN / "fr"


def render(xml: Path) -> str:
    parsed = parse_section_xml(xml.read_bytes())
    return json.dumps(parsed.to_json(), indent=1, ensure_ascii=False, sort_keys=True) + "\n"


def render_fr(xml: Path) -> str:
    return outline(read_fr_document(xml.read_bytes()).root)


def _write(target: Path, content: str) -> None:
    changed = not target.exists() or target.read_text(encoding="utf-8") != content
    target.write_text(content, encoding="utf-8")
    print(("updated " if changed else "same    ") + str(target.relative_to(GOLDEN)))


def main() -> int:
    GOLDEN.mkdir(parents=True, exist_ok=True)
    FR_GOLDEN.mkdir(parents=True, exist_ok=True)
    for xml in sorted(SOURCE.glob("*.xml")):
        _write(GOLDEN / f"{xml.stem}.json", render(xml))
    for xml in sorted(FR_SOURCE.glob("*.xml")):
        _write(FR_GOLDEN / f"{xml.stem}.tsv", render_fr(xml))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
