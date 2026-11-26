"""The corpus loader, end to end on the offline corpus, against both stores.

The Shift 04 criterion: every manifest record loads, and a second load is a no-op.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from inforce.ingest.store import Catalog, RawStore
from inforce.store.base import Store
from inforce.store.load import load_corpus
from inforce.store.records import CLAUSE_ON_INSERT
from inforce.store.schema import CLAUSE_VERSIONS, DOCUMENTS, FETCH_LOG

MANIFEST = 357 + 150  # section versions (by date) + Federal Register rules and proposed rules
WITHOUT_TEXT = 1 + 14 + 6  # a removed section, reserved ranges, pre-2000 FR documents


def test_load_twice_changes_nothing(fixture_corpus: Path, store: Store) -> None:
    first = load_corpus(fixture_corpus, store)
    assert first.ok
    assert (first.parsed, first.without_text) == (MANIFEST - WITHOUT_TEXT, WITHOUT_TEXT)
    assert first.documents.inserted == MANIFEST
    assert first.clauses.inserted == store.count(CLAUSE_VERSIONS) > MANIFEST
    assert first.fetch_log.inserted == len(Catalog(fixture_corpus).fetch_log)
    after_first = store.snapshot()

    second = load_corpus(fixture_corpus, store)
    assert second.ok
    assert second.changed == 0
    assert second.documents.unchanged == MANIFEST
    assert second.clauses.unchanged == first.clauses.inserted
    assert store.snapshot() == after_first


def test_store_mirrors_the_catalog(fixture_corpus: Path, store: Store) -> None:
    load_corpus(fixture_corpus, store)
    assert store.ids(DOCUMENTS) == {r["_id"] for r in Catalog(fixture_corpus).documents}
    assert store.count(FETCH_LOG) == len(Catalog(fixture_corpus).fetch_log)
    statuses = {
        status: len(store.find(DOCUMENTS, {"parse.status": status}))
        for status in ("parsed", "no_text", "failed")
    }
    assert statuses == {"parsed": MANIFEST - WITHOUT_TEXT, "no_text": WITHOUT_TEXT, "failed": 0}
    clauses = store.find(CLAUSE_VERSIONS, {"doc_id": "ecfr:31/1010.380@2024-01-01"})
    assert {c["path"] for c in clauses} >= {"", "a/1/ii", "a/1/ii~2", "d/1/i/C/2"}
    assert all(c["validity"] == [] and c["first_recorded_at"] is None for c in clauses)
    assert store.find(CLAUSE_VERSIONS, {"doc_id": "ecfr:31/1010.655@2020-08-10"}) == []


def test_reload_keeps_what_later_stages_wrote(fixture_corpus: Path, store: Store) -> None:
    load_corpus(fixture_corpus, store, only={"fr:2025-05199"})
    row = store.find(CLAUSE_VERSIONS, {"doc_id": "fr:2025-05199", "path": ""})[0]
    timeline = [{"recorded_at": "2026-11-15", "valid": {"from": "2025-03-26", "until": None}}]
    store.upsert(CLAUSE_VERSIONS, [{"_id": row["_id"], "validity": timeline}], CLAUSE_ON_INSERT)
    again = load_corpus(fixture_corpus, store, only={"fr:2025-05199"})
    assert again.changed == 0
    assert store.get(CLAUSE_VERSIONS, row["_id"])["validity"] == timeline  # type: ignore[index]


def test_documents_gone_from_the_catalog_are_removed(fixture_corpus: Path, store: Store) -> None:
    load_corpus(fixture_corpus, store)
    store.upsert(DOCUMENTS, [{"_id": "fr:0000-00000"}])
    store.replace_clauses("fr:0000-00000", [{"_id": "cv_x", "doc_id": "fr:0000-00000",
                                             "path": ""}], {})  # fmt: skip
    report = load_corpus(fixture_corpus, store)
    assert report.removed.deleted == 2
    assert report.changed == 2
    assert "fr:0000-00000" not in store.ids(DOCUMENTS)


def test_load_of_some_documents_touches_only_them(fixture_corpus: Path, store: Store) -> None:
    store.upsert(DOCUMENTS, [{"_id": "fr:keep-me"}])
    report = load_corpus(fixture_corpus, store, only={"ecfr:31/1010.230@2016-12-23"})
    assert report.documents.inserted == 1
    assert report.removed.deleted == 0
    assert store.ids(DOCUMENTS) == {"fr:keep-me", "ecfr:31/1010.230@2016-12-23"}


def test_changed_text_replaces_the_documents_clauses(
    fixture_corpus: Path, tmp_path: Path, store: Store
) -> None:
    data = tmp_path / "data"
    shutil.copytree(fixture_corpus, data)
    doc_id = "ecfr:31/1010.200@2016-12-23"  # a synthetic text: one heading, no paragraphs
    load_corpus(data, store, only={doc_id})
    before = {c["_id"] for c in store.find(CLAUSE_VERSIONS, {"doc_id": doc_id})}

    xml = b'<DIV8 N="1010.200" TYPE="SECTION"><HEAD>H</HEAD><P>(a) A.</P><P>(b) B.</P></DIV8>'
    catalog = Catalog(data)
    record = catalog.documents.get(doc_id)
    assert record is not None
    catalog.documents.upsert({**record, "sha256": RawStore(data).put(xml)})
    catalog.save()
    report = load_corpus(data, store, only={doc_id})
    after = store.find(CLAUSE_VERSIONS, {"doc_id": doc_id})
    assert [c["path"] for c in sorted(after, key=lambda c: c["order"])] == ["", "a", "b"]
    assert report.clauses.deleted == len(before)  # the root's text changed too: a new id
    assert report.clauses.inserted == 3
    assert report.documents.updated == 1


def test_a_text_that_cannot_be_parsed_is_recorded_and_fails_the_load(
    fixture_corpus: Path, tmp_path: Path, store: Store
) -> None:
    data = tmp_path / "data"
    shutil.copytree(fixture_corpus, data)
    doc_id = "ecfr:31/1010.200@2016-12-23"
    catalog = Catalog(data)
    record = catalog.documents.get(doc_id)
    assert record is not None
    wrong = b'<DIV8 N="9999.1" TYPE="SECTION"><HEAD>Another section</HEAD></DIV8>'
    catalog.documents.upsert({**record, "sha256": RawStore(data).put(wrong)})
    catalog.save()
    report = load_corpus(data, store, only={doc_id})
    assert not report.ok
    assert report.failed == [(doc_id, "ValueError: " + f"{doc_id}: text is § 9999.1, expected "
                              "§ 1010.200")]  # fmt: skip
    row = store.get(DOCUMENTS, doc_id)
    assert row is not None
    assert row["parse"]["status"] == "failed"
    assert store.find(CLAUSE_VERSIONS, {"doc_id": doc_id}) == []
