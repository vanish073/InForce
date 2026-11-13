from __future__ import annotations

from datetime import date
from pathlib import Path

import httpx
import pytest

from inforce.ingest import ecfr, federal_register
from inforce.ingest.fetcher import (
    DEFAULT_ALLOW_LIST,
    DisallowedURLError,
    FetchError,
    FetchPolicy,
    PoliteFetcher,
)
from inforce.ingest.store import Catalog, RawStore
from tests.ingest.fakes import FakeClock, Handler, Recorder

TITLES = ecfr.titles_url()
PART_1010 = ecfr.versions_url("1010")
FR_LISTING = federal_register.documents_url("RULE")


def make(tmp_path: Path, handler: Handler, **policy: float) -> tuple[PoliteFetcher, Recorder]:
    recorder = Recorder(handler)
    fetcher = PoliteFetcher(
        store=RawStore(tmp_path),
        catalog=Catalog(tmp_path),
        transport=recorder.transport(),
        clock=FakeClock(),
        policy=FetchPolicy(**policy),  # type: ignore[arg-type]
    )
    return fetcher, recorder


def ok(body: bytes = b"{}", **headers: str) -> Handler:
    return lambda request: httpx.Response(200, content=body, headers=headers)


# -- allow-list --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        TITLES,
        PART_1010,
        ecfr.structure_url(date(2026, 11, 6)),
        "https://www.ecfr.gov/api/versioner/v1/full/2016-12-23/title-31.xml?part=1010&section=1010.230",
        FR_LISTING,
        "https://www.federalregister.gov/api/v1/documents?conditions%5Btype%5D%5B%5D=RULE&page=2",
        "https://www.federalregister.gov/api/v1/documents/2025-05199.json",
        "https://www.federalregister.gov/documents/full_text/xml/2025/03/26/2025-05199.xml",
    ],
)
def test_allow_list_accepts_api_urls(url: str) -> None:
    assert DEFAULT_ALLOW_LIST.allows(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.ecfr.gov/current/title-31/chapter-X",  # an HTML page
        "https://www.federalregister.gov/documents/2025/03/26/2025-05199/beneficial-ownership",
        "http://www.ecfr.gov/api/versioner/v1/titles.json",  # not https
        "https://ecfr.gov/api/versioner/v1/titles.json",  # other host
        "https://www.ecfr.gov/api/versioner/v1/titles.json?x=1",  # extra query
        "https://www.ecfr.gov/api/versioner/v1/versions/title-12.json?part=1010",  # other title
        # no section parameter:
        "https://www.ecfr.gov/api/versioner/v1/full/2016-12-23/title-31.xml?part=1010",
        "https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=12746&Mode=0",
        "https://evil.example/https://www.ecfr.gov/api/versioner/v1/titles.json",
    ],
)
def test_allow_list_rejects_everything_else(tmp_path: Path, url: str) -> None:
    assert not DEFAULT_ALLOW_LIST.allows(url)
    fetcher, recorder = make(tmp_path, ok())
    with pytest.raises(DisallowedURLError):
        fetcher.fetch(url)
    assert recorder.requests == []


def test_policy_refuses_impolite_settings() -> None:
    with pytest.raises(ValueError, match="polite"):
        FetchPolicy(min_interval_s=0.5)
    with pytest.raises(ValueError, match="max_attempts"):
        FetchPolicy(max_attempts=0)


# -- requests, politeness, logging ---------------------------------------------------------------


def test_sends_honest_headers_and_stores_content(tmp_path: Path) -> None:
    fetcher, recorder = make(tmp_path, ok(b'{"titles": []}', etag='"v1"'))
    result = fetcher.fetch(TITLES)
    request = recorder.requests[0]
    assert request.headers["user-agent"].startswith("InForce/")
    assert "github.com" in request.headers["user-agent"]
    assert "gzip" in request.headers["accept-encoding"]
    assert not result.from_cache
    assert fetcher.store.get(result.sha256) == b'{"titles": []}'
    cached = fetcher.catalog.http_cache.get(next(iter(fetcher.catalog.http_cache))["_id"])
    assert cached is not None
    assert cached["etag"] == '"v1"'


