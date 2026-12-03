"""Gemini アダプタの ThinkingConfig（effort_chat / effort_work）・生成パラメータ透過・thought 収集テスト。"""

import asyncio
import json
from types import SimpleNamespace

from google.genai import errors as gerr
from google.genai import types

from ttl import corpus_log
from ttl.adapters import Delta, SessionSpec
from ttl.adapters.gemini import GeminiSession


class _FakeAsyncModels:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def generate_content_stream(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        return self.handler(len(self.calls), config)


class _FakeClient:
    def __init__(self, handler):
        self.models = _FakeAsyncModels(handler)
        self.aio = SimpleNamespace(models=self.models, caches=None)


async def _aiter(items):
    for item in items:
        yield item


def test_thinking_config_levels_and_budget() -> None:
    # effort -> thinking_level + include_thoughts
    s_low = GeminiSession(None, SessionSpec(
        model="gemini-3.5-flash-lite",
        system_context="sys",
        options={"effort": "low", "include_thoughts": True, "temperature": 0.9, "top_p": 0.95},
    ))
    cfg, using_cache = asyncio.run(s_low._build_config([], assembled=None))
    assert not using_cache
    assert cfg.thinking_config is not None
    assert cfg.thinking_config.thinking_level == types.ThinkingLevel.LOW
    assert cfg.thinking_config.include_thoughts is True
    assert cfg.temperature == 0.9
    assert cfg.top_p == 0.95

    # effort=high
    s_high = GeminiSession(None, SessionSpec(
        model="gemini-4-hydrogen",
        system_context="sys",
        model_kind="work",
        options={"effort": "high"},
    ))
    cfg_h, _ = asyncio.run(s_high._build_config([], assembled=None))
    assert cfg_h.thinking_config.thinking_level == types.ThinkingLevel.HIGH

    # effort=off -> thinking_budget=0（include_thoughts は付けない）
    s_off = GeminiSession(None, SessionSpec(
        model="gemini-2.5-flash",
        system_context="sys",
        options={"effort": "off", "include_thoughts": True},
    ))
    cfg_o, _ = asyncio.run(s_off._build_config([], assembled=None))
    assert cfg_o.thinking_config.thinking_budget == 0
    assert not cfg_o.thinking_config.include_thoughts

    # thinking_budget 明示時は level より優先
    s_bud = GeminiSession(None, SessionSpec(
        model="gemini-2.5-flash",
        system_context="sys",
        options={"effort": "high", "thinking_budget": 1024, "include_thoughts": True},
    ))
    cfg_b, _ = asyncio.run(s_bud._build_config([], assembled=None))
    assert cfg_b.thinking_config.thinking_budget == 1024
    assert cfg_b.thinking_config.thinking_level is None
    assert cfg_b.thinking_config.include_thoughts is True


def test_stream_emits_thought_delta_separate_from_text() -> None:
    secret_thought = "これは内心の思考プロセスだよ"
    spoken = "おはよー、せんせー！"

    chunk1 = SimpleNamespace(
        usage_metadata=None,
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[
            SimpleNamespace(thought=True, text=secret_thought, function_call=None),
        ]))],
    )
    chunk2 = SimpleNamespace(
        usage_metadata=SimpleNamespace(
            prompt_token_count=100, cached_content_token_count=50,
            thoughts_token_count=30, candidates_token_count=15, total_token_count=145,
        ),
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[
            SimpleNamespace(thought=False, text=spoken, function_call=None),
        ]))],
    )
    client = _FakeClient(lambda _n, _cfg: _aiter([chunk1, chunk2]))
    sess = GeminiSession(client, SessionSpec(
        model="gemini-3.5-flash-lite",
        system_context="sys",
        options={"effort": "low", "include_thoughts": True, "context_cache": False},
    ))

    async def collect():
        out = []
        async for d in sess.send("おはよ", []):
            out.append(d)
        return out

    deltas = asyncio.run(collect())
    thoughts = [d.text for d in deltas if d.kind == "thought"]
    texts = [d.text for d in deltas if d.kind == "text"]
    assert thoughts == [secret_thought]
    assert texts == [spoken]
    assert secret_thought not in "".join(texts)


def test_unsupported_thinking_400_falls_back_automatically() -> None:
    def handler(call_no, cfg):
        if call_no == 1:
            assert cfg.thinking_config is not None
            raise gerr.APIError(400, {"error": {"message": "thinking_level is not supported for this model"}})
        assert cfg.thinking_config is None
        return _aiter([SimpleNamespace(
            usage_metadata=None,
            candidates=[SimpleNamespace(content=SimpleNamespace(parts=[
                SimpleNamespace(thought=False, text="フォールバック成功！", function_call=None),
            ]))],
        )])

    client = _FakeClient(handler)
    sess = GeminiSession(client, SessionSpec(
        model="legacy-gemini-model",
        system_context="sys",
        options={"effort": "high", "include_thoughts": True, "context_cache": False},
    ))

    async def collect():
        return [d async for d in sess.send("テスト", [])]

    deltas = asyncio.run(collect())
    assert len(client.models.calls) == 2
    assert sess._thinking_disabled is True
    assert "".join(d.text for d in deltas if d.kind == "text") == "フォールバック成功！"


def test_corpus_log_records_thoughts_and_never_leaks_to_surface(tmp_path) -> None:
    char = SimpleNamespace(character_id="nanakiba_tasko", root=tmp_path, meta={"corpus_log": {"enabled": True}},
                           persona_files=lambda: [])
    p = corpus_log.record_turn(
        tmp_path,
        char,
        None,
        turn_id="t_think_1",
        room_id="dm:nanakiba_tasko",
        room_kind="private",
        scope="PRIVATE_CORE",
        model_kind="chat",
        model="gemini-3.5-flash-lite",
        state_before={"current_mode": "sweet_core", "affection": 1.0},
        recent_msgs=[],
        user_text="やっほー",
        user_kind="user",
        meta={"inner": "嬉しい", "mode": "sweet_core"},
        thoughts="まず記憶を確認して、素直に嬉しさを出そう。",
        speech="やっほー、せんせー！",
        final_mode="sweet_core",
        final_voice={"joy": 0.9, "anger": 0.0, "sorrow": 0.0, "fun": 0.8},
        used_tools=[],
    )
    assert p is not None
    rec = json.loads(p.read_text(encoding="utf-8").strip())
    assert rec["thoughts"] == "まず記憶を確認して、素直に嬉しさを出そう。"
    assert rec["speech"] == "やっほー、せんせー！"
