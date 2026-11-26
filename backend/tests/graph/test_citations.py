"""Citations in real clause text (31 CFR Chapter X, 2026-11) and their candidates."""

from __future__ import annotations

import pytest

from inforce.graph.citations import (
    CFR,
    DOC_NUMBER,
    FR,
    RELATIVE,
    RIN,
    STATUTE,
    USC,
    Corpus,
    Pages,
    find_citations,
    resolve,
)

PATHS = {
    "1010.605": {"c", "c/2", "c/2/iv", "e", "e/1", "e/1/i", "e/1/ii", "e/1/iii", "e/1/iv"},
    "1010.380": {"c", "c/1", "c/2", "c/2/xix", "c/2/xix/A", "f", "f/1", "f/7", "f/7/ii"},
    "1010.230": {"a", "b", "b/1", "b/2", "d", "d/1", "d/2", "h", "h/1"},
    "1010.311": set(), "1010.312": set(), "1010.313": set(), "1010.314": set(),
}  # fmt: skip
CORPUS = Corpus(
    sections=set(PATHS),
    parts={"1010", "1020"},
    paths=lambda section: PATHS.get(section),
    documents={"fr:2022-21020"},
    pages=[Pages("fr:2022-21020", 87, 59498, 59599)],
    subpart_of=lambda section: "C" if section == "1010.380" else None,
)


def kinds(text: str) -> list[tuple[str, str]]:
    return [(c.kind, c.text) for c in find_citations(text)]


def test_the_citation_forms() -> None:
    text = (
        "As defined in § 1010.230(b)(1) and 31 CFR 1010.605(e)(1), see §§ 1010.311 through "
        "1010.314 and part 1020 of this chapter; paragraphs (d)(1) and (2) of this section apply "
        "under this subpart, 31 U.S.C. 5318(h), 87 FR 59498, FR Doc. 2022-21020, RIN 1506-AB49."
    )
    assert kinds(text) == [
        (CFR, "§ 1010.230(b)(1)"),
        (CFR, "31 CFR 1010.605(e)(1)"),
        (CFR, "§§ 1010.311 through 1010.314"),
        (CFR, "part 1020 of this chapter"),
        (RELATIVE, "paragraphs (d)(1) and (2) of this section"),
        (RELATIVE, "this subpart"),
        (USC, "31 U.S.C. 5318(h)"),
        (FR, "87 FR 59498"),
        (DOC_NUMBER, "FR Doc. 2022-21020"),
        (RIN, "RIN 1506-AB49"),
    ]


def test_a_paragraph_of_a_statute_is_not_a_relative_reference() -> None:
    """§ 1010.380(c)(2)(xix)(C): "A trust described in paragraph (1) or (2) of section 4947(a)
    of the Code." """
    (citation,) = find_citations("A trust described in paragraph (1) or (2) of section 4947(a)")
    assert citation.kind == STATUTE
    assert resolve(citation, CORPUS, citing_section="1010.380") == (
        [], "a statute is outside the corpus",
    )  # fmt: skip


def top(text: str, section: str | None = None, path: str | None = None) -> list[tuple[str, float]]:
    (citation,) = find_citations(text)
    candidates, _ = resolve(citation, CORPUS, citing_section=section, citing_path=path)
    return [(c.target, c.score) for c in candidates]


def test_full_and_relative_paragraphs_resolve_with_certainty() -> None:
    assert top("§ 1010.230(b)(1)") == [("31 CFR 1010.230(b)(1)", 1.0)]
    assert top("paragraphs (d)(1) and (2) of this section", "1010.230", "h/1") == [
        ("31 CFR 1010.230(d)(1)", 1.0), ("31 CFR 1010.230(d)(2)", 1.0),
    ]  # fmt: skip
    assert top("this section", "1010.230", "b") == [("31 CFR 1010.230", 1.0)]
    assert top("this subpart", "1010.380", "c") == [("31 CFR part 1010 subpart C", 1.0)]


def test_a_stale_reference_gets_a_low_score_and_the_reason() -> None:
    """§ 1010.605(c)(2)(iv) still cites (e)(1)(x), which 2020-20325 removed."""
    (citation,) = find_citations("paragraph (e)(1)(x) of this section")
    candidates, _ = resolve(citation, CORPUS, citing_section="1010.605", citing_path="c/2/iv")
    assert [(c.path, c.score) for c in candidates] == [("e/1/x", 0.4)]
    assert "no such paragraph" in candidates[0].reason


def test_a_partial_designation_gives_every_reading_nearest_first() -> None:
    """ "paragraph (ii)" inside (f)(7): the citing paragraph's own (ii) is the only one there."""
    assert top("paragraph (ii)", "1010.380", "f/7") == [("31 CFR 1010.380(f)(7)(ii)", 0.9)]
    # Inside (c)(2)(xix)(A), "paragraph (2)" fits two levels; only (c)(2) exists.
    assert top("paragraph (2)", "1010.380", "c/2/xix/A") == [("31 CFR 1010.380(c)(2)", 0.7)]


def test_ranges_lists_and_parts() -> None:
    assert top("§§ 1010.311 through 1010.314") == [
        ("31 CFR 1010.311", 1.0), ("31 CFR 1010.312", 1.0), ("31 CFR 1010.313", 1.0),
        ("31 CFR 1010.314", 1.0),
    ]  # fmt: skip
    assert top("§§ 1010.311 and 1010.313") == [("31 CFR 1010.311", 1.0), ("31 CFR 1010.313", 1.0)]
    assert top("part 1020 of this chapter") == [("31 CFR part 1020", 1.0)]


@pytest.mark.parametrize(
    ("text", "note"),
    [
        ("26 CFR 1.6050", "title 26 of the CFR is outside the corpus"),
        ("31 CFR 1.11", "§ 1.11 is outside 31 CFR Chapter X"),
        ("part 501", "part 501 is outside 31 CFR Chapter X"),
        ("12 U.S.C. 1829b", "the United States Code is outside the corpus"),
        ("90 FR 13688", "90 FR 13688 is in no document of the corpus"),
        ("FR Doc. 2025-05199", "fr:2025-05199 is not in the corpus"),
    ],
)
def test_citations_the_corpus_cannot_answer_say_why(text: str, note: str) -> None:
    (citation,) = find_citations(text)
    assert resolve(citation, CORPUS) == ([], note)


def test_federal_register_pages_and_document_numbers() -> None:
    assert top("87 FR 59498") == [("fr:2022-21020", 1.0)]
    assert top("87 FR 59550") == [("fr:2022-21020", 0.9)]  # a page inside the document
    assert top("FR Doc. 2022-21020") == [("fr:2022-21020", 1.0)]


def test_a_relative_reference_needs_its_section() -> None:
    (citation,) = find_citations("paragraph (b) of this section")
    assert resolve(citation, CORPUS) == ([], "a relative reference needs the citing section")
