"""Runtime configuration with sensible local defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from pf_helper import userconfig

_DEFAULT_DATA = Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True)
class Config:
    """Where the rules index and the writable state live, and how the index is built.

    Attributes:
        data_dir: Holds the rules index and the ingest's downloads. Serving only reads it.
        state_dir: Where files written while serving go (the /ask answer cache and query
            log). None puts them in `data_dir`, the layout before this setting existed.
    """

    data_dir: Path = _DEFAULT_DATA
    state_dir: Path | None = None
    foundry_repo_url: str = "https://github.com/foundryvtt/pf2e"
    retriever: str = "fts5"
    aon_es_url: str = "https://elasticsearch.aonprd.com/aon/_search"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "pf2e.db"

    @property
    def aon_dir(self) -> Path:
        return self.data_dir / "aon"

    @property
    def aon_links_dir(self) -> Path:
        return self.data_dir / "aon_links"

    @property
    def foundry_dir(self) -> Path:
        return self.data_dir / "foundry-pf2e"

    @property
    def foundry_packs_root(self) -> Path:
        # FoundrySource expects the dir containing `pf2e/`.
        return self.foundry_dir / "packs"

    @property
    def ask_cache_path(self) -> Path:
        """The /ask answer cache, in the state directory."""
        return (self.state_dir or self.data_dir) / "ask_cache.db"

    @property
    def ask_query_log_path(self) -> Path:
        """The /ask query log, in the state directory."""
        return (self.state_dir or self.data_dir) / "ask_queries.jsonl"

    @classmethod
    def from_env(cls) -> Config:
        """Read the directories from the environment, then config.toml, then the defaults."""
        file_cfg = userconfig.load_file_config()
        data = os.environ.get("PF_HELPER_DATA_DIR") or file_cfg.get("data_dir")
        data_dir = Path(data) if data else userconfig.data_dir_default()
        state = os.environ.get("PF_HELPER_STATE_DIR") or file_cfg.get("state_dir")
        return cls(data_dir=data_dir, state_dir=Path(state) if state else None)
