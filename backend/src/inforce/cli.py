"""``inforce`` command line: ``ingest | parse | load | graph | embed | report | serve``.

* ``ingest``: fetch the corpus into the data dir (API only, cached).
* ``parse``: parse every stored text and check it (no database needed); ``--show`` prints trees.
* ``load``: parse and write documents, clauses and the fetch log to MongoDB (idempotent).
* ``report``: write the parse-quality report (DESIGN §7.3) as JSON and Markdown.
* ``serve``: run the read API for the workbench (DESIGN §16.1).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

from inforce.eval import ground_truth
from inforce.ingest import corpus, ecfr
from inforce.ingest.fetcher import PoliteFetcher
from inforce.ingest.store import Catalog, RawStore
from inforce.parse import quality
from inforce.parse.document import ParsedDocument
from inforce.parse.run import parse_catalog
from inforce.retrieval.corpus import Corpus
from inforce.retrieval.embed import Embedder, FastEmbedder, HashEmbedder, embedding_rows
from inforce.retrieval.search import Retriever
from inforce.store import mongo
from inforce.store.load import load_corpus
from inforce.store.schema import DERIVED_CLAUSES, EMBEDDINGS, SECTION_VERSIONS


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


def _only(args: argparse.Namespace) -> set[str] | None:
    return set(args.doc) if args.doc else None


def _outline(document: ParsedDocument, width: int = 100) -> list[str]:
    lines = []
    for clause in document.clauses():
        depth = clause.path.count("/") + 1 if clause.path else 0
        head = f"{'  ' * depth}{clause.path or '(root)'} [{clause.kind.value}]"
        text = clause.line().replace("\n", " ")
        room = max(width - len(head) - 1, 10)
        lines.append(f"{head} {text[:room]}{'…' if len(text) > room else ''}")
    return lines


def _cmd_parse(args: argparse.Namespace) -> int:
    data_dir = _data_dir(args.data_dir)
    parsed: Counter[str] = Counter()
    anomalies: Counter[str] = Counter()
    without_text = 0
    failed: list[tuple[str, str]] = []
    text_lost: list[str] = []
    try:
        outcomes = list(parse_catalog(data_dir, only=_only(args)))
    except KeyError as error:
        print(f"error: {error.args[0]}", file=sys.stderr)
        return 2
    for outcome in outcomes:
        document = outcome.parsed
        if outcome.error is not None:
            failed.append((str(outcome.record["_id"]), outcome.error))
        elif document is None:
            without_text += 1
        else:
            parsed[document.source_kind] += 1
            anomalies.update(a.kind for a in document.anomalies)
            if not document.text_preserved:
                text_lost.append(document.doc_id)
            if args.show:
                print("\n".join([f"== {document.doc_id}", *_outline(document)]))
    print(f"data dir:       {data_dir}")
    print(f"texts parsed:   {sum(parsed.values())} ({dict(sorted(parsed.items()))})")
    print(f"without text:   {without_text}")
    print(f"anomalies:      {sum(anomalies.values())} {dict(sorted(anomalies.items()))}")
    for doc_id in text_lost:
        print(f"TEXT LOST {doc_id}")
    for doc_id, message in failed:
        print(f"FAILED {doc_id}: {message}")
    return 1 if failed or text_lost else 0


def _freshness(catalog: Catalog, store: RawStore) -> str | None:
    """eCFR's ``up_to_date_as_of`` for title 31, from the cached titles.json."""
    for entry in catalog.http_cache:
        if entry.get("url") == ecfr.titles_url() and entry.get("sha256") in store:
            status = ecfr.parse_title_status(store.get(entry["sha256"]))
            return status.up_to_date_as_of.isoformat()
    return None


