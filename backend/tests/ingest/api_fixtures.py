"""Serve committed real API responses (tests/fixtures/api) through a mock transport.

URLs found in PROVENANCE.json get their real recorded bytes. Section and Federal Register full
texts that are not committed get small synthetic XML, derived from the URL, so a whole-corpus ingest
can run offline.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "api"


def provenance() -> dict[str, dict[str, str]]:
    data: dict[str, dict[str, str]] = json.loads((FIXTURES / "PROVENANCE.json").read_text())
    return data


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class FixtureAPI:
    def __init__(self) -> None:
        self.by_url = {entry["url"]: name for name, entry in provenance().items()}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in self.by_url:
            return httpx.Response(200, content=fixture_bytes(self.by_url[url]))
        parts = urlsplit(url)
        if "/api/versioner/v1/full/" in parts.path:
            section = parse_qs(parts.query)["section"][0]
            day = parts.path.split("/full/")[1].split("/")[0]
            body = f'<DIV8 N="{section}" TYPE="SECTION"><HEAD>§ {section} ({day})</HEAD></DIV8>'
            return httpx.Response(200, content=body.encode())
        if "/documents/full_text/xml/" in parts.path:
            number = parts.path.rsplit("/", 1)[1]
            return httpx.Response(200, content=f"<RULE><FRDOC>{number}</FRDOC></RULE>".encode())
        return httpx.Response(404, content=b"not in fixtures")
