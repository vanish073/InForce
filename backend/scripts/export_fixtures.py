"""Copy real API responses from a local data dir into tests/fixtures/api (public domain data).

Usage: uv run python scripts/export_fixtures.py ../data

Writes each response under a readable name and records its URL and sha256 in
``tests/fixtures/api/PROVENANCE.json``, so every fixture can be traced to the exact request.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from inforce.ingest.store import Catalog, RawStore

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "api"
# Real section texts kept as fixtures: (section, version date). Chosen for parser coverage:
# CDD beneficial ownership (note, form image; two versions), the BOI placeholder and later versions
# (italic levels 5-6, an unclosed-marker typo), the bank CIP rule (extract), the definitions
# (doubled letters up to (mmm), the (ii) ambiguity), an example, footnotes, an OMB approval and
# a table.
SECTION_TEXTS = (
    ("1010.230", "2016-12-23"),
    ("1010.230", "2017-09-28"),
    ("1010.380", "2022-09-30"),
    ("1010.380", "2024-01-01"),
    ("1010.380", "2025-03-26"),
    ("1010.380", "2026-08-14"),
    ("1020.220", "2016-12-23"),
    ("1010.100", "2024-09-04"),
    ("1010.330", "2016-12-23"),
    ("1010.410", "2016-12-23"),
    ("1010.715", "2016-12-23"),
    ("1010.821", "2016-12-23"),
)
# Federal Register texts, chosen for the document parser: the BOI interim final rule and final rule
# (REGTEXT, amendatory instructions, elision stars, tables), a correction (a table and stars in a
# tiny document), a proposed rule with no regulatory text, a 2004 rule with an appendix, and a
# 2016 proposed rule whose amendments sit straight in the supplementary information. With the
# public utility rule (2024-23920) and § 1010.380 as of 2026-08-14, the validity tests derive
# § 1010.380 from 2024-01-01 through three real rules and compare it with eCFR.
FR_TEXTS = (
    "2025-05199", "2026-16576", "C1-2019-21156", "2022-02593", "04-27739", "2016-04880",
    "2024-23920",
)  # fmt: skip


def fixture_name(url: str) -> str | None:
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    if parts.path.endswith("/titles.json"):
        return "ecfr/titles.json"
    if "/versions/" in parts.path:
        return f"ecfr/versions_part_{query['part'][0]}.json"
    if parts.path.endswith("/api/v1/documents.json"):
        doc_type = query["conditions[type][]"][0]
        if "conditions[cfr][part]" in query:
            return f"fr/documents_{doc_type}_part_{query['conditions[cfr][part]'][0]}.json"
        return f"fr/documents_{doc_type}.json"
    if "/full/" in parts.path:
        day = parts.path.split("/full/")[1].split("/")[0]
        if (query["section"][0], day) in SECTION_TEXTS:
            return f"ecfr/full/{query['section'][0]}@{day}.xml"
    if "/full_text/xml/" in parts.path:
        number = parts.path.rsplit("/", 1)[1].removesuffix(".xml")
        if number in FR_TEXTS:
            return f"fr/full_text/{number}.xml"
    return None


def main(data_dir: str) -> int:
    root = Path(data_dir).resolve()
    store, catalog = RawStore(root), Catalog(root)
    provenance: dict[str, dict[str, str]] = {}
    for record in catalog.http_cache:
        name = fixture_name(record["url"])
        if name is None:
            continue
        target = FIXTURES / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(store.get(record["sha256"]))
        provenance[name] = {"url": record["url"], "sha256": record["sha256"]}
    FIXTURES.mkdir(parents=True, exist_ok=True)
    (FIXTURES / "PROVENANCE.json").write_text(
        json.dumps(dict(sorted(provenance.items())), indent=2) + "\n", encoding="utf-8"
    )
    print(f"exported {len(provenance)} fixtures to {FIXTURES}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
