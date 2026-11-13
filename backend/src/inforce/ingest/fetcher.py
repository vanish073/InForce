"""A polite, API-only HTTP fetcher (ADR-012).

* **Allow-list.** Every URL, including redirect targets, must fully match one of a few API
  patterns. HTML pages are never fetched (SOURCES.md §1).
* **Politeness.** At most one request per ``min_interval_s`` per host, exponential backoff with
  jitter on 429 and 5xx (honouring ``Retry-After``), compression, an honest ``User-Agent``.
* **Cache first.** A URL fetched before is served from the raw store without any request, unless
  ``refresh=True``, which sends a conditional GET (``If-None-Match`` / ``If-Modified-Since``).
* **Logged.** Every network attempt, successful or not, appends one ``fetch_log`` record.

Time and transport are injected, so tests run against ``httpx.MockTransport`` with a fake clock:
no network, no real sleeping.
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol
from urllib.parse import urljoin, urlsplit

import httpx

from inforce import __version__
from inforce.domain.ids import stable_id
from inforce.ingest.store import Catalog, RawStore, sha256_hex

USER_AGENT = f"InForce/{__version__} (research; +https://github.com/vanish073/InForce)"

_SECTION = r"\d{4}\.\d+[a-z]?"
_DATE = r"\d{4}-\d{2}-\d{2}"
API_PATTERNS: tuple[str, ...] = (
    r"https://www\.ecfr\.gov/api/versioner/v1/titles\.json",
    r"https://www\.ecfr\.gov/api/versioner/v1/versions/title-31\.json\?part=\d{4}",
    rf"https://www\.ecfr\.gov/api/versioner/v1/structure/{_DATE}/title-31\.json",
    rf"https://www\.ecfr\.gov/api/versioner/v1/full/{_DATE}/title-31\.xml\?part=\d{{4}}&section={_SECTION}",
    r"https://www\.federalregister\.gov/api/v1/documents(?:\.json)?\?[^#\s]+",
    r"https://www\.federalregister\.gov/api/v1/documents/[0-9A-Za-z-]+\.json(?:\?[^#\s]+)?",
    r"https://www\.federalregister\.gov/documents/full_text/xml/\d{4}/\d{2}/\d{2}/[0-9A-Za-z-]+\.xml",
)
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECTS = 3


class FetchError(RuntimeError):
    """A fetch failed for good: disallowed URL, non-retryable status, or retries exhausted."""


class DisallowedURLError(FetchError):
    pass


@dataclass(frozen=True, slots=True)
class AllowList:
    patterns: tuple[re.Pattern[str], ...]

    @classmethod
    def of(cls, *patterns: str) -> AllowList:
        return cls(tuple(re.compile(p) for p in patterns))

    def allows(self, url: str) -> bool:
        return any(p.fullmatch(url) for p in self.patterns)

    def check(self, url: str) -> None:
        if not self.allows(url):
            raise DisallowedURLError(f"URL is not on the API allow-list: {url}")


DEFAULT_ALLOW_LIST = AllowList.of(*API_PATTERNS)


class Clock(Protocol):
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...
    def now(self) -> datetime: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class FetchPolicy:
    min_interval_s: float = 1.5
    max_attempts: int = 8  # with the 60 s cap: about 3 minutes before giving up on a URL
    backoff_base_s: float = 2.0
    backoff_cap_s: float = 60.0
    timeout_s: float = 60.0

    def __post_init__(self) -> None:
        if self.min_interval_s < 1.0:
            raise ValueError("min_interval_s below 1 s is not polite for these APIs")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")


@dataclass(frozen=True, slots=True)
class FetchResult:
    url: str
    sha256: str
    status: int
    content_type: str | None
    from_cache: bool


@dataclass(slots=True)
class _HostState:
    last_request: float | None = None


@dataclass
class PoliteFetcher:
    store: RawStore
    catalog: Catalog
    transport: httpx.BaseTransport | None = None
    clock: Clock = field(default_factory=SystemClock)
    policy: FetchPolicy = field(default_factory=FetchPolicy)
    allow_list: AllowList = DEFAULT_ALLOW_LIST
    user_agent: str = USER_AGENT
    seed: int = 0
    requests_made: int = 0
    _hosts: dict[str, _HostState] = field(default_factory=dict)
    _client: httpx.Client | None = None
    _rng: random.Random = field(init=False)

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)

    # -- public API ------------------------------------------------------------------------------

    def fetch(self, url: str, *, refresh: bool = False) -> FetchResult:
        """Return the content of ``url``, from the cache when possible (see module docstring)."""
        self.allow_list.check(url)
        cache_id = stable_id("http_cache", url)
        cached = self.catalog.http_cache.get(cache_id)
        if cached is not None and cached["sha256"] in self.store and not refresh:
            return _from_cache(url, cached)

        headers = {"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"}
        if cached is not None and cached["sha256"] in self.store:
            if cached.get("etag"):
                headers["If-None-Match"] = cached["etag"]
            if cached.get("last_modified"):
                headers["If-Modified-Since"] = cached["last_modified"]

        response = self._get_with_retries(url, headers)
        if response.status_code == 304:
            if cached is None:
                raise FetchError(f"HTTP 304 without a cached copy for {url}")
            return _from_cache(url, cached)

        digest = self.store.put(response.content)
        content_type = response.headers.get("content-type")
        self.catalog.http_cache.upsert(
            {
                "_id": cache_id,
                "url": url,
                "sha256": digest,
                "status": response.status_code,
                "content_type": content_type,
                "etag": response.headers.get("etag"),
                "last_modified": response.headers.get("last-modified"),
                "bytes": len(response.content),
            }
        )
        return FetchResult(url, digest, response.status_code, content_type, False)

    def read(self, url: str, *, refresh: bool = False) -> bytes:
        """Fetch ``url`` (cache first) and return its bytes."""
        return self.store.get(self.fetch(url, refresh=refresh).sha256)

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self) -> PoliteFetcher:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- internals -------------------------------------------------------------------------------

    def _client_for_requests(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                transport=self.transport, timeout=self.policy.timeout_s, follow_redirects=False
            )
        return self._client

    def _wait_turn(self, url: str) -> None:
        host = urlsplit(url).netloc
        state = self._hosts.setdefault(host, _HostState())
        now = self.clock.monotonic()
        if state.last_request is not None:
            wait = self.policy.min_interval_s - (now - state.last_request)
            if wait > 0:
                self.clock.sleep(wait)
                now = self.clock.monotonic()
        state.last_request = now

    def _backoff(self, attempt: int, retry_after: str | None) -> float:
        hinted = _parse_retry_after(retry_after, self.clock.now())
        if hinted is not None:
            return min(hinted, self.policy.backoff_cap_s)
        delay = min(self.policy.backoff_base_s * 2.0 ** (attempt - 1), self.policy.backoff_cap_s)
        return delay + self._rng.uniform(0, delay / 4)

    def _log(self, url: str, attempt: int, started: datetime, **fields: object) -> None:
        started_at = started.isoformat()
        self.catalog.fetch_log.upsert(
            {
                "_id": stable_id("fetch_log", url, started_at, str(attempt)),
                "url": url,
                "attempt": attempt,
                "started_at": started_at,
                **fields,
            }
        )

    def _get_with_retries(self, url: str, headers: dict[str, str]) -> httpx.Response:
        target = url
        redirects = 0
        attempt = 0
        while True:
            attempt += 1
            self._wait_turn(target)
            started = self.clock.now()
            self.requests_made += 1
            try:
                response = self._client_for_requests().get(target, headers=headers)
                response.read()
            except httpx.TransportError as error:
                self._log(target, attempt, started, status=None, error=type(error).__name__)
                if attempt >= self.policy.max_attempts:
                    reason = f"{type(error).__name__} for {target} after {attempt} attempts"
                    raise FetchError(reason) from error
                self.clock.sleep(self._backoff(attempt, None))
                continue

            status = response.status_code
            self._log(
                target,
                attempt,
                started,
                status=status,
                bytes=len(response.content),
                sha256=sha256_hex(response.content) if status == 200 else None,
            )
            if status in (200, 304):
                return response
            if status in _REDIRECT_STATUS:
                location = response.headers.get("location")
                if not location or redirects >= _MAX_REDIRECTS:
                    raise FetchError(f"bad or too many redirects from {target}")
                target = urljoin(target, location)
                self.allow_list.check(target)  # a redirect must stay on the allow-list
                redirects += 1
                attempt = 0
                continue
            if status in RETRYABLE_STATUS and attempt < self.policy.max_attempts:
                self.clock.sleep(self._backoff(attempt, response.headers.get("retry-after")))
                continue
            raise FetchError(f"HTTP {status} for {target} (attempt {attempt})")


def _from_cache(url: str, cached: dict[str, object]) -> FetchResult:
    content_type = cached["content_type"]
    return FetchResult(
        url=url,
        sha256=str(cached["sha256"]),
        status=int(str(cached["status"])),
        content_type=content_type if isinstance(content_type, str) else None,
        from_cache=True,
    )


def _parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds to wait from a ``Retry-After`` header (delta-seconds or an HTTP date)."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - now).total_seconds())
