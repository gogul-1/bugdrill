"""Settings from `.bugdrill.toml` (or `[tool.bugdrill]` in pyproject.toml) plus CLI flags."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


class AdapterConfig(BaseModel):
    """Override or add an adapter. `command` starts it; `paths` limits which folders it owns."""

    command: list[str] | None = None
    paths: list[str] = Field(default_factory=list)
    options: dict = Field(default_factory=dict)
    enabled: bool = True


class AIConfig(BaseModel):
    provider: Literal["anthropic", "gemini", "openai-compatible", "none"] = "anthropic"
    model: str | None = None
    base_url: str | None = None  # for openai-compatible / self-hosted models
    api_key_env: str | None = None
    max_cost_usd: float = 0.50
    bug_ideas: int = 8  # AI-suggested bugs to request per run
    replay: str | None = None  # path to a saved-responses file (demo / offline)
    record: str | None = None  # path to save responses to


class Config(BaseModel):
    base: str | None = None
    budget: int = 10  # planted bugs per run
    workers: int = 4
    timeout_s: float | None = None  # per planted bug; default derives from the baseline run
    block_network: bool = True
    allow_hosts: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)  # glob patterns of files never mutated
    frameworks: list[str] | None = None  # force these instead of detecting
    adapters: dict[str, AdapterConfig] = Field(default_factory=dict)
    ai: AIConfig = Field(default_factory=AIConfig)
    fallback_command: list[str] | None = None  # run any test suite the slow way
    dry_run: bool = False


def pick_provider() -> str:
    """Use whichever provider has a key in the environment (Anthropic first)."""
    import os

    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return "gemini"
    return "anthropic"


def load(repo: Path) -> Config:
    data: dict = {}
    own = repo / ".bugdrill.toml"
    pyproject = repo / "pyproject.toml"
    if own.exists():
        data = tomllib.loads(own.read_text(encoding="utf-8"))
    elif pyproject.exists():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool", {}).get("bugdrill", {})
    cfg = Config.model_validate(data)
    if "provider" not in data.get("ai", {}):
        cfg.ai.provider = pick_provider()
    return cfg
