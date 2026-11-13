"""``inforce`` command line: ingest and ground-truth management (more commands from Shift 04)."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from inforce.eval import ground_truth
from inforce.ingest import corpus, ecfr
from inforce.ingest.fetcher import PoliteFetcher
from inforce.ingest.store import Catalog, RawStore


def _data_dir(value: str | None) -> Path:
    return Path(value or os.environ.get("INFORCE_DATA_DIR") or "data").resolve()


def _fetcher(data_dir: Path) -> PoliteFetcher:
    return PoliteFetcher(store=RawStore(data_dir), catalog=Catalog(data_dir))


def _cmd_ingest(args: argparse.Namespace) -> int:
    data_dir = _data_dir(args.data_dir)

    def progress(done: int, total: int) -> None:
        if done % 25 == 0 or done == total:
            print(f"  texts {done}/{total}", flush=True)

    with _fetcher(data_dir) as fetcher:
        report = corpus.ingest(
            fetcher,
            fetch_texts=not args.no_texts,
            refresh_listings=args.refresh_listings,
            progress=progress,
        )
    counts = corpus.summarise(report.listing.versions)
    print(f"data dir:            {data_dir}")
    print(f"eCFR up to date as of {report.listing.title_status.up_to_date_as_of}")
    print(
        f"section versions:    {counts['versions']} ({counts['sections']} sections, "
        f"{counts['amendment_dates']} amendment dates)"
    )
    print(f"FR documents:        {len(report.listing.fr_documents)}")
    print(f"manifest records:    {report.manifest_size} ({report.without_text} without text)")
    print(f"texts fetched:       {report.texts_fetched} new, {report.texts_from_cache} cached")
    print(f"HTTP requests made:  {report.requests_made}")
    for record_id, error in report.failed:
        print(f"FAILED {record_id}: {error}")
    if report.failed:
        print(f"{len(report.failed)} texts failed; run ingest again to retry them.")
        return 1
    return 0


def _cmd_freeze(args: argparse.Namespace) -> int:
    data_dir = _data_dir(args.data_dir)
    parts = ecfr.CHAPTER_X_PARTS
    with _fetcher(data_dir) as fetcher:
        status = ecfr.parse_title_status(fetcher.read(ecfr.titles_url()))
        versions = []
        raw: dict[str, str] = {}
        for part in parts:
            url = ecfr.versions_url(part)
            result = fetcher.fetch(url)
            raw[url] = result.sha256
            versions += ecfr.parse_versions(fetcher.store.get(result.sha256), part)
        fetcher.catalog.save()
    frozen_on = date.fromisoformat(args.frozen_on) if args.frozen_on else date.today()
    records, meta = ground_truth.render(
        versions, status, parts=parts, raw_responses=raw, frozen_on=frozen_on
    )
    out = Path(args.out).resolve()
    changed = ground_truth.write(out, records, meta, overwrite=args.overwrite)
    print(("wrote" if changed else "unchanged:"), *ground_truth.paths(out))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    truth = ground_truth.load(Path(args.out).resolve())
    print(f"ok: {truth.meta['counts']} frozen on {truth.meta['frozen_on']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="inforce")
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="fetch listings and texts into the data dir")
    ingest.add_argument("--data-dir", help="default: $INFORCE_DATA_DIR or ./data")
    ingest.add_argument("--no-texts", action="store_true", help="listings and manifest only")
    ingest.add_argument("--refresh-listings", action="store_true", help="conditional re-fetch")
    ingest.set_defaults(handler=_cmd_ingest)

    truth = commands.add_parser("ground-truth", help="freeze or verify the eCFR ground truth")
    truth_commands = truth.add_subparsers(dest="action", required=True)
    freeze = truth_commands.add_parser("freeze", help="write eval/ground_truth from the cache")
    freeze.add_argument("--data-dir")
    freeze.add_argument("--out", default="eval/ground_truth")
    freeze.add_argument("--frozen-on", help="ISO date; default today")
    freeze.add_argument("--overwrite", action="store_true", help="replace a different freeze")
    freeze.set_defaults(handler=_cmd_freeze)
    verify = truth_commands.add_parser("verify", help="check the frozen files offline")
    verify.add_argument("--out", default="eval/ground_truth")
    verify.set_defaults(handler=_cmd_verify)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler = args.handler
    result: int = handler(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
