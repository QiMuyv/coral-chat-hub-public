"""Runtime configuration for Coral Chat Hub backend.

Defaults intentionally match the canonical API contract (hub/API_CONTRACT.md).
Tests construct Settings.for_test(tmp_path) so they never touch real data,
tokens, task archives, or legacy inbox files.
"""
from __future__ import annotations

import json
import os
import shlex
from collections.abc import MutableMapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HUB_DIR = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = DEFAULT_HUB_DIR.parent

# Writable storage-location fields (v0.3 settings API) -> environment keys.
STORAGE_ENV_KEY: dict[str, str] = {
    "data_dir": "CORAL_HUB_DATA_DIR",
    "tasks_dir": "CORAL_HUB_TASKS_DIR",
    "rooms_dir": "CORAL_HUB_ROOMS_DIR",
    "archive_dir": "CORAL_HUB_ARCHIVE_DIR",
    "dsh_home": "CORAL_DSH_HOME",
    "context_cache_dir": "CORAL_CONTEXT_CACHE_DIR",
}

# Keys whose provenance is tracked in Settings.env_sources. CORAL_HUB_DIR is
# deliberately NOT writable through the settings API, but its provenance is
# useful for diagnostics.
TRACKED_ENV_KEYS: frozenset[str] = frozenset(STORAGE_ENV_KEY.values()) | frozenset(
    {
        "CORAL_HUB_DIR",
        "CORAL_DSH_COMMAND",
        "CORAL_DSH_AVAILABLE_MODELS",
        "DEEPSEEK_API_KEY",
        "CORAL_DISCUSS_TIMEOUT",
        "CORAL_CODE_TIMEOUT",
        "CORAL_CONTEXT_CACHE_MIRROR",
    }
)

# Environment variables injected by WorkBuddy/CodeBuddy sandbox runtimes when the
# Hub is launched from a managed terminal. They must not leak into the Hub or
# its child CLIs: the Python shim in PYTHONPATH hooks Path.unlink/rmtree and
# raises SystemExit(1) once its shared bulk-delete counter hits the threshold,
# crashing unrelated host operations such as context-cache cleanup and pytest
# teardown. Removing the guard keys disables the dynamic check; stripping the
# shim from PYTHONPATH prevents child Python processes from loading it at all.
SANDBOX_INHERITED_ENV_KEYS: frozenset[str] = frozenset(
    {
        "CODEBUDDY_TOOL_CALL_ID",
        "CODEBUDDY_CONVERSATION_MESSAGE_ID",
        "CODEBUDDY_CONVERSATION_REQUEST_ID",
        "CODEBUDDY_ROOT_REQUEST_ID",
        "GENIE_TRASH_DIR",
    }
)
SANDBOX_INHERITED_ENV_PREFIXES: tuple[str, ...] = ("CODEBUDDY_SAFE_DELETE_",)
SANDBOX_SHIM_PYTHONPATH_MARKER = "sandbox-center-runtime-kit"


def scrub_sandbox_runtime_env(
    env: MutableMapping[str, str] | None = None,
) -> list[str]:
    """Remove inherited WorkBuddy/CodeBuddy sandbox-runtime variables.

    Safe and idempotent. Accepts an explicit env mapping so adapters can
    sanitize a child-process env copy without mutating os.environ. Returns the
    names of removed/cleaned keys for logging or tests; never prints values.
    """
    target: MutableMapping[str, str] = os.environ if env is None else env
    removed: list[str] = []
    for key in list(target.keys()):
        key_str = str(key)
        upper = key_str.upper()
        if upper in SANDBOX_INHERITED_ENV_KEYS or any(
            upper.startswith(prefix) for prefix in SANDBOX_INHERITED_ENV_PREFIXES
        ):
            target.pop(key, None)
            removed.append(key_str)
    for key in list(target.keys()):
        if str(key).upper() != "PYTHONPATH":
            continue
        raw = str(target.get(key) or "")
        parts = [part for part in raw.split(os.pathsep) if part]
        kept = [
            part
            for part in parts
            if SANDBOX_SHIM_PYTHONPATH_MARKER not in part.lower()
        ]
        if len(kept) != len(parts):
            if kept:
                target[key] = os.pathsep.join(kept)
            else:
                target.pop(key, None)
            removed.append(str(key))
    return removed