def _cmd_report(args: argparse.Namespace) -> int:
    data_dir = _data_dir(args.data_dir)
    rows: list[quality.QualityRow] = []
    anomalies: list[dict[str, Any]] = []
    records = without_text = 0
    failed: list[tuple[str, str]] = []
    for outcome in parse_catalog(data_dir):
        records += 1
        if outcome.error is not None:
            failed.append((str(outcome.record["_id"]), outcome.error))
        elif outcome.parsed is None:
            without_text += 1
        else:
            rows.append(quality.measure(outcome.parsed))
            anomalies += quality.anomaly_rows(outcome.parsed)
    corpus_info = {
        "ecfr_up_to_date_as_of": _freshness(Catalog(data_dir), RawStore(data_dir)),
        "manifest_records": records,
        "without_text": without_text,
        "failed": [{"doc_id": doc_id, "error": error} for doc_id, error in failed],
    }
    report = quality.build_report(rows, anomalies, corpus=corpus_info)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    (out / "report.json").write_text(text, encoding="utf-8")
    (out / "report.md").write_text(quality.render_markdown(report), encoding="utf-8")
    summary = report["summary"]
    print(f"wrote {out / 'report.json'} and {out / 'report.md'}")
    print(
        f"texts parsed: {summary['documents']}, text preserved: {summary['text_preserved']}, "
        f"median coverage: {summary['median_coverage']}, min: {summary['min_coverage']}"
    )
    for doc_id, message in failed:
        print(f"FAILED {doc_id}: {message}")
    if failed or not summary["passed"]:
        print("parse quality below target (or a text failed to parse)")
        return 1
    return 0


def _cmd_load(args: argparse.Namespace) -> int:
    data_dir = _data_dir(args.data_dir)
    uri = args.mongodb_uri or os.environ.get("MONGODB_URI") or mongo.DEFAULT_URI

    def progress(done: int, doc_id: str) -> None:
        if done % 100 == 0:
            print(f"  {done} documents ({doc_id})", flush=True)

    try:
        store = mongo.connect(uri)
    except mongo.StoreUnavailableError as error:
        print(f"error: {error}\nStart it with `make mongo-up`.", file=sys.stderr)
        return 2
    with store:
        try:
            report = load_corpus(data_dir, store, only=_only(args), progress=progress)
        except KeyError as error:
            print(f"error: {error.args[0]}", file=sys.stderr)
            return 2
    print(f"database:       {store.db.name}")
    print(f"texts parsed:   {report.parsed}, without text: {report.without_text}")
    print(f"documents:      {report.documents}")
    print(f"clauses:        {report.clauses}")
    print(f"fetch_log:      {report.fetch_log}")
    print(f"removed:        {report.removed}")
    print(f"changed rows:   {report.changed}")
    for doc_id in report.text_lost:
        print(f"TEXT LOST {doc_id}")
    for doc_id, message in report.failed:
        print(f"FAILED {doc_id}: {message}")
    return 0 if report.ok else 1


def _cmd_graph(args: argparse.Namespace) -> int:
    from inforce.graph import build, materialize, oracle, report
    from inforce.graph.derive import derive

    data_dir = _data_dir(args.data_dir)
    inputs = build.read_inputs(data_dir)
    published = [doc.published for doc in inputs.documents.values()]
    known_at = date.fromisoformat(args.known_at) if args.known_at else max(published)
    derivation = derive(
        inputs.baselines, inputs.edges, inputs.delays,
        baseline_date=build.BASELINE_DATE, known_at=known_at, lineage_base=build.lineage_base,
    )  # fmt: skip
    checks = oracle.check(
        inputs.ecfr, derivation, inputs.documents,
        baseline_date=build.BASELINE_DATE, ecfr_as_of=inputs.ecfr_as_of,
    )  # fmt: skip
    rows = materialize.materialize(
        inputs.baselines, inputs.edges, inputs.delays, inputs.documents,
        baseline_date=build.BASELINE_DATE, lineage_base=build.lineage_base, known_until=known_at,
    )  # fmt: skip
    built = report.build_report(inputs, derivation, checks, rows)
    json_path, md_path = report.write_report(built, Path(args.out))
    print(f"wrote {json_path} and {md_path}")
    instructions = built["instructions"]
    print(f"instructions:   {instructions['total']} {instructions['by_outcome']}")
    print(
        f"edges:          {built['edges']['total']}, conflicts {len(built['edges']['conflicts'])}"
    )
    print(f"versions:       {len(rows.section_versions)} sections, {len(rows.clauses)} clauses")
    print(f"against eCFR:   {built['oracle']['summary']}")
    if args.load:
        uri = args.mongodb_uri or os.environ.get("MONGODB_URI") or mongo.DEFAULT_URI
        try:
            store = mongo.connect(uri)
        except mongo.StoreUnavailableError as error:
            print(f"error: {error}\nStart it with `make mongo-up`.", file=sys.stderr)
            return 2
        with store:
            store.ensure_indexes()
            for collection, stats in materialize.write_rows(store, rows).items():
                print(f"{collection + ':':18}{stats}")
    return 0 if built["passed"] else 1


