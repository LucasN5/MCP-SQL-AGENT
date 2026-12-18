from pathlib import Path

from anthropic.types import Message, TextBlock

from src.config import Settings
from src.llm_cache import LlmCache, cache_key, make_llm_cache


def make_message(text: str) -> Message:
    return Message.model_validate(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
    )


def test_key_ignores_dict_order() -> None:
    a = {"model": "m", "max_tokens": 10, "messages": [{"role": "user", "content": "x"}]}
    b = {"messages": [{"content": "x", "role": "user"}], "max_tokens": 10, "model": "m"}
    assert cache_key(a) == cache_key(b)


def test_key_changes_with_any_parameter() -> None:
    base = {"model": "m", "max_tokens": 10, "system": "s", "tools": [{"name": "t"}]}
    variants = [
        base | {"model": "m2"},
        base | {"max_tokens": 11},
        base | {"system": "s2"},
        base | {"tools": [{"name": "t2"}]},
    ]
    keys = {cache_key(v) for v in variants} | {cache_key(base)}
    assert len(keys) == len(variants) + 1


def test_key_accepts_pydantic_content_blocks() -> None:
    # The agent echoes response blocks back as the assistant turn.
    block = TextBlock(type="text", text="oi")
    as_object = {"messages": [{"role": "assistant", "content": [block]}]}
    as_dict = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "oi"}]}]}
    assert cache_key(as_object) == cache_key(as_dict)


def test_round_trip(tmp_path: Path) -> None:
    cache = LlmCache(tmp_path / "cache")
    assert cache.get("abc") is None
    message = make_message("receita = 42")
    cache.put("abc", message)
    assert cache.get("abc") == message
    assert [p.name for p in (tmp_path / "cache").iterdir()] == ["abc.json"]


def test_make_llm_cache_respects_setting_and_flag(tmp_path: Path) -> None:
    on = Settings(llm_cache_enabled=True, llm_cache_dir=tmp_path)
    off = Settings(llm_cache_enabled=False, llm_cache_dir=tmp_path)
    assert isinstance(make_llm_cache(on), LlmCache)
    assert make_llm_cache(off) is None
    assert make_llm_cache(on, enabled=False) is None
    assert make_llm_cache(off, enabled=True) is not None
