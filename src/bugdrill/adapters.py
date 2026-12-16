"""Find, start and talk to framework adapters (JSON-RPC 2.0 over stdio)."""

from __future__ import annotations

import asyncio
import fnmatch
import json
import sys
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from .config import Config
from .sandbox import child_env

PROTOCOL_VERSION = "0.1"


class AdapterFailure(RuntimeError):
    pass


@dataclass
class AdapterSpec:
    name: str
    command: list[str]
    options: dict = field(default_factory=dict)
    paths: list[str] = field(default_factory=list)
    pass_env: list[str] = field(default_factory=list)  # secret-looking variables the tests may see
    withhold: list[str] = field(default_factory=list)  # extra variables the tests must never see


# Files that reveal which framework a folder uses. Only frameworks with an installed adapter
# (or a configured command) are used; the rest are reported as "detected, not supported yet".
_MARKERS: dict[str, list[str]] = {
    "pytest": ["pytest.ini", "conftest.py", "tox.ini", "setup.cfg", "pyproject.toml"],
    "vitest": ["vitest.config.ts", "vitest.config.js", "vitest.config.mts", "vitest.config.mjs"],
    "jest": ["jest.config.js", "jest.config.ts", "jest.config.cjs", "jest.config.mjs"],
    "playwright": ["playwright.config.ts", "playwright.config.js"],
}


def detect_frameworks(repo: Path) -> list[str]:
    found: list[str] = []
    skip = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__"}

    def walk(folder: Path, depth: int) -> None:
        if depth > 3:
            return
        names = {p.name for p in folder.iterdir()} if folder.is_dir() else set()
        for fw, markers in _MARKERS.items():
            if fw in found:
                continue
            for marker in markers:
                if marker not in names:
                    continue
                if marker in ("pyproject.toml", "setup.cfg", "tox.ini"):
                    text = (folder / marker).read_text(encoding="utf-8", errors="ignore")
                    if "pytest" not in text:
                        continue
                found.append(fw)
                break
        if "package.json" in names:
            pkg = (folder / "package.json").read_text(encoding="utf-8", errors="ignore")
            for fw, needle in (("vitest", '"vitest"'), ("jest", '"jest"'), ("playwright", '"@playwright/test"')):
                if needle in pkg and fw not in found:
                    found.append(fw)
        if "pytest" not in found and any(
            n.startswith("test_") and n.endswith(".py") for n in names
        ):
            found.append("pytest")
        for child in folder.iterdir() if folder.is_dir() else []:
            if child.is_dir() and child.name not in skip and not child.name.startswith("."):
                walk(child, depth + 1)

    walk(repo, 0)
    return found


def installed_adapters() -> dict[str, list[str]]:
    """Adapters registered under the `bugdrill.adapters` entry-point group (Python packages)."""
    found: dict[str, list[str]] = {}
    for ep in entry_points(group="bugdrill.adapters"):
        found[ep.name] = [sys.executable, "-m", ep.value]
    return found


def resolve(repo: Path, cfg: Config) -> tuple[list[AdapterSpec], list[str]]:
    """Return (adapters to use, frameworks detected without an adapter)."""
    detected = cfg.frameworks or detect_frameworks(repo)
    available = installed_adapters()
    specs: list[AdapterSpec] = []
    unsupported: list[str] = []
    for name in detected:
        override = cfg.adapters.get(name)
        if override and not override.enabled:
            continue
        command = (override.command if override else None) or available.get(name)
        if command is None:
            unsupported.append(name)
            continue
        options = dict(override.options) if override else {}
        options.setdefault("allow_hosts", cfg.allow_hosts)
        specs.append(AdapterSpec(name, command, options, override.paths if override else []))
    for name, override in cfg.adapters.items():
        if name not in detected and override.command and override.enabled:
            specs.append(AdapterSpec(name, override.command, dict(override.options), override.paths))
    for spec in specs:
        spec.pass_env = list(cfg.pass_env)
        spec.withhold = [cfg.ai.api_key_env] if cfg.ai.api_key_env else []
    return specs, unsupported


def owns(spec: AdapterSpec, patterns: list[str], path: str) -> bool:
    if spec.paths and not any(path == p or path.startswith(p.rstrip("/") + "/") for p in spec.paths):
        return False
    name = path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(name, pat) for pat in patterns)


class AdapterClient:
    """One running adapter process, bound to one workspace. Requests are sequential."""

    def __init__(self, spec: AdapterSpec, root: Path, verbose: bool = False) -> None:
        self.spec = spec
        self.root = root
        self.verbose = verbose
        self.proc: asyncio.subprocess.Process | None = None
        self.info: dict[str, Any] = {}
        self.withheld: list[str] = []
        self._next_id = 0
        self._lock = asyncio.Lock()

    @property
    def capabilities(self) -> dict[str, bool]:
        return self.info.get("capabilities", {})

    @property
    def patterns(self) -> list[str]:
        return self.info.get("file_patterns", ["*"])

    async def start(self) -> dict[str, Any]:
        # The adapter runs project code (tests, planted bugs, AI-written tests), so it never gets
        # bugdrill's AI keys, GitHub tokens or other secret-looking variables.
        env, self.withheld = child_env(self.spec.pass_env, self.spec.withhold)
        self.proc = await asyncio.create_subprocess_exec(
            *self.spec.command,
            cwd=self.root,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=None if self.verbose else asyncio.subprocess.DEVNULL,
            limit=64 * 1024 * 1024,
        )
        self.info = await self.request(
            "initialize",
            {"protocol_version": PROTOCOL_VERSION, "root": str(self.root), "options": self.spec.options},
        )
        theirs = str(self.info.get("protocol_version", "0")).split(".")[0]
        if theirs != PROTOCOL_VERSION.split(".")[0]:
            raise AdapterFailure(
                f"adapter {self.spec.name} speaks protocol {self.info.get('protocol_version')}, "
                f"bugdrill needs {PROTOCOL_VERSION}"
            )
        return self.info

    async def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        if self.proc is None or self.proc.stdin is None or self.proc.stdout is None:
            raise AdapterFailure("adapter is not running")
        async with self._lock:
            self._next_id += 1
            msg = {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params or {}}
            self.proc.stdin.write((json.dumps(msg) + "\n").encode())
            await self.proc.stdin.drain()
            try:
                line = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
            except TimeoutError as exc:
                raise AdapterFailure(f"adapter {self.spec.name} did not answer {method!r} in time") from exc
            if not line:
                raise AdapterFailure(f"adapter {self.spec.name} exited while handling {method!r}")
            reply = json.loads(line)
            if "error" in reply:
                raise AdapterFailure(f"{self.spec.name}.{method}: {reply['error'].get('message')}")
            return reply.get("result")

    async def close(self) -> None:
        if self.proc is None:
            return
        try:
            if self.proc.returncode is None:
                await self.request("shutdown", {}, timeout=10)
        except Exception:  # noqa: BLE001 - shutting down anyway
            pass
        if self.proc.returncode is None:
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass
        await self.proc.wait()