EMBEDDERS = ("fastembed", "hash", "none")


def _embedder(name: str | None, *, threads: int | None) -> Embedder | None:
    """``fastembed`` (the real model), ``hash`` (deterministic, for tests) or ``none``."""
    choice = name or os.environ.get("INFORCE_EMBEDDER") or "fastembed"
    if choice not in EMBEDDERS:
        raise SystemExit(f"error: unknown embedder {choice!r} (one of {', '.join(EMBEDDERS)})")
    if choice == "none":
        return None
    if choice == "hash":
        return HashEmbedder()
    return FastEmbedder(threads=threads)


def _cmd_embed(args: argparse.Namespace) -> int:
    uri = args.mongodb_uri or os.environ.get("MONGODB_URI") or mongo.DEFAULT_URI
    embedder = _embedder(args.embedder, threads=None)  # offline: every core
    if embedder is None:
        print("error: embed needs an embedder", file=sys.stderr)
        return 2
    try:
        store = mongo.connect(uri)
    except mongo.StoreUnavailableError as error:
        print(f"error: {error}\nStart it with `make mongo-up`.", file=sys.stderr)
        return 2
    with store:
        store.ensure_indexes()
        derived = Corpus.from_rows(
            store.find(DERIVED_CLAUSES, {}), store.find(SECTION_VERSIONS, {})
        )
        inputs = Retriever(derived).inputs()
        rows = embedding_rows(embedder, inputs, store.ids(EMBEDDINGS))
        stats = store.upsert(EMBEDDINGS, rows)
    print(f"model:          {embedder.model}")
    print(f"clause versions: {len(inputs)} ({len(set(inputs))} distinct texts)")
    print(f"embeddings:     {stats}")
    return 0


def _git_sha() -> str:
    import subprocess

    def git(*args: str) -> str:
        done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
        return done.stdout.strip()

    sha = git("rev-parse", "--short=12", "HEAD") or "unknown"
    return f"{sha}-dirty" if git("status", "--porcelain") else sha


def _cmd_eval_check(args: argparse.Namespace) -> int:
    from inforce.eval import gold
    from inforce.eval.labels import Labels

    tasks = gold.load(Path(args.gold))
    labels = Labels.from_data(_data_dir(args.data_dir))
    problems = [p for task in tasks for p in gold.check(task, labels)]
    counted = sum(2 if t.type == "boundary_pair" else 1 for t in tasks)
    print(f"gold tasks:     {counted} ({len(tasks)} entries)")
    for problem in problems:
        print(f"PROBLEM {problem}")
    unverified = sum(1 for t in tasks if t.verified_by is None)
    print(f"awaiting a person's second pass: {unverified} of {len(tasks)} entries")
    return 1 if problems else 0