def test_waits_between_requests_to_the_same_host_only(tmp_path: Path) -> None:
    fetcher, _ = make(tmp_path, ok())
    clock = fetcher.clock
    assert isinstance(clock, FakeClock)
    fetcher.fetch(TITLES)
    fetcher.fetch(PART_1010)  # same host: must wait 1.5 s
    fetcher.fetch(FR_LISTING)  # other host: no wait
    assert clock.sleeps == [pytest.approx(1.5)]


def test_cache_hit_makes_no_request(tmp_path: Path) -> None:
    fetcher, recorder = make(tmp_path, ok(b"[1]"))
    first = fetcher.fetch(TITLES)
    second = fetcher.fetch(TITLES)
    assert len(recorder.requests) == 1
    assert second.from_cache
    assert second.sha256 == first.sha256
    assert len(fetcher.catalog.fetch_log) == 1  # cache hits are not network attempts


def test_refresh_sends_conditional_get_and_keeps_cache_on_304(tmp_path: Path) -> None:
    responses = iter(
        [
            httpx.Response(200, content=b"v1", headers={"etag": '"e1"', "last-modified": "x"}),
            httpx.Response(304),
        ]
    )
    fetcher, recorder = make(tmp_path, lambda request: next(responses))
    first = fetcher.fetch(TITLES)
    again = fetcher.fetch(TITLES, refresh=True)
    assert recorder.requests[1].headers["if-none-match"] == '"e1"'
    assert recorder.requests[1].headers["if-modified-since"] == "x"
    assert again.from_cache
    assert again.sha256 == first.sha256
    assert sorted(r["status"] for r in fetcher.catalog.fetch_log) == [200, 304]


def test_retries_5xx_with_backoff_then_succeeds(tmp_path: Path) -> None:
    responses = iter([httpx.Response(503), httpx.Response(502), httpx.Response(200, content=b"ok")])
    fetcher, recorder = make(tmp_path, lambda request: next(responses))
    result = fetcher.fetch(TITLES)
    assert fetcher.store.get(result.sha256) == b"ok"
    assert len(recorder.requests) == 3
    clock = fetcher.clock
    assert isinstance(clock, FakeClock)
    backoffs = clock.sleeps
    assert 2.0 <= backoffs[0] <= 2.5  # base 2 s plus up to 25% jitter
    assert 4.0 <= backoffs[-1] <= 5.0
    assert len(fetcher.catalog.fetch_log) == 3  # every attempt is logged


def test_honours_retry_after_seconds(tmp_path: Path) -> None:
    responses = iter([httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(200)])
    fetcher, _ = make(tmp_path, lambda request: next(responses))
    fetcher.fetch(TITLES)
    clock = fetcher.clock
    assert isinstance(clock, FakeClock)
    assert clock.sleeps == [7.0]


def test_gives_up_after_max_attempts(tmp_path: Path) -> None:
    fetcher, recorder = make(tmp_path, lambda request: httpx.Response(500), max_attempts=3)
    with pytest.raises(FetchError, match="HTTP 500"):
        fetcher.fetch(TITLES)
    assert len(recorder.requests) == 3


def test_does_not_retry_client_errors(tmp_path: Path) -> None:
    fetcher, recorder = make(tmp_path, lambda request: httpx.Response(406))
    with pytest.raises(FetchError, match="HTTP 406"):
        fetcher.fetch(TITLES)
    assert len(recorder.requests) == 1


def test_retries_transport_errors(tmp_path: Path) -> None:
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, content=b"ok")

    fetcher, _ = make(tmp_path, flaky)
    assert fetcher.read(TITLES) == b"ok"
    errors = [r.get("error") for r in fetcher.catalog.fetch_log]
    assert "ConnectError" in errors


def test_follows_redirects_only_within_the_allow_list(tmp_path: Path) -> None:
    target = "https://www.federalregister.gov/documents/full_text/xml/2025/03/26/2025-05199.xml"

    def redirecting(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://www.federalregister.gov/api/v1/documents/2025-05199.json":
            return httpx.Response(302, headers={"location": target})
        if str(request.url) == target:
            return httpx.Response(200, content=b"<xml/>")
        return httpx.Response(302, headers={"location": "https://evil.example/x"})

    fetcher, _ = make(tmp_path, redirecting)
    assert (
        fetcher.read("https://www.federalregister.gov/api/v1/documents/2025-05199.json")
        == b"<xml/>"
    )
    with pytest.raises(DisallowedURLError):
        fetcher.fetch(TITLES)
