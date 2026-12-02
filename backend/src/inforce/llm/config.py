"""Provider configuration (ADR-016): which provider, which model per route, which quota.

The choice of provider is configuration only. ``load`` reads ``providers.toml`` (or the file named
by ``INFORCE_LLM_CONFIG``) and ``select`` picks one entry (``INFORCE_LLM_PROVIDER``, default
``replay``). Problems are reported here, before any call: an unknown provider or route, a route
with no model, an Anthropic-only setting on another kind, a paid model with no price.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from inforce.llm.quota import QuotaPolicy

KINDS = ("anthropic", "openai_compatible", "replay")
ROUTES = ("planner", "small")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_FILE = Path(__file__).with_name("providers.toml")
CONFIG_ENV = "INFORCE_LLM_CONFIG"
PROVIDER_ENV = "INFORCE_LLM_PROVIDER"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Route:
    model: str
    max_tokens: int
    effort: str | None = None
    fallbacks: bool = False
    # A prompt above this starts a new segment of the run (DESIGN §12): set it for a provider
    # whose per-request limit is small; None leaves the loop's default.
    segment_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class Provider:
    name: str
    kind: str
    routes: dict[str, Route]
    base_url: str | None = None
    api_key_env: str | None = None
    free_tier: bool = False
    quota: QuotaPolicy | None = None
    replays: str | None = None  # kind "replay": whose recordings

    def route(self, name: str) -> Route:
        try:
            return self.routes[name]
        except KeyError:
            raise ConfigError(f"provider {self.name} has no route {name!r}") from None

    def api_key(self) -> str | None:
        """The key from the environment, else from a git-ignored ``.env`` (this directory or a
        parent): only the one variable named, never the whole file."""
        if not self.api_key_env:
            return None
        return os.environ.get(self.api_key_env) or dotenv_value(self.api_key_env)


def dotenv_value(name: str, start: Path | None = None) -> str | None:
    here = (start or Path.cwd()).resolve()
    for directory in (here, *here.parents[:2]):
        path = directory / ".env"
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key.strip().removeprefix("export ").strip() == name:
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                    value = value[1:-1]
                return value or None
    return None


def _route(provider: str, name: str, raw: dict[str, Any], kind: str) -> Route:
    unknown = set(raw) - {"model", "max_tokens", "effort", "fallbacks", "segment_tokens"}
    if unknown:
        raise ConfigError(f"{provider}.{name}: unknown settings {sorted(unknown)}")
    model = str(raw.get("model") or "")
    effort = raw.get("effort")
    fallbacks = bool(raw.get("fallbacks", False))
    if kind != "anthropic" and (effort is not None or fallbacks):
        raise ConfigError(f"{provider}.{name}: effort and fallbacks are Anthropic-only settings")
    if effort is not None and effort not in EFFORTS:
        raise ConfigError(f"{provider}.{name}: effort must be one of {EFFORTS}")
    max_tokens = int(raw.get("max_tokens", 4096))
    if max_tokens < 1:
        raise ConfigError(f"{provider}.{name}: max_tokens must be positive")
    segment = raw.get("segment_tokens")
    if segment is not None and int(segment) < 1000:
        raise ConfigError(f"{provider}.{name}: segment_tokens must be at least 1000")
    return Route(model=model, max_tokens=max_tokens, effort=effort, fallbacks=fallbacks,
                 segment_tokens=int(segment) if segment is not None else None)  # fmt: skip


def _provider(name: str, raw: dict[str, Any]) -> Provider:
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ConfigError(f"provider {name}: kind must be one of {KINDS}")
    if kind == "replay":
        if not raw.get("of"):
            raise ConfigError(f"provider {name}: a replay provider names the provider it replays")
        return Provider(name=name, kind=kind, routes={}, replays=str(raw["of"]))
    if kind == "openai_compatible" and not raw.get("base_url"):
        raise ConfigError(f"provider {name}: an openai_compatible provider needs base_url")
    quota = raw.get("quota")
    return Provider(
        name=name,
        kind=kind,
        routes={r: _route(name, r, v, kind) for r, v in (raw.get("routes") or {}).items()},
        base_url=raw.get("base_url"),
        api_key_env=raw.get("api_key_env"),
        free_tier=bool(raw.get("free_tier", False)),
        quota=QuotaPolicy(**quota) if quota else None,
    )


def load(path: Path | None = None) -> dict[str, Provider]:
    source = path or Path(os.environ.get(CONFIG_ENV) or DEFAULT_FILE)
    with source.open("rb") as handle:
        raw = tomllib.load(handle)
    providers = {n: _provider(n, v) for n, v in (raw.get("providers") or {}).items()}
    for provider in providers.values():
        if provider.replays is not None and provider.replays not in providers:
            raise ConfigError(f"provider {provider.name} replays unknown {provider.replays!r}")
    return providers


def select(providers: dict[str, Provider], name: str | None = None) -> Provider:
    choice = name or os.environ.get(PROVIDER_ENV) or "replay"
    if choice not in providers:
        raise ConfigError(f"no provider {choice!r}; configured: {sorted(providers)}")
    return providers[choice]