def _cmd_eval_run(args: argparse.Namespace) -> int:
    from inforce.eval import assemble, gold, report, run, systems
    from inforce.eval.agent_system import (
        AgentSystem,
        ProviderPause,
        QuotaPause,
        summarise_runs,
    )
    from inforce.eval.labels import Labels
    from inforce.graph.build import read_inputs
    from inforce.llm import gateway as llm_gateway
    from inforce.llm.cassette import Mode
    from inforce.llm.config import ConfigError

    data_dir = _data_dir(args.data_dir)
    tasks = gold.load(Path(args.gold))
    if args.tasks:
        wanted_ids = {t.strip() for t in args.tasks.split(",") if t.strip()}
        unknown = wanted_ids - {t.id for t in tasks}
        if unknown:
            print(f"error: no gold tasks {sorted(unknown)}", file=sys.stderr)
            return 2
        tasks = [t for t in tasks if t.id in wanted_ids]
    if args.types:
        tasks = [t for t in tasks if t.type in {x.strip() for x in args.types.split(",")}]
    if args.interleave:
        tasks = run.interleave(tasks)
    labels = Labels.from_data(data_dir)
    problems = [p for task in tasks for p in gold.check(task, labels)]
    if problems:
        print(
            "error: the gold set does not match eCFR; run `inforce eval check-gold`",
            file=sys.stderr,
        )
        return 1
    embedder = FastEmbedder(threads=None)
    wanted = [name.strip() for name in args.systems.split(",") if name.strip()]
    chosen: list[systems.System] = []
    edges: dict[str, run.EdgeSource] = {}
    if any(name in wanted for name in ("B0", "B1", "B2")):
        chosen += [s for s in assemble.chunk_systems(data_dir, embedder) if s.name in wanted]
    agent: AgentSystem | None = None
    if "R" in wanted or "A" in wanted:
        inputs = read_inputs(data_dir)
        context = assemble.read_context(data_dir, embedder, inputs)
        if "R" in wanted:
            chosen.append(systems.RulesSystem(context))
            edges["R"] = assemble.rule_edges(inputs)
        if "A" in wanted:
            try:
                gateway = llm_gateway.from_environment(
                    cassettes=Path(args.cassette_dir), mode=Mode(args.cassettes),
                    provider=args.llm_provider,
                )  # fmt: skip
            except ConfigError as error:
                print(f"error: {error}", file=sys.stderr)
                return 2
            sandbox = None
            if any(t.type == "injection_canary" for t in tasks):
                sandbox = assemble.canary_sandbox(data_dir, embedder, inputs)
            agent = AgentSystem(gateway, context, sandbox=sandbox, verify=args.verify,
                                stop_on_quota=args.stop_on_quota)  # fmt: skip
            chosen.append(agent)
    try:
        result = run.run(tasks, chosen, labels, edges=edges)
    except QuotaPause as pause:
        print(
            f"paused: the provider's quota ran out ({pause}). Every call made so far is "
            "recorded: run the same command again later to continue.",
            file=sys.stderr,
        )
        return 3
    except ProviderPause as pause:
        print(
            f"paused: the provider failed ({pause}). Every call made so far is recorded: run the "
            "same command again later to continue.",
            file=sys.stderr,
        )
        return 4
    if agent is not None:
        result["systems"]["A"]["agent"] = summarise_runs(agent.runs)
        result["systems"]["A"]["runs"] = agent.runs
        result["llm"] = agent.gateway.label
        result["label"] = "agent" if wanted == ["A"] else "with-agent"
    result.update({
        "date": date.today().isoformat(), "git_sha": _git_sha(),
        "tasks": sum(2 if t.type == "boundary_pair" else 1 for t in tasks), "entries": len(tasks),
        "cite": systems.CITE, "depth": systems.DEPTH, "chunk_words": systems.CHUNK_WORDS,
        "embedder": embedder.model,
    })  # fmt: skip
    json_path, md_path = report.write(result, Path(args.reports))
    print(f"wrote {json_path} and {md_path}")
    if args.baselines:
        for path in report.write_baselines(result, Path(args.baselines)):
            print(f"wrote {path}")
    if args.readme:
        report.update_readme(result, Path(args.readme))
        print(f"updated the scoreboard in {args.readme}")
    print(report.scoreboard(result))
    return 0


def _cmd_verifier_set(args: argparse.Namespace) -> int:
    from inforce.eval import gold, verifier_eval
    from inforce.eval.labels import Labels

    labels = Labels.from_data(_data_dir(args.data_dir))
    pairs = verifier_eval.build(gold.load(Path(args.gold)), labels)
    verifier_eval.save(pairs, Path(args.out))
    kinds = Counter(p.kind for p in pairs)
    print(f"wrote {len(pairs)} pairs to {args.out}: {dict(sorted(kinds.items()))}")
    return 0


