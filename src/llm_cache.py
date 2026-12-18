"""On-disk cache of LLM responses: asking the same thing twice costs nothing.

Key = sha256 of the whole request (model, max_tokens, system, messages, tools and every
other parameter), so any change to the prompt or the tools is a miss. One JSON file per
response in `llm_cache_dir`, committed: CI and fresh clones replay recorded answers.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from anthropic.types import Message

from src.config import Settings


def _jsonable(value: Any) -> Any:
    """Pydantic objects (e.g. content blocks echoed back from a response) as plain dicts."""
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json", exclude_none=True)
    raise TypeError(f"Cannot hash request value of type {type(value).__name__}")


def cache_key(request: dict[str, Any]) -> str:
    canonical = json.dumps(request, sort_keys=True, ensure_ascii=False, default=_jsonable)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class LlmCache:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str) -> Message | None:
        path = self._path(key)
        if not path.exists():
            return None
        return Message.model_validate_json(path.read_text(encoding="utf-8"))

    def put(self, key: str, response: Message) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(key)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(response.model_dump_json(indent=1), encoding="utf-8")
        tmp.replace(path)  # atomic: a crash never leaves a half-written entry


def make_llm_cache(settings: Settings, *, enabled: bool | None = None) -> LlmCache | None:
    """The configured cache, or None when disabled (setting or a script's --no-cache flag)."""
    use = settings.llm_cache_enabled if enabled is None else enabled
    return LlmCache(settings.llm_cache_dir) if use else None
