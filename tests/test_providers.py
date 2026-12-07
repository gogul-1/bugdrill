"""Provider selection, retries and fallbacks, without any network calls."""

import asyncio

import pytest
from pydantic import BaseModel

from bugdrill import ai, config


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for env, _ in config.KEY_ENV:
        monkeypatch.delenv(env, raising=False)
    for env in ("BUGDRILL_PROVIDER", "BUGDRILL_MODEL", "BUGDRILL_BASE_URL", "BUGDRILL_API_KEY"):
        monkeypatch.delenv(env, raising=False)


@pytest.mark.parametrize("env,provider", [
    ("ANTHROPIC_API_KEY", "anthropic"), ("GEMINI_API_KEY", "gemini"), ("OPENAI_API_KEY", "openai"),
    ("OPENROUTER_API_KEY", "openrouter"), ("GROQ_API_KEY", "groq"), ("DEEPSEEK_API_KEY", "deepseek"),
])
def test_provider_follows_the_key_present(monkeypatch, env, provider):
    monkeypatch.setenv(env, "k")
    assert config.pick_provider() == provider


def test_explicit_and_generic_overrides(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("BUGDRILL_PROVIDER", "groq")
    assert config.pick_provider() == "groq"
    monkeypatch.delenv("BUGDRILL_PROVIDER")
    monkeypatch.setenv("BUGDRILL_BASE_URL", "http://localhost:8000/v1")
    assert config.pick_provider() == "openai-compatible"
    cfg = config.AIConfig()
    monkeypatch.setenv("BUGDRILL_MODEL", "my-model")
    config.apply_env(cfg)
    assert (cfg.model, cfg.base_url) == ("my-model", "http://localhost:8000/v1")


def test_every_preset_builds_a_provider(monkeypatch):
    for name, (_, key_env) in ai.OPENAI_COMPATIBLE.items():
        if key_env:
            monkeypatch.setenv(key_env, "k")
        cfg = config.AIConfig(provider=name, model="m", base_url=None if name != "openai-compatible" else "http://x/v1")
        brain = ai.make_brain(cfg, log=lambda m: None)
        assert brain is not None and brain.provider.name == name


def test_unknown_provider_turns_ai_off():
    logs = []
    assert ai.make_brain(config.AIConfig(provider="nope"), log=logs.append) is None
    assert "unknown provider" in logs[0]


def test_json_fences_are_stripped():
    assert ai._json_text('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert ai._json_text(' {"a": 1} ') == '{"a": 1}'


class Answer(BaseModel):
    answer: int


class FlakyProvider(ai.Provider):
    """First model is always overloaded; the fallback answers."""

    name = "fake"

    def __init__(self):
        super().__init__(config.AIConfig(provider="gemini"))
        self.seen = []

    async def complete(self, system, user, schema):
        self.seen.append(self.model)
        if self.model == ai.DEFAULT_MODELS["gemini"]:
            raise RuntimeError("503 UNAVAILABLE: model is overloaded")
        return '{"answer": 391}', ai._Usage(input_tokens=10, output_tokens=5)


def test_overloaded_model_falls_back(monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(ai.asyncio, "sleep", lambda s: real_sleep(0))
    provider = FlakyProvider()
    logs = []
    brain = ai.Brain(provider.cfg, provider, None, log=logs.append)
    result = asyncio.run(brain._ask("t", "sys", "17*23?", Answer))
    assert result.answer == 391
    assert provider.seen == [ai.DEFAULT_MODELS["gemini"]] * 3 + [ai.DEFAULT_FALLBACKS["gemini"][0]]
    assert any("switching to" in m for m in logs)


def test_token_cap_stops_requests():
    provider = FlakyProvider()
    provider.model = "other"
    brain = ai.Brain(config.AIConfig(provider="gemini", max_tokens=10), provider, None, log=lambda m: None)
    assert asyncio.run(brain._ask("t", "s", "u1", Answer)) is not None
    assert asyncio.run(brain._ask("t", "s", "u2", Answer)) is None
