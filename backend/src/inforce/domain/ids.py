"""Deterministic identifiers.

Every id is derived from content, so re-running ingest or parsing produces the same ids and the
pipeline stays idempotent: an upsert of the same thing is a no-op.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

_WHITESPACE = re.compile(r"\s+")
# Invisible format characters that text extraction leaks into otherwise identical text: soft
# hyphen, zero-width space, word joiner and byte-order mark. ZWJ/ZWNJ are kept, because they are
# meaningful in Indic scripts.
_INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200b\u2060\ufeff"))
_SEPARATOR = "\x1f"  # ASCII unit separator: cannot appear in normalised text or our id parts
ID_HEX_LENGTH = 32  # 128 bits: collisions are not a practical concern at our scale


def normalize_text(text: str) -> str:
    """Canonical form of clause text for hashing.

    NFKC folds compatibility characters that PDF extraction produces (ligatures such as "ﬁ",
    non-breaking and full-width spaces). Invisible format characters (soft hyphen, zero-width
    space, word joiner, byte-order mark) are removed. Whitespace runs collapse to one space. Case
    and punctuation are kept, because in regulation they can change meaning.

    Every content id depends on this function, so changing it changes every id.
    """
    folded = unicodedata.normalize("NFKC", text).translate(_INVISIBLE)
    return _WHITESPACE.sub(" ", folded).strip()


def text_sha(text: str) -> str:
    """sha256 (hex) of the normalised text."""
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def stable_id(namespace: str, *parts: str) -> str:
    """A deterministic id from a namespace and ordered parts.

    The namespace keeps ids of different kinds apart, even when their parts are equal. Parts are
    joined with a separator they may not contain, so ``("a", "bc")`` and ``("ab", "c")`` differ.
    """
    for value in (namespace, *parts):
        if not isinstance(value, str):
            raise TypeError(f"id parts must be str, got {type(value).__name__}")
        if _SEPARATOR in value:
            raise ValueError("id parts must not contain the unit separator")
    if not namespace:
        raise ValueError("namespace must be non-empty")
    payload = _SEPARATOR.join((namespace, *parts)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:ID_HEX_LENGTH]


def clause_version_id(doc_id: str, path: str, clause_text_sha: str) -> str:
    """Id of one version of one clause: same document, path and text give the same id."""
    return "cv_" + stable_id("clause_version", doc_id, path, clause_text_sha)