def _cmd_eval_verifier(args: argparse.Namespace) -> int:
    from inforce.eval import verifier_eval
    from inforce.llm import gateway as llm_gateway
    from inforce.llm.cassette import Mode
    from inforce.llm.config import ConfigError
    from inforce.verify.verifier import Verifier

    pairs = verifier_eval.load(Path(args.pairs))
    try:
        gateway = llm_gateway.from_environment(
            cassettes=Path(args.cassette_dir), mode=Mode(args.cassettes),
            provider=args.llm_provider,
        )  # fmt: skip
    except ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    report = verifier_eval.evaluate(pairs, Verifier(gateway))
    report.update({"date": date.today().isoformat(), "git_sha": _git_sha(),
                   "llm": gateway.label, "ledger": gateway.ledger.totals()})  # fmt: skip
    reports = Path(args.reports)
    reports.mkdir(parents=True, exist_ok=True)
    stem = reports / f"{report['date']}-{report['git_sha']}-verifier"
    stem.with_suffix(".json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n",
                                         encoding="utf-8")  # fmt: skip
    stem.with_suffix(".md").write_text(verifier_eval.markdown(report), encoding="utf-8")
    print(f"wrote {stem}.json and {stem}.md")
    print(verifier_eval.markdown(report))
    return 0


def _cmd_ask(args: argparse.Namespace) -> int:
    uri = args.mongodb_uri or os.environ.get("MONGODB_URI") or mongo.DEFAULT_URI
    try:
        store = mongo.connect(uri)
    except mongo.StoreUnavailableError as error:
        print(f"error: {error}", file=sys.stderr)  # the URI in it is redacted
        return 2
    try:
        return _ask(args, store)
    finally:
        store.close()


