"""Reciprocal Rank Fusion, keeping each ranker's contribution (DESIGN §9)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

K = 60


@dataclass(slots=True)
class Fused:
    key: int
    score: float = 0.0
    ranks: dict[str, int] = field(default_factory=dict)  # ranker → 1-based rank
    contributions: dict[str, float] = field(default_factory=dict)


def rrf(rankings: Mapping[str, Sequence[int]], *, k: int = K) -> list[Fused]:
    """``score = Σ 1 / (k + rank)`` over the rankers that ranked an item; best first (ties: key)."""
    fused: dict[int, Fused] = {}
    for name, ranking in rankings.items():
        for rank, key in enumerate(ranking, 1):
            item = fused.setdefault(key, Fused(key))
            share = 1.0 / (k + rank)
            item.score += share
            item.ranks[name] = rank
            item.contributions[name] = share
    return sorted(fused.values(), key=lambda item: (-item.score, item.key))
