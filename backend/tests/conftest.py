"""Shared test configuration.

Hypothesis: property tests check correctness, not speed, so the per-example deadline is off (it
caused spurious failures on a memory-starved laptop). On CI (``CI`` is set by GitHub Actions) the
search is derandomized, so a CI run is reproducible; locally it stays random to keep exploring.
"""

from __future__ import annotations

import os

from hypothesis import settings

settings.register_profile("local", deadline=None)
settings.register_profile("ci", deadline=None, derandomize=True)
settings.load_profile("ci" if os.environ.get("CI") else "local")