def _ask(args: argparse.Namespace, store: mongo.MongoStore) -> int:
    from inforce.agent.ask import Question, UnknownRun, ask, new_run_id, render, stored_question
    from inforce.agent.runlog import Retention
    from inforce.llm import gateway as llm_gateway
    from inforce.llm.cassette import Mode
    from inforce.llm.config import ConfigError
    from inforce.tools.context import load_context

    store.ensure_indexes()
    if args.resume:
        try:
            question = stored_question(store, args.resume)
        except UnknownRun as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
        run_id = args.resume
    else:
        if not args.question or args.as_of is None:
            print("error: give a question and --as-of, or --resume RUN_ID", file=sys.stderr)
            return 2
        known = args.known_at or date.today()
        question = Question(args.question, args.as_of, known)
        run_id = args.run_id or new_run_id()
    try:
        gateway = llm_gateway.from_environment(
            cassettes=Path(args.cassette_dir), mode=Mode(args.cassettes),
            provider=args.llm_provider,
        )  # fmt: skip
    except ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(f"run {run_id} ({gateway.label}); resume with: inforce ask --resume {run_id}",
          file=sys.stderr, flush=True)  # fmt: skip
    context = load_context(store, _embedder(args.embedder, threads=1), question.known_at)
    result = ask(store, gateway, context, question, run_id, verify=not args.no_verify,
                 retention=Retention())  # fmt: skip
    print(json.dumps(result.to_json(), indent=1, ensure_ascii=False) if args.json
          else render(result))  # fmt: skip
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from inforce.api.app import create_app

    uri = args.mongodb_uri or os.environ.get("MONGODB_URI") or mongo.DEFAULT_URI
    static = args.static_dir or os.environ.get("INFORCE_STATIC_DIR")
    port = args.port if args.port is not None else int(os.environ.get("PORT") or 8000)
    try:
        store = mongo.connect(uri)
    except mongo.StoreUnavailableError as error:
        print(f"error: {error}", file=sys.stderr)  # the URI in it is redacted
        return 2
    embedder = _embedder(args.embedder, threads=1)  # one query at a time: least memory
    app = create_app(
        store,
        static_dir=Path(static) if static else None,
        on_shutdown=store.close,
        embedder=embedder,
    )
    # Behind a host's proxy (Render, Docker), trust its X-Forwarded-* headers for scheme and
    # client address; nothing in the app makes security decisions from them.
    uvicorn.run(
        app,
        host=args.host,
        port=port,
        log_level="info",
        proxy_headers=True,
        forwarded_allow_ips=args.forwarded_allow_ips,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="inforce")
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="fetch listings and texts into the data dir")
    ingest.add_argument("--data-dir", help="default: $INFORCE_DATA_DIR or ./data")
    ingest.add_argument("--no-texts", action="store_true", help="listings and manifest only")
    ingest.add_argument("--refresh-listings", action="store_true", help="conditional re-fetch")
    ingest.set_defaults(handler=_cmd_ingest)

    parse = commands.add_parser("parse", help="parse every stored text and check it")
    parse.add_argument("--data-dir", help="default: $INFORCE_DATA_DIR or ./data")
    parse.add_argument("--doc", action="append", help="only this document id (repeatable)")
    parse.add_argument("--show", action="store_true", help="print each parsed tree")
    parse.set_defaults(handler=_cmd_parse)

    load = commands.add_parser("load", help="parse and write the corpus to MongoDB")
    load.add_argument("--data-dir", help="default: $INFORCE_DATA_DIR or ./data")
    load.add_argument("--doc", action="append", help="only this document id (repeatable)")
    load.add_argument("--mongodb-uri", help="default: $MONGODB_URI or the local replica set")
    load.set_defaults(handler=_cmd_load)

    serve = commands.add_parser("serve", help="run the read API (FastAPI) over MongoDB")
    serve.add_argument("--mongodb-uri", help="default: $MONGODB_URI or the local replica set")
    serve.add_argument("--host", default="127.0.0.1", help="0.0.0.0 in a container")
    serve.add_argument("--port", type=int, help="default: $PORT or 8000")
    serve.add_argument("--static-dir", help="a workbench build to serve too ($INFORCE_STATIC_DIR)")
    serve.add_argument(
        "--forwarded-allow-ips", default="127.0.0.1", help="proxies to trust; '*' in a container"
    )
    serve.add_argument(
        "--embedder",
        choices=EMBEDDERS,
        help="query encoder (default: $INFORCE_EMBEDDER or fastembed)",
    )
    serve.set_defaults(handler=_cmd_serve)

    embed = commands.add_parser("embed", help="embed the derived clauses into MongoDB (a cache)")
    embed.add_argument("--mongodb-uri", help="default: $MONGODB_URI or the local replica set")
    embed.add_argument("--embedder", choices=EMBEDDERS, help="default: fastembed")
    embed.set_defaults(handler=_cmd_embed)

    graph = commands.add_parser("graph", help="derive validity, check it against eCFR, report")
    graph.add_argument("--data-dir", help="default: $INFORCE_DATA_DIR or ./data")
    graph.add_argument("--out", default="eval/validity")
    graph.add_argument("--known-at", help="ISO date; default: the latest publication date")
    graph.add_argument("--load", action="store_true", help="write edges and versions to MongoDB")
    graph.add_argument("--mongodb-uri", help="default: $MONGODB_URI or the local replica set")
    graph.set_defaults(handler=_cmd_graph)

    report = commands.add_parser("report", help="write the parse-quality report")
    report.add_argument("--data-dir", help="default: $INFORCE_DATA_DIR or ./data")
    report.add_argument("--out", default="eval/parse_quality")
    report.set_defaults(handler=_cmd_report)

    evaluate = commands.add_parser("eval", help="the gold set and the eval runner")
    eval_commands = evaluate.add_subparsers(dest="action", required=True)
    ask_cmd = commands.add_parser("ask", help="answer a question as of a date, with citations")
    ask_cmd.add_argument("question", nargs="?", help="the question (omit with --resume)")
    ask_cmd.add_argument("--as-of", type=date.fromisoformat, help="the date the answer is about")
    ask_cmd.add_argument("--known-at", type=date.fromisoformat,
                         help="what InForce knew on this day (default: today)")  # fmt: skip
    ask_cmd.add_argument("--run-id", help="the run's id (default: a new one)")
    ask_cmd.add_argument("--resume", metavar="RUN_ID", help="continue a run that stopped")
    ask_cmd.add_argument("--no-verify", action="store_true", help="skip the verifier")
    ask_cmd.add_argument("--json", action="store_true", help="print the whole result as JSON")
    ask_cmd.add_argument("--mongodb-uri", help="default: $MONGODB_URI or the local replica set")
    ask_cmd.add_argument("--embedder", choices=EMBEDDERS, help="default: fastembed")
    ask_cmd.add_argument("--llm-provider", help="default: $INFORCE_LLM_PROVIDER or replay")
    ask_cmd.add_argument("--cassettes", choices=["passthrough", "record", "replay"],
                         default="passthrough")  # fmt: skip
    ask_cmd.add_argument("--cassette-dir", default="data/cassettes")
    ask_cmd.set_defaults(handler=_cmd_ask)
    vset = eval_commands.add_parser("verifier-set", help="build the verifier's evaluation set")
    vset.add_argument("--data-dir", help="default: $INFORCE_DATA_DIR or ./data")
    vset.add_argument("--gold", default="eval/gold")
    vset.add_argument("--out", default="eval/verifier/pairs.jsonl")
    vset.set_defaults(handler=_cmd_verifier_set)
    veval = eval_commands.add_parser("verifier", help="measure the verifier on its set")
    veval.add_argument("--pairs", default="eval/verifier/pairs.jsonl")
    veval.add_argument("--llm-provider", help="default: $INFORCE_LLM_PROVIDER or replay")
    veval.add_argument("--cassettes", choices=["replay", "record", "passthrough"],
                       default="replay")  # fmt: skip
    veval.add_argument("--cassette-dir", default="eval/cassettes")
    veval.add_argument("--reports", default="eval/reports")
    veval.set_defaults(handler=_cmd_eval_verifier)
    check_gold = eval_commands.add_parser("check-gold", help="check every gold label against eCFR")
    check_gold.add_argument("--data-dir", help="default: $INFORCE_DATA_DIR or ./data")
    check_gold.add_argument("--gold", default="eval/gold")
    check_gold.set_defaults(handler=_cmd_eval_check)
    eval_run = eval_commands.add_parser("run", help="run the systems on the gold set and report")
    eval_run.add_argument("--data-dir", help="default: $INFORCE_DATA_DIR or ./data")
    eval_run.add_argument("--gold", default="eval/gold")
    eval_run.add_argument("--systems", default="B0,B1,B2,R", help="B0, B1, B2, R, A (agent)")
    eval_run.add_argument("--tasks", help="only these gold task ids (comma-separated)")
    eval_run.add_argument("--types", help="only these task types (comma-separated)")
    eval_run.add_argument(
        "--llm-provider", help="the agent's provider: default $INFORCE_LLM_PROVIDER or replay"
    )
    eval_run.add_argument(
        "--cassettes", choices=["replay", "record", "passthrough"], default="replay",
        help="replay recordings only (default), record new ones, or call without recording",
    )  # fmt: skip
    eval_run.add_argument("--cassette-dir", default="eval/cassettes")
    eval_run.add_argument(
        "--verify",
        action="store_true",
        help="the agent's answers go through the verifier (DESIGN §13)",
    )
    eval_run.add_argument("--stop-on-quota", action="store_true", help="pause the batch when the "
                          "provider's quota runs out (exit 3) or the provider fails (exit 4), "
                          "instead of scoring a hand-off")  # fmt: skip
    eval_run.add_argument("--interleave", action="store_true", help="take the tasks in turn from "
                          "each type, so a long run covers every type early")  # fmt: skip
    eval_run.add_argument("--reports", default="eval/reports")
    eval_run.add_argument("--baselines", help="also write eval/baselines/<system>.json here")
    eval_run.add_argument("--readme", help="also update the scoreboard in this README")
    eval_run.set_defaults(handler=_cmd_eval_run)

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
