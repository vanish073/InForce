"""A tokenizer that keeps references whole (DESIGN §9).

Words are lowercased; a short list of function words is dropped. References are kept as single
tokens **and** split into their parts, so "§ 1010.230(b)(1)" matches a query for "1010.230(b)(1)",
for "1010.230" and for "(b)(1)":

* CFR sections with a designation: ``1010.230(b)(1)`` → ``1010.230(b)(1)``, ``1010.230``,
  ``(b)(1)``;
* paragraph designations: ``(a)(1)(ii)`` → ``(a)(1)(ii)``;
* Federal Register citations: ``87 FR 59498`` → ``87fr59498``;
* U.S.C. citations: ``31 U.S.C. 5318(h)`` → ``31usc5318``, ``31usc5318(h)``.
"""

from __future__ import annotations

import re
import unicodedata

STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "such",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "this",
        "those",
        "to",
        "was",
        "were",
        "which",
        "with",
    }
)
_DES = r"(?:\(\s*[0-9a-zA-Z]{1,6}\s*\))+"
_REFERENCE = re.compile(
    r"(?P<fr>\b(?P<vol>\d{1,3})\s+FR\s+(?P<page>\d{1,6})\b)"
    r"|(?P<usc>\b(?P<title>\d{1,2})\s+U\.\s?S\.\s?C\.\s+(?P<usec>\d+[a-z]*(?:-\d+[a-z]*)?)"
    r"(?P<udes>" + _DES + r")?)"
    r"|(?P<cfr>\b(?P<sec>\d{2,4}\.\d{1,4}[a-z]?)(?P<des>" + _DES + r")?)"
    r"|(?P<para>" + _DES + r")"
)
_WORD = re.compile(r"[a-z0-9]+(?:['-][a-z0-9]+)*")


def _compact(designation: str) -> str:
    return re.sub(r"\s+", "", designation)


def tokens(text: str) -> list[str]:
    """The tokens of ``text``, in order (a reference's whole form, then its parts)."""
    text = unicodedata.normalize("NFKC", text)
    found: list[str] = []
    position = 0
    for match in _REFERENCE.finditer(text):
        found += _words(text[position : match.start()])
        position = match.end()
        if match.group("fr"):
            found.append(f"{match.group('vol')}fr{match.group('page')}")
        elif match.group("usc"):
            base = f"{match.group('title')}usc{match.group('usec').lower()}"
            found.append(base)
            if match.group("udes"):
                found.append(base + _compact(match.group("udes")).lower())
        elif match.group("cfr"):
            section = match.group("sec").lower()
            if match.group("des"):
                designation = _compact(match.group("des"))
                found += [section + designation, section, designation]
            else:
                found.append(section)
        else:
            found.append(_compact(match.group("para")))
    found += _words(text[position:])
    return found


def _words(text: str) -> list[str]:
    """Lowercased words without function words; "FinCEN's" is "fincen"."""
    text = text.lower().replace("\u2019", "'")
    found = (w.removesuffix("'s") for w in _WORD.findall(text))
    return [w for w in found if w not in STOPWORDS]
