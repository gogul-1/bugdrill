"""Settings from `.bugdrill.toml` (or `[tool.bugdrill]` in pyproject.toml) plus CLI flags."""

from __future__ import annotations

import tomllib
from pathlib import Path

from pydantic import BaseModel, Field


class AdapterConfig(BaseModel):
    """Override or add an adapter. `command` starts it; `paths` limits which folders it owns."""

    command: list[str] | None = None
    paths: list[str] = Field(default_factory=list)
    options: dict = Field(default_factory=dict)
    enabled: bool = True


class AIConfig(BaseModel):
    # anthropic | gemini | openai | openrouter | groq | deepseek | mistral | xai | together |
    # fireworks | ollama | openai-compatible (any other /chat/completions server) | none
    provider: str = "anthropic"
    model: str | None = None
    fallback_models: list[str] = Field(default_factory=list)  # tried in order if the model is down
    base_url: str | None = None  # for openai-compatible / self-hosted models
    api_key_env: str | None = None
    max_cost_usd: float = 0.50
    concurrency: int = 8  # AI requests in flight at once
    quota_wait_s: float = 180.0  # most time per run spent waiting on quota limits before AI turns off
    max_tokens: int = 400_000  # hard cap per run, also applies when a model's price is unknown
    price_per_mtok: tuple[float, float] | None = None  # (input, output) USD, for models not in the table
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
    ignore: list[str] = Field(default_factory=list)  # fingerprints of findings marked "not useful"
    flaky_check: bool = True  # re-run the reaching tests on the real code; drop tests that flip
    pass_env: list[str] = Field(default_factory=list)  # secret-looking env vars the tests may see
    frameworks: list[str] | None = None  # force these instead of detecting
    adapters: dict[str, AdapterConfig] = Field(default_factory=dict)
    ai: AIConfig = Field(default_factory=AIConfig)
    fallback_command: list[str] | None = None  # run any test suite the slow way
    dry_run: bool = False


# Environment variable -> provider, in the order they are tried when no provider is configured.
KEY_ENV = [
    ("ANTHROPIC_API_KEY", "anthropic"),
    ("GEMINI_API_KEY", "gemini"),
    ("GOOGLE_API_KEY", "gemini"),
    ("OPENAI_API_KEY", "openai"),
    ("OPENROUTER_API_KEY", "openrouter"),
    ("GROQ_API_KEY", "groq"),
    ("DEEPSEEK_API_KEY", "deepseek"),
    ("MISTRAL_API_KEY", "mistral"),
    ("XAI_API_KEY", "xai"),
    ("TOGETHER_API_KEY", "together"),
    ("FIREWORKS_API_KEY", "fireworks"),
]


def pick_provider() -> str:
    """BUGDRILL_PROVIDER if set, else the provider of the first API key found in the environment."""
    import os

    if os.environ.get("BUGDRILL_PROVIDER"):
        return os.environ["BUGDRILL_PROVIDER"]
    if os.environ.get("BUGDRILL_BASE_URL"):
        return "openai-compatible"
    for env, provider in KEY_ENV:
        if os.environ.get(env):
            return provider
    return "anthropic"


def apply_env(ai: AIConfig) -> None:
    """Generic overrides that work with any provider: BUGDRILL_MODEL, BUGDRILL_BASE_URL."""
    import os

    if os.environ.get("BUGDRILL_MODEL"):
        ai.model = os.environ["BUGDRILL_MODEL"]
    if os.environ.get("BUGDRILL_BASE_URL"):
        ai.base_url = os.environ["BUGDRILL_BASE_URL"]


def _data(text: str | None, pyproject: bool) -> dict:
    if not text:
        return {}
    data = tomllib.loads(text)
    return data.get("tool", {}).get("bugdrill", {}) if pyproject else data


def _from_data(data: dict) -> Config:
    cfg = Config.model_validate(data)
    if "provider" not in data.get("ai", {}) or cfg.ai.provider == "auto":
        cfg.ai.provider = pick_provider()
    apply_env(cfg.ai)
    return cfg


def defaults() -> Config:
    return _from_data({})


def load(repo: Path) -> Config:
    own = repo / ".bugdrill.toml"
    pyproject = repo / "pyproject.toml"
    if own.exists():
        data = _data(own.read_text(encoding="utf-8"), pyproject=False)
    elif pyproject.exists():
        data = _data(pyproject.read_text(encoding="utf-8"), pyproject=True)
    else:
        data = {}
    return _from_data(data)


def load_from_ref(repo: Path, ref: str) -> Config:
    """The settings as they are on `ref` (the base branch), not as the pull request has them."""
    import subprocess

    def show(path: str) -> str | None:
        out = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=repo, capture_output=True, text=True)
        return out.stdout if out.returncode == 0 else None

    own = show(".bugdrill.toml")
    if own is not None:
        return _from_data(_data(own, pyproject=False))
    try:
        return _from_data(_data(show("pyproject.toml"), pyproject=True))
    except tomllib.TOMLDecodeError:
        return _from_data({})


# Settings a pull request must not be able to change for its own run: they decide where the AI
# key is sent and what the code under test can see or reach.
TRUSTED_ONLY = ("pass_env", "allow_hosts", "block_network", "ai.base_url", "ai.api_key_env")


def restrict(cfg: Config, trusted: Config) -> list[str]:
    """Take the security-relevant settings from `trusted` (the base branch). Environment
    variables set by the workflow still apply. Returns the settings the PR tried to change."""
    changed: list[str] = []
    for key in TRUSTED_ONLY:
        obj, t_obj, attr = (cfg.ai, trusted.ai, key[3:]) if key.startswith("ai.") else (cfg, trusted, key)
        if getattr(obj, attr) != getattr(t_obj, attr):
            changed.append(key)
            setattr(obj, attr, getattr(t_obj, attr))
    apply_env(cfg.ai)
    return changed