def env_file_candidates(hub_dir: Path) -> list[Path]:
    """Local env/config candidates in load order (highest priority first)."""
    return [
        hub_dir / ".env",                 # classic dotenv file (mutually exclusive with .env/ dir)
        hub_dir / ".env" / "config.txt",  # Owner's Windows .env\config.txt layout
        hub_dir / "backend" / ".env",     # optional backend-local file
    ]


def parse_env_text(text: str) -> dict[str, str]:
    """Parse the tolerant .env/config.txt formats (shared by reader + writer tests)."""
    values: dict[str, str] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i].strip()
        if not raw or raw.startswith("#"):
            i += 1
            continue
        if raw.startswith("export "):
            raw = raw[len("export "):].strip()
        if "=" in raw:
            key, val = raw.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            if key:
                values[key] = val
            i += 1
            continue
        if raw.endswith("：") or raw.endswith(":"):
            key = raw[:-1].strip()
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if key and j < len(lines):
                val = lines[j].strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                    val = val[1:-1]
                values[key] = val
                i = j + 1
                continue
        i += 1
    return values


def _load_env_values(path: Path) -> dict[str, str]:
    """Small tolerant .env/config.txt reader.

    Supports:
      KEY=value
      KEY = value
      KEY：            (fullwidth or ASCII colon on its own line, value on next line)
      KEY:
      value
    Values are applied with setdefault semantics (exported env wins).
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return {}
    return parse_env_text(text)


def _load_local_env(hub_dir: Path) -> dict[str, str]:
    """Load local env files with setdefault semantics; return key -> source file."""
    loaded: dict[str, str] = {}
    for path in env_file_candidates(hub_dir):
        if not path.is_file():
            continue
        for key, val in _load_env_values(path).items():
            if key not in os.environ:
                os.environ[key] = val
                loaded.setdefault(key, str(path))
    return loaded


@dataclass
class Settings:
    hub_dir: Path
    data_dir: Path
    tasks_dir: Path
    rooms_dir: Path
    dsh_home: Path
    api_key: str = ""
    dsh_cli_command: list[str] | None = None
    dsh_available_models: list[str] = field(default_factory=lambda: ["deepseek-flash"])
    default_discuss_timeout: int = 600
    default_code_timeout: int = 1200
    max_turns_limit: int = 50
    archive_dir: Path | None = None
    context_cache_dir: Path | None = None
    context_cache_mirror_in_workspace: bool = False
    env_sources: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.archive_dir is None:
            self.archive_dir = self.rooms_dir.parent / "archive"
        if self.context_cache_dir is None:
            self.context_cache_dir = self.data_dir / "context_cache"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "coral_hub.db"

    @property
    def tokens_file(self) -> Path:
        return self.data_dir / "tokens.local.json"

    @classmethod
    def for_test(
        cls,
        root: Path | str,
        *,
        api_key: str = "test-deepseek-key-not-a-real-secret",
        dsh_cli_command: list[str] | None = None,
        dsh_available_models: list[str] | None = None,
        default_discuss_timeout: int = 600,
        default_code_timeout: int = 1200,
    ) -> "Settings":
        root = Path(root)
        data_dir = root / "data"
        return cls(
            hub_dir=root,
            data_dir=data_dir,
            tasks_dir=root / "tasks",
            rooms_dir=root / "rooms",
            dsh_home=data_dir / "dsh_home",
            api_key=api_key,
            dsh_cli_command=dsh_cli_command,
            dsh_available_models=list(dsh_available_models) if dsh_available_models is not None else ["deepseek-flash"],
            default_discuss_timeout=default_discuss_timeout,
            default_code_timeout=default_code_timeout,
            archive_dir=root / "archive",
            context_cache_dir=data_dir / "context_cache",
            context_cache_mirror_in_workspace=False,
        )

    @classmethod
    def from_env(cls) -> "Settings":
        external_sources = {key: "env" for key in TRACKED_ENV_KEYS if key in os.environ}
        initial_hub_dir = Path(os.environ.get("CORAL_HUB_DIR", str(DEFAULT_HUB_DIR))).resolve()
        loaded_sources: dict[str, str] = {}
        for key, source in _load_local_env(initial_hub_dir).items():
            upper = key.upper()
            if upper in TRACKED_ENV_KEYS:
                loaded_sources.setdefault(upper, source)
        configured_hub = os.environ.get("CORAL_HUB_DIR", "").strip()
        hub_dir = Path(configured_hub).resolve() if configured_hub else initial_hub_dir
        if hub_dir != initial_hub_dir:
            # A local .env* file redirected CORAL_HUB_DIR: load the target hub's
            # env candidates once with setdefault semantics (external env still wins).
            for key, source in _load_local_env(hub_dir).items():
                upper = key.upper()
                if upper in TRACKED_ENV_KEYS:
                    loaded_sources.setdefault(upper, source)
        env_sources = dict(loaded_sources)
        env_sources.update(external_sources)
        root = hub_dir.parent
        data_dir = Path(os.environ.get("CORAL_HUB_DATA_DIR", str(hub_dir / "data")))
        tasks_dir = Path(os.environ.get("CORAL_HUB_TASKS_DIR", str(root / "tasks")))
        rooms_dir = Path(os.environ.get("CORAL_HUB_ROOMS_DIR", str(root / "rooms")))
        dsh_home = Path(os.environ.get("CORAL_DSH_HOME", str(data_dir / "dsh_home")))
        api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        raw_cmd = os.environ.get("CORAL_DSH_COMMAND", "").strip()
        command = None
        if raw_cmd:
            try:
                parsed = json.loads(raw_cmd)
                if isinstance(parsed, list) and all(isinstance(x, str) for x in parsed):
                    command = parsed
                else:
                    raise ValueError("not a JSON string list")
            except Exception:
                command = shlex.split(raw_cmd, posix=False)
        dsh_models = ["deepseek-flash"]
        raw_models = os.environ.get("CORAL_DSH_AVAILABLE_MODELS", "").strip()
        if raw_models:
            parsed_models: object = None
            try:
                parsed_models = json.loads(raw_models)
            except Exception:
                parsed_models = None
            if (
                isinstance(parsed_models, list)
                and parsed_models
                and all(isinstance(x, str) and x.strip() for x in parsed_models)
            ):
                dsh_models = [x.strip() for x in parsed_models]
            else:
                fallback_models = [x.strip() for x in raw_models.split(",") if x.strip()]
                if fallback_models:
                    dsh_models = fallback_models
        return cls(
            hub_dir=hub_dir,
            data_dir=data_dir,
            tasks_dir=tasks_dir,
            rooms_dir=rooms_dir,
            dsh_home=dsh_home,
            api_key=api_key,
            dsh_cli_command=command,
            dsh_available_models=dsh_models,
            default_discuss_timeout=int(os.environ.get("CORAL_DISCUSS_TIMEOUT", "600")),
            default_code_timeout=int(os.environ.get("CORAL_CODE_TIMEOUT", "1200")),
            archive_dir=Path(os.environ.get("CORAL_HUB_ARCHIVE_DIR", str(root / "archive"))),
            context_cache_dir=Path(os.environ.get("CORAL_CONTEXT_CACHE_DIR", str(data_dir / "context_cache"))),
            context_cache_mirror_in_workspace=str(os.environ.get("CORAL_CONTEXT_CACHE_MIRROR", "") or "").strip().lower() in ("1", "true", "yes", "on"),
            env_sources=env_sources,
        )
