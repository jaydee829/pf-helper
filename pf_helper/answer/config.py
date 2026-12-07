"""Configuration for the answering layer (provider + engine choice + cache knobs)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from pf_helper import userconfig
from pf_helper.config import Config


@dataclass(frozen=True)
class Endpoint:
    """Where an OpenAI-compatible provider lives and which variable holds its key."""

    base_url: str | None  # None: the `openai` package's own default
    api_key_env: str | None  # None: no key needed


# Every provider other than "claude-sdk". Each accepts OpenAI's chat-completions request,
# so one engine serves them all (pf_helper/answer/openai_engines.py).
ENDPOINTS: dict[str, Endpoint] = {
    "openai": Endpoint(None, "OPENAI_API_KEY"),
    "gemini": Endpoint(
        "https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY"
    ),
    "openrouter": Endpoint("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "ollama": Endpoint("http://localhost:11434/v1", None),
    "openai-compatible": Endpoint(None, None),  # any other server; base_url is required
}

PROVIDERS: tuple[str, ...] = ("claude-sdk", *ENDPOINTS)


@dataclass(frozen=True)
class AnswerConfig:
    provider: str = "claude-sdk"  # one of PROVIDERS
    model: str = ""  # required for every provider except claude-sdk
    base_url: str | None = None  # replaces the provider's address
    api_key_env: str | None = None  # replaces the variable the API key is read from
    engine: str = "auto"  # "auto" (A->B) | "a" | "b"
    cache_enabled: bool = True
    cache_ttl_days: int = 30
    cache_max: int = 500
    cache_similarity: float = 0.5  # Jaccard threshold; 0 disables the fuzzy pass
    query_log_enabled: bool = True
    # How many questions a long-running caller answers at once: a positive whole number,
    # or "auto" to size it from memory. Kept as written; the bot validates and sizes it.
    concurrency: str = "auto"
    core: Config = field(default_factory=Config.from_env)

    @classmethod
    def from_env(cls) -> AnswerConfig:
        # A hand-edited file can hold a scalar where the [ask] table belongs; treat that as unset.
        ask = userconfig.load_file_config().get("ask")
        ask = ask if isinstance(ask, dict) else {}

        def setting(env_name: str, key: str) -> str | None:
            value = os.environ.get(env_name) or ask.get(key)
            return str(value) if value else None

        return cls(
            provider=(setting("PF_HELPER_ASK_PROVIDER", "provider") or "claude-sdk").lower(),
            model=setting("PF_HELPER_ASK_MODEL", "model") or "",
            base_url=setting("PF_HELPER_ASK_BASE_URL", "base_url"),
            api_key_env=setting("PF_HELPER_ASK_API_KEY_ENV", "api_key_env"),
            engine=os.environ.get("PF_HELPER_ASK_ENGINE", "auto").lower(),
            cache_enabled=os.environ.get("PF_HELPER_ASK_CACHE", "1") != "0",
            cache_ttl_days=int(os.environ.get("PF_HELPER_ASK_CACHE_TTL_DAYS", "30")),
            cache_max=int(os.environ.get("PF_HELPER_ASK_CACHE_MAX", "500")),
            cache_similarity=float(os.environ.get("PF_HELPER_ASK_CACHE_SIMILARITY", "0.5")),
            query_log_enabled=os.environ.get("PF_HELPER_ASK_QUERY_LOG", "1") != "0",
            concurrency=setting("PF_HELPER_ASK_CONCURRENCY", "concurrency") or "auto",
            core=Config.from_env(),
        )
