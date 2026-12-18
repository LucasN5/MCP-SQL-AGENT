"""Scripted LLM for agent tests: returns prepared Messages and records every request."""

from __future__ import annotations

import itertools
import json
from typing import Any

from anthropic.types import Message

_ids = itertools.count(1)


def tool_use(name: str, **arguments: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"toolu_{next(_ids):04d}", "name": name, "input": arguments}


def message(*blocks: dict[str, Any], stop_reason: str | None = None) -> Message:
    if stop_reason is None:
        stop_reason = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
    return Message.model_validate(
        {
            "id": f"msg_{next(_ids):04d}",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": list(blocks),
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": 1000,
                "output_tokens": 200,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        }
    )


def final(answer: str, chart: dict[str, Any] | None = None) -> Message:
    text = json.dumps({"answer": answer, "chart_spec": chart}, ensure_ascii=False)
    return message({"type": "text", "text": text})


class _Messages:
    def __init__(self, script: list[Message]) -> None:
        self._script = list(script)
        self.requests: list[dict[str, Any]] = []

    def create(self, **request: Any) -> Message:
        # Snapshot: the agent keeps appending to the same messages list after the call.
        self.requests.append({**request, "messages": list(request["messages"])})
        if not self._script:
            raise AssertionError("the agent made more LLM calls than scripted")
        return self._script.pop(0)


class FakeAnthropic:
    def __init__(self, *script: Message) -> None:
        self.messages = _Messages(list(script))

    @property
    def requests(self) -> list[dict[str, Any]]:
        return self.messages.requests
