"""The AI side of bugdrill. It only *suggests* bugs and tests; the engine proves everything.

Providers: Anthropic (official SDK), Gemini (google-genai SDK), and any service or self-hosted
server that speaks the OpenAI /chat/completions API (OpenAI, OpenRouter, Groq, DeepSeek, Mistral,
xAI, Together, Fireworks, Ollama, vLLM, LM Studio, gateways...). Responses can be recorded to / replayed from a file, which is
how `bugdrill demo` runs with no API key.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, Field

from .config import AIConfig
from .models import Mutant
from .secrets import mask

Log = Callable[[str], None]

# USD per million tokens (input, output). For other models set ai.price_per_mtok; spend is
# always bounded by ai.max_tokens as well.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}

# Recommended model per provider, plus fallbacks tried when it is overloaded or retired.
DEFAULT_MODELS: dict[str, str] = {
    "anthropic": "claude-opus-5-5",
    "gemini": "gemini-4-hydrogen",
}
DEFAULT_FALLBACKS: dict[str, list[str]] = {
    "anthropic": ["claude-sonnet-5-5"],
    "gemini": ["gemini-3.8-flash", "gemini-3.5-flash"],
}

# OpenAI-compatible services: (base URL, API key variable). The model is your choice:
# set ai.model or BUGDRILL_MODEL; if it is missing, bugdrill lists what the service offers.
OPENAI_COMPATIBLE: dict[str, tuple[str, str]] = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "deepseek": ("https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    "xai": ("https://api.x.ai/v1", "XAI_API_KEY"),
    "together": ("https://api.together.xyz/v1", "TOGETHER_API_KEY"),
    "fireworks": ("https://api.fireworks.ai/inference/v1", "FIREWORKS_API_KEY"),
    "ollama": ("http://localhost:11434/v1", ""),
    "openai-compatible": ("", "BUGDRILL_API_KEY"),
}
PROVIDERS = ["anthropic", "gemini", *OPENAI_COMPATIBLE, "none"]

CATALOG = """\
Bug patterns seen in real fix commits (use the id in `pattern`):
- remove-guard: a permission, ownership or validation check is missing
- off-by-one: a boundary is wrong (< vs <=, range end, first/last item)
- wrong-field: the right kind of value from the wrong variable/field/key
- wrong-arithmetic: wrong operator, missing rounding, percent vs fraction, sign error
- inverted-condition: a condition is negated or the branches are swapped
- wrong-logic: and/or confused, a clause dropped from a compound condition
- swallowed-exception: an error is caught and ignored, or a failure returns success
- missing-side-effect: a required write, audit/log entry, notification or save is skipped
- stale-state: a value is computed before an update and used after it
- wrong-default: a default/fallback value is wrong (0 vs None, empty vs missing)
- wrong-return: returns the wrong value, or the value before the change was applied
- unit-confusion: seconds vs ms, cents vs currency units, percent vs ratio
"""


class BugIdea(BaseModel):
    file: str = Field(description="path of the file, exactly as given")
    start_line: int = Field(description="first line to replace (1-based)")
    end_line: int = Field(description="last line to replace, inclusive")
    replacement: str = Field(description="the full new text of those lines, same indentation, ending with a newline")
    pattern: str = Field(description="pattern id from the catalog")
    description: str = Field(description="one short sentence: what is now wrong, in plain words")


class BugIdeas(BaseModel):
    bugs: list[BugIdea]


class TestCode(BaseModel):
    code: str = Field(description="a complete, self-contained test file")


class _Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class AIUnavailable(RuntimeError):
    pass


_QUOTA = re.compile(r"\b429\b|resource_exhausted|rate.?limit|quota|too many requests", re.IGNORECASE)
_TRANSIENT = re.compile(r"\b(500|502|503|504|529)\b|overloaded|unavailable|high demand|timeout|timed out",
                        re.IGNORECASE)
_DAILY = re.compile(r"per.?day|daily", re.IGNORECASE)
_RETRY_IN = re.compile(r"retry(?:Delay)?['\"]?\s*(?:in|:)?\s*['\"]?(\d+(?:\.\d+)?)\s*s", re.IGNORECASE)


class Limiter:
    """Caps AI requests in flight. Halves the cap when the provider says we're over quota,
    and creeps back up after a run of successes."""

    def __init__(self, limit: int) -> None:
        self.max = max(1, limit)
        self.limit = self.max
        self.active = 0
        self.ok_streak = 0
        self._cond = asyncio.Condition()

    async def __aenter__(self) -> None:
        async with self._cond:
            await self._cond.wait_for(lambda: self.active < self.limit)
            self.active += 1

    async def __aexit__(self, *exc: object) -> None:
        async with self._cond:
            self.active -= 1
            self._cond.notify_all()

    def over_quota(self) -> int:
        self.limit = max(1, self.limit // 2)
        self.ok_streak = 0
        return self.limit

    def success(self) -> None:
        self.ok_streak += 1
        if self.limit < self.max and self.ok_streak >= 2 * self.limit:
            self.limit += 1
            self.ok_streak = 0
_MODEL_GONE = re.compile(r"\b404\b|not.?found|no longer available|does not exist|unknown model", re.IGNORECASE)


def _status(exc: BaseException) -> str:
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    resp = getattr(exc, "response", None)
    code = code or getattr(resp, "status_code", None)
    return f"{code or ''} {type(exc).__name__} {exc}"


def _json_text(text: str) -> str:
    """Strip Markdown fences some models put around JSON."""
    text = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    return m.group(1) if m else text


# --------------------------------------------------------------------------- providers


class Provider:
    name = "base"

    def __init__(self, cfg: AIConfig) -> None:
        self.cfg = cfg
        self.model = cfg.model or DEFAULT_MODELS.get(cfg.provider, "")
        fallbacks = cfg.fallback_models or ([] if cfg.model else DEFAULT_FALLBACKS.get(cfg.provider, []))
        self.fallbacks = [m for m in fallbacks if m != self.model]

    async def complete(self, system: str, user: str, schema: type[BaseModel]) -> tuple[str, _Usage]:
        raise NotImplementedError


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, cfg: AIConfig) -> None:
        super().__init__(cfg)
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - depends on extras
            raise AIUnavailable("install the anthropic extra: pip install 'bugdrill[anthropic]'") from exc
        key = os.environ.get(cfg.api_key_env or "ANTHROPIC_API_KEY")
        if not key:
            raise AIUnavailable(f"{cfg.api_key_env or 'ANTHROPIC_API_KEY'} is not set")
        self._anthropic = anthropic
        # An explicit base URL only: never inherit a proxy from the environment by accident.
        self.client = anthropic.AsyncAnthropic(
            api_key=key, base_url=cfg.base_url or "https://api.anthropic.com", timeout=180.0, max_retries=2
        )

    async def complete(self, system: str, user: str, schema: type[BaseModel]) -> tuple[str, _Usage]:
        response = await self.client.messages.parse(
            model=self.model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "medium"},
            output_format=schema,
        )
        usage = _Usage(input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens)
        if response.stop_reason == "refusal":
            raise AIUnavailable("the model declined this request")
        if response.stop_reason == "max_tokens":
            raise AIUnavailable("the model's answer was cut off")
        parsed = response.parsed_output
        if parsed is None:
            raise AIUnavailable("the model returned no structured answer")
        return parsed.model_dump_json(), usage


class GeminiProvider(Provider):
    name = "gemini"

    def __init__(self, cfg: AIConfig) -> None:
        super().__init__(cfg)
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:  # pragma: no cover
            raise AIUnavailable("install the gemini extra: pip install 'bugdrill[gemini]'") from exc
        key = os.environ.get(cfg.api_key_env or "GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise AIUnavailable(f"{cfg.api_key_env or 'GEMINI_API_KEY'} is not set")
        # timeout is in milliseconds; a stuck call becomes a retry instead of a hung CI job
        self.client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=120_000))
        self.types = types

    async def complete(self, system: str, user: str, schema: type[BaseModel]) -> tuple[str, _Usage]:
        response = await self.client.aio.models.generate_content(
            model=self.model,
            contents=user,
            config=self.types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_json_schema=schema.model_json_schema(),
            ),
        )
        meta = response.usage_metadata
        usage = _Usage(
            input_tokens=(meta.prompt_token_count or 0) if meta else 0,
            output_tokens=(meta.candidates_token_count or 0) if meta else 0,
        )
        text = _json_text(response.text or "")
        schema.model_validate_json(text)
        return text, usage


class OpenAICompatibleProvider(Provider):
    """Any service or server exposing the OpenAI /chat/completions API."""

    name = "openai-compatible"

    def __init__(self, cfg: AIConfig) -> None:
        super().__init__(cfg)
        import httpx

        self.name = cfg.provider
        base, key_env = OPENAI_COMPATIBLE.get(cfg.provider, ("", "BUGDRILL_API_KEY"))
        base = cfg.base_url or base
        if not base:
            raise AIUnavailable("set ai.base_url or BUGDRILL_BASE_URL to your server's /v1 URL")
        key_env = cfg.api_key_env or key_env
        key = os.environ.get(key_env, "") if key_env else ""
        if not key and cfg.provider == "openai-compatible":
            key = os.environ.get("BUGDRILL_API_KEY", "")
        if key_env and not key and cfg.provider not in ("ollama", "openai-compatible"):
            raise AIUnavailable(f"{key_env} is not set")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        self.http = httpx.AsyncClient(base_url=base.rstrip("/"), headers=headers, timeout=300)
        self.json_mode = "json_schema"
        self._checked = False

    async def _check_model(self) -> None:
        if self._checked:
            return
        self._checked = True
        if self.model:
            return
        try:
            resp = await self.http.get("/models")
            ids = sorted(m.get("id", "") for m in resp.json().get("data", []))
        except Exception:  # noqa: BLE001 - listing is only a convenience
            ids = []
        hint = f" Available here: {', '.join(ids[:15])}{' ...' if len(ids) > 15 else ''}." if ids else ""
        raise AIUnavailable(f"choose a model for {self.name}: set BUGDRILL_MODEL or ai.model.{hint}")

    async def complete(self, system: str, user: str, schema: type[BaseModel]) -> tuple[str, _Usage]:
        await self._check_model()
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self.json_mode == "json_schema":
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": schema.__name__, "schema": schema.model_json_schema(), "strict": False}}
        else:  # servers without schema support: describe the shape in the prompt instead
            body["messages"][0]["content"] = (system + "\n\nReply with only a JSON object matching this JSON Schema:\n"
                                              + json.dumps(schema.model_json_schema()))
            body["response_format"] = {"type": "json_object"}
        resp = await self.http.post("/chat/completions", json=body)
        if resp.status_code == 400 and self.json_mode == "json_schema" and "response_format" in resp.text:
            self.json_mode = "json_object"
            return await self.complete(system, user, schema)
        if resp.status_code >= 400:
            raise AIUnavailable(f"{resp.status_code} from {self.name}: {resp.text[:300]}")
        data = resp.json()
        text = _json_text(data["choices"][0]["message"].get("content") or "")
        u = data.get("usage") or {}
        schema.model_validate_json(text)
        return text, _Usage(input_tokens=u.get("prompt_tokens", 0), output_tokens=u.get("completion_tokens", 0))


# --------------------------------------------------------------------------- cassette


class Cassette:
    """Saved responses keyed by a hash of the (masked) request. Lets demos and benchmarks
    replay exactly, with no API key and no cost."""

    def __init__(self, path: str, mode: str) -> None:
        self.path = Path(path)
        self.mode = mode  # "replay" or "record"
        self.data: dict[str, dict] = {}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    @staticmethod
    def key(kind: str, system: str, user: str) -> str:
        return hashlib.sha256(f"{kind}\n{system}\n{user}".encode()).hexdigest()[:24]

    def get(self, key: str) -> dict | None:
        return self.data.get(key)

    def put(self, key: str, value: dict) -> None:
        self.data[key] = value
        self.path.write_text(json.dumps(self.data, indent=1, sort_keys=True), encoding="utf-8")


# --------------------------------------------------------------------------- brain


class Brain:
    def __init__(self, cfg: AIConfig, provider: Provider | None, cassette: Cassette | None,
                 log: Log, dry_run: bool = False) -> None:
        self.cfg = cfg
        self.provider = provider
        self.cassette = cassette
        self.log = log
        self.dry_run = dry_run
        self._calls = 0
        self._cost = 0.0
        self._tokens = 0
        self._warned_price = False
        self._quota_waited = 0.0
        self.stopped: str | None = None  # why AI was turned off mid-run, shown in the report
        self._slots = Limiter(cfg.concurrency)
        self.masked = 0

    @property
    def calls(self) -> int:
        return self._calls

    @property
    def tokens(self) -> int:
        return self._tokens

    @property
    def cost_usd(self) -> float:
        return self._cost

    def _price(self, usage: _Usage) -> float:
        model = self.provider.model if self.provider else (self.cfg.model or DEFAULT_MODELS["anthropic"])
        price = self.cfg.price_per_mtok or PRICES.get(model)
        if price is None:
            if not self._warned_price:
                self._warned_price = True
                self.log(f"  (no price known for {model}; cost shows $0, spend is capped at "
                         f"{self.cfg.max_tokens:,} tokens. Set ai.price_per_mtok to track dollars.)")
            return 0.0
        pin, pout = price
        return usage.input_tokens / 1e6 * pin + usage.output_tokens / 1e6 * pout

    async def _ask(self, kind: str, system: str, user: str, schema: type[BaseModel]) -> BaseModel | None:
        user, n = mask(user)
        self.masked += n
        key = Cassette.key(kind, system, user)
        if self.cassette and self.cassette.mode == "replay":
            hit = self.cassette.get(key)
            if hit is None:
                self.log(f"  (no saved AI response for this {kind} request; skipping it)")
                return None
            self._calls += 1
            self._cost += hit.get("cost_usd", 0.0)
            self._tokens += hit.get("tokens", 0)
            return schema.model_validate_json(hit["text"])
        if self.dry_run:
            self.log(f"--- dry run: would send this {kind} request to {self.provider.name if self.provider else 'AI'} ---")
            self.log(system + "\n\n" + user)
            return None
        if self.provider is None or self.stopped:
            return None
        if self._cost >= self.cfg.max_cost_usd or self._tokens >= self.cfg.max_tokens:
            self.log("  (AI spend cap reached; skipping further AI requests)")
            return None
        async with self._slots:
            if self._cost >= self.cfg.max_cost_usd or self._tokens >= self.cfg.max_tokens:
                return None
            started = time.monotonic()
            text, usage = await self._complete_with_retries(system, user, schema)
            self.log(f"  (AI {kind} answer from {self.provider.model} in {time.monotonic() - started:.0f}s)")
        cost = self._price(usage)
        self._calls += 1
        self._cost += cost
        self._tokens += usage.input_tokens + usage.output_tokens
        if self.cassette and self.cassette.mode == "record":
            self.cassette.put(key, {"kind": kind, "text": text, "cost_usd": cost, "model": self.provider.model,
                                    "tokens": usage.input_tokens + usage.output_tokens})
        return schema.model_validate_json(text)

    def _stop(self, reason: str) -> None:
        if not self.stopped:
            self.stopped = reason
            self.log(f"  (AI turned off for the rest of this run: {reason})")

    async def _complete_with_retries(self, system: str, user: str, schema: type[BaseModel]) -> tuple[str, _Usage]:
        """Over quota: wait as long as the provider asks and send fewer requests at once, keeping the
        model (a per-minute quota belongs to the key). A daily quota moves to a fallback model, which
        has its own quota, or turns AI off. Total quota waiting per run is capped by ai.quota_wait_s,
        so a used-up key never hangs CI. Overloaded: retry, then fall back. Retired model: fall back."""
        provider = self.provider
        assert provider is not None
        overload_tries = 0
        while True:
            if self.stopped:
                raise AIUnavailable(self.stopped)
            try:
                result = await provider.complete(system, user, schema)
                self._slots.success()
                return result
            except Exception as exc:  # noqa: BLE001 - classified below
                detail = _status(exc)
                if _QUOTA.search(detail):
                    if _DAILY.search(detail):
                        if provider.fallbacks:
                            nxt = provider.fallbacks.pop(0)
                            self.log(f"  (daily quota for {provider.model} used up; switching to {nxt})")
                            provider.model = nxt
                            continue
                        self._stop(f"the daily {provider.name} quota for this API key is used up")
                        raise AIUnavailable(self.stopped) from exc
                    m = _RETRY_IN.search(detail)
                    wait = min(60.0, float(m.group(1)) + 1) if m else 15.0
                    if self._quota_waited + wait > self.cfg.quota_wait_s:
                        self._stop(f"still over the {provider.name} quota after waiting "
                                   f"{self._quota_waited:.0f}s; the key's limit may be used up")
                        raise AIUnavailable(self.stopped) from exc
                    self._quota_waited += wait
                    limit = self._slots.over_quota()
                    self.log(f"  (over the {provider.name} quota for this key; waiting {wait:.0f}s, "
                             f"now {limit} AI request(s) at a time)")
                    await asyncio.sleep(wait)
                    continue
                if _TRANSIENT.search(detail) and overload_tries < 2:
                    overload_tries += 1
                    await asyncio.sleep(4 * overload_tries)
                    continue
                if (_TRANSIENT.search(detail) or _MODEL_GONE.search(detail)) and provider.fallbacks:
                    nxt = provider.fallbacks.pop(0)
                    self.log(f"  ({provider.model} unavailable: {detail.strip()[:100]}; switching to {nxt})")
                    provider.model = nxt
                    overload_tries = 0
                    continue
                raise

    async def suggest_mutants(self, framework: str, files: dict[str, str], targets: dict[str, list[int]],
                              intent: str, count: int) -> list[Mutant]:
        system = (
            "You help test whether a pull request's tests are strong. You plant small, realistic bugs "
            "into the code the pull request changed: the kind of mistake a hurried developer or an AI "
            "coding agent actually makes. Every bug is checked afterwards by really running the tests, "
            "so it must be valid code that runs, and it must change observable behaviour.\n\n" + CATALOG
        )
        parts = [f"Test framework: {framework}", f"Pull request intent: {intent or '(not given)'}", ""]
        for path, text in files.items():
            lines = text.splitlines()
            changed = set(targets.get(path, []))
            numbered = "\n".join(
                f"{i:>5}{'*' if i in changed else ' '}| {line}" for i, line in enumerate(lines, 1)
            )
            parts += [f"File: {path} (lines marked * are changed in this PR and run by tests)", numbered, ""]
        parts.append(
            f"Suggest up to {count} different bugs. Rules:\n"
            "- Only touch lines marked *. `start_line`..`end_line` are replaced entirely by `replacement`, "
            "which must keep the original indentation and end with a newline.\n"
            "- Prefer bugs that break what the PR intent promises (a check, a cap, a write, a rule), "
            "not cosmetic changes.\n"
            "- Each bug must be different and must change behaviour for some input.\n"
            "- `description` is one plain sentence a reviewer understands, e.g. "
            "'Non-admin users can now give discounts.'"
        )
        result = await self._ask("mutants", system, "\n".join(parts), BugIdeas)
        if result is None:
            return []
        out: list[Mutant] = []
        for b in result.bugs:  # type: ignore[attr-defined]
            if b.file not in files or b.start_line < 1 or b.end_line < b.start_line:
                continue
            if b.end_line > len(files[b.file].splitlines()):
                continue
            replacement = b.replacement if b.replacement.endswith("\n") else b.replacement + "\n"
            out.append(Mutant(file=b.file, start_line=b.start_line, end_line=b.end_line,
                              replacement=replacement, pattern=b.pattern, description=b.description,
                              source="ai"))
        return out

    async def suggest_test(self, framework: str, mutant: Mutant, original: str, file_text: str,
                           test_examples: dict[str, str]) -> str | None:
        system = (
            f"You write one small {framework} test that tells a correct implementation apart from a "
            "bugged one. It will be run twice: on the real code it MUST pass, on the bugged code it MUST "
            "fail. Write it in the same style as the project's existing tests, importing the code the same "
            "way they do. No network, no sleeps, no randomness. Use only inputs a real caller would pass: "
            "no infinity or NaN, no absurdly large values, and don't mock or patch the code under test. If "
            "the two versions behave the same for every realistic input, return an empty code string."
        )
        examples = "\n\n".join(f"Existing test file {p}:\n{t}" for p, t in test_examples.items())
        user = (
            f"Source file {mutant.file}:\n{file_text}\n\n"
            f"The planted bug replaces lines {mutant.start_line}-{mutant.end_line}:\n"
            f"--- original\n{original}--- bugged\n{mutant.replacement}\n"
            f"What it breaks: {mutant.description}\n\n{examples}\n\n"
            "Return a complete test file with one or two focused test functions whose names start with "
            "`test_` and describe the behaviour they protect."
        )
        result = await self._ask("test", system, user, TestCode)
        return result.code if result is not None else None  # type: ignore[attr-defined]


def make_brain(cfg: AIConfig, log: Log, dry_run: bool = False) -> Brain | None:
    """Return a Brain, or None when AI is off or no credentials are available."""
    if cfg.provider == "auto":
        from .config import pick_provider

        cfg.provider = pick_provider()
    if cfg.provider == "none":
        return None
    if cfg.replay:
        return Brain(cfg, None, Cassette(cfg.replay, "replay"), log)
    if cfg.provider not in PROVIDERS:
        log(f"AI off: unknown provider {cfg.provider!r}. Choose one of: {', '.join(PROVIDERS)}")
        return None
    cls = {"anthropic": AnthropicProvider, "gemini": GeminiProvider}.get(cfg.provider, OpenAICompatibleProvider)
    try:
        provider = cls(cfg)
    except AIUnavailable as exc:
        if dry_run:
            return Brain(cfg, None, None, log, dry_run=True)
        log(f"AI off: {exc}")
        return None
    cassette = Cassette(cfg.record, "record") if cfg.record else None
    return Brain(cfg, provider, cassette, log, dry_run=dry_run)
