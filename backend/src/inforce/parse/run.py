"""Parse every text the ingest stored: catalog records + raw store → parsed documents.

Records are read from the catalog in ``_id`` order and parsed one at a time (a generator), so
memory stays flat on a small machine. A record without a text (a reserved range, a removed
section, a Federal Register document the API has no XML for, or a text that failed to download)
yields no tree; a text that cannot be parsed yields its error instead of stopping the run.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from inforce.ingest.store import Catalog, RawStore
from inforce.parse.document import ParsedDocument, parse_record


@dataclass(slots=True)
class Outcome:
    record: dict[str, Any]
    parsed: ParsedDocument | None = None
    error: str | None = None

    @property
    def has_text(self) -> bool:
        return "sha256" in self.record


def parse_catalog(data_dir: Path, *, only: Collection[str] | None = None) -> Iterator[Outcome]:
    """Yield one ``Outcome`` per catalog record (or per id in ``only``), in ``_id`` order.

    An id in ``only`` that is not in the catalog raises ``KeyError`` before anything is parsed.
    """
    catalog = Catalog(data_dir)
    store = RawStore(data_dir)
    if only is not None:
        missing = sorted(set(only) - {r["_id"] for r in catalog.documents})
        if missing:
            raise KeyError(f"not in the catalog: {', '.join(missing)}")
    for record in catalog.documents:
        if only is not None and record["_id"] not in only:
            continue
        if "sha256" not in record:
            yield Outcome(record)
            continue
        try:
            parsed = parse_record(record, store.get(record["sha256"]))
        except (ValueError, OSError, SyntaxError) as error:  # ET.ParseError is a SyntaxError
            yield Outcome(record, error=f"{type(error).__name__}: {error}")
        else:
            yield Outcome(record, parsed)
