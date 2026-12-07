"""The AI side of bugdrill. It only *suggests* bugs and tests; the engine proves everything.

Providers: Anthropic (official SDK), Gemini (google-genai SDK), or any OpenAI-compatible
endpoint (self-hosted models). Responses can be recorded to / replayed from a file, which is
how `bugdrill demo` runs with no API key.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, Field

from .config import AIConfig
from .models import Mutant
from .secrets import mask

Log = Callable[[str], None]

# USD per million tokens (input, output). Unknown models are counted as 0 and flagged.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}
DEFAULT_MODELS = {
    "anthropic": "claude-opus-5-5",
    "gemini": "gemini-3.8-flash",
    "openai-compatible": "",
}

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


# --------------------------------------------------------------------------- providers


class Provider:
    name = "base"

    def __init__(self, cfg: AIConfig) -> None:
        self.cfg = cfg
        self.model = cfg.model or DEFAULT_MODELS.get(cfg.provider, "")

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
        self.client = genai.Client(api_key=key)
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
        text = response.text or ""
        schema.model_validate_json(text)
        return text, usage


class OpenAICompatibleProvider(Provider):
    """Any server exposing /chat/completions (vLLM, Ollama, LM Studio, gateways...)."""

    name = "openai-compatible"

    def __init__(self, cfg: AIConfig) -> None:
        super().__init__(cfg)
        import httpx

        if not cfg.base_url or not self.model:
            raise AIUnavailable("openai-compatible needs ai.base_url and ai.model in .bugdrill.toml")
        key = os.environ.get(cfg.api_key_env or "OPENAI_API_KEY", "")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        self.http = httpx.AsyncClient(base_url=cfg.base_url.rstrip("/"), headers=headers, timeout=300)

    async def complete(self, system: str, user: str, schema: type[BaseModel]) -> tuple[str, _Usage]:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "schema": schema.model_json_schema()},
            },
        }
        resp = await self.http.post("/chat/completions", json=body)
        resp.raise_for_status()
        data = resp.json()
        text = data["choices"][0]["message"]["content"] or ""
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
        self.masked = 0

    @property
    def calls(self) -> int:
        return self._calls

    @property
    def cost_usd(self) -> float:
        return self._cost

    def _price(self, usage: _Usage) -> float:
        model = self.provider.model if self.provider else (self.cfg.model or DEFAULT_MODELS["anthropic"])
        pin, pout = PRICES.get(model, (0.0, 0.0))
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
            return schema.model_validate_json(hit["text"])
        if self.dry_run:
            self.log(f"--- dry run: would send this {kind} request to {self.provider.name if self.provider else 'AI'} ---")
            self.log(system + "\n\n" + user)
            return None
        if self.provider is None:
            return None
        if self._cost >= self.cfg.max_cost_usd:
            self.log(f"  (AI spend cap ${self.cfg.max_cost_usd:.2f} reached; skipping further AI requests)")
            return None
        text, usage = await self.provider.complete(system, user, schema)
        cost = self._price(usage)
        self._calls += 1
        self._cost += cost
        if self.cassette and self.cassette.mode == "record":
            self.cassette.put(key, {"kind": kind, "text": text, "cost_usd": cost, "model": self.provider.model})
        return schema.model_validate_json(text)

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
            "way they do. No network, no sleeps, no randomness."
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
    if cfg.provider == "none":
        return None
    if cfg.replay:
        return Brain(cfg, None, Cassette(cfg.replay, "replay"), log)
    providers = {"anthropic": AnthropicProvider, "gemini": GeminiProvider,
                 "openai-compatible": OpenAICompatibleProvider}
    try:
        provider = providers[cfg.provider](cfg)
    except AIUnavailable as exc:
        if dry_run:
            return Brain(cfg, None, None, log, dry_run=True)
        log(f"AI off: {exc}")
        return None
    cassette = Cassette(cfg.record, "record") if cfg.record else None
    return Brain(cfg, provider, cassette, log, dry_run=dry_run)
