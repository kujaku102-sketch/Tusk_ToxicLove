"""DeepSeek API アダプタおよび関連設定（キー・モデル・料金・サバス・reasoning_content）のテスト。"""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from ttl import characters, errors, keys, models, neutral_hub, usage_log
from ttl.adapters import AdapterRegistry, SessionSpec, ToolResult, ToolSpec
from ttl.adapters import deepseek as ds_mod
from ttl.adapters import openai_compat as oai_mod
from ttl.settings import DEFAULTS


class _FakeResponse:
    def __init__(self, body: bytes, content_type: str = "text/event-stream") -> None:
        self._buf = BytesIO(body)
        self.headers = {"Content-Type": content_type}

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: Any) -> None:
        pass

    def __iter__(self):
        return iter(self._buf)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)


def test_deepseek_wiring_defaults():
    assert "deepseek" in DEFAULTS["adapters"]["enabled"]
    assert "DEEPSEEK_API_KEY" in keys.KEY_NAMES
    assert "deepseek" in models.FETCHERS
    assert characters.DEFAULT_MODELS["deepseek"] == ("deepseek-chat", "deepseek-reasoner")
    assert neutral_hub.DEFAULT_MODELS["deepseek"] == "deepseek-chat"
    assert "deepseek" in neutral_hub.pick_adapters("auto", {"DEEPSEEK_API_KEY": "sk-test"})
    assert usage_log._est_usd("deepseek-chat", 1_000_000, 500_000, 1_000_000) == pytest.approx(
        (500_000 * 0.27 + 500_000 * 0.07 + 1_000_000 * 1.10) / 1_000_000.0
    )
    assert usage_log._est_usd("deepseek-reasoner", 1_000_000, 0, 1_000_000) == pytest.approx(
        (0.55 + 2.19)
    )


@pytest.mark.asyncio
async def test_deepseek_missing_key_raises_f600(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    reg = AdapterRegistry(["deepseek"])
    adapter = reg.get("deepseek")
    assert adapter.adapter_id == "deepseek"
    session = adapter.open_session(SessionSpec(model="deepseek-chat", system_context="sys"))
    with pytest.raises(errors.TTLError) as ei:
        async for _ in session.send("hi", []):
            pass
    assert ei.value.code == "F600"
    assert ei.value.component == "adapter.deepseek"


@pytest.mark.asyncio
async def test_deepseek_stream_reasoning_cache_and_tool_roundtrip(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-secret")
    usage_path = tmp_path / "cache.jsonl"
    usage_log.configure(usage_path)

    sent_payloads: list[dict[str, Any]] = []
    sent_urls: list[str] = []

    sse_turn1 = (
        'data: {"choices":[{"delta":{"reasoning_content":"まず確認する"}}]}\n\n'
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_ds1","function":{"name":"read_file","arguments":"{\\"path\\":\\"a.txt\\"}"}}]}}]}\n\n'
        'data: {"choices":[{"finish_reason":"tool_calls","delta":{}}],"usage":{"prompt_tokens":1000,"completion_tokens":50,"total_tokens":1050,"prompt_cache_hit_tokens":800}}\n\n'
        'data: [DONE]\n\n'
    ).encode("utf-8")

    sse_turn2 = (
        'data: {"choices":[{"delta":{"reasoning_content":"結果を読んだ"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"確認できたよ。"}}]}\n\n'
        'data: {"choices":[{"finish_reason":"stop","delta":{}}],"usage":{"prompt_tokens":1100,"completion_tokens":20,"total_tokens":1120,"prompt_cache_hit_tokens":900}}\n\n'
        'data: [DONE]\n\n'
    ).encode("utf-8")

    responses = [_FakeResponse(sse_turn1), _FakeResponse(sse_turn2)]

    def fake_urlopen(req, timeout=None):
        sent_urls.append(req.full_url)
        sent_payloads.append(json.loads(req.data.decode("utf-8")))
        return responses.pop(0)

    monkeypatch.setattr(oai_mod.urllib.request, "urlopen", fake_urlopen)

    reg = AdapterRegistry(["deepseek"])
    adapter = reg.get("deepseek")
    session = adapter.open_session(SessionSpec(model="deepseek-reasoner", system_context="sys"))

    tools = [ToolSpec(name="read_file", description="read", parameters={"type": "object"})]
    deltas1 = [d async for d in session.send("確認して", tools)]
    assert any(d.kind == "thought" and "まず確認する" in d.text for d in deltas1)
    assert any(d.kind == "tool_call" and d.tool_call and d.tool_call.name == "read_file" for d in deltas1)

    deltas2 = [
        d async for d in session.send_tool_results(
            [ToolResult(call_id="call_ds1", name="read_file", content="hello")],
            tools,
        )
    ]
    assert any(d.kind == "text" and "確認できたよ。" in d.text for d in deltas2)
    assert sent_urls[0] == "https://api.deepseek.com/v1/chat/completions"

    # 2ターン目の送信ペイロードで、assistant の tool_calls メッセージに reasoning_content が保持されていること
    asst_msgs = [m for m in sent_payloads[1]["messages"] if m.get("role") == "assistant"]
    assert asst_msgs and asst_msgs[0].get("reasoning_content") == "まず確認する"

    # prompt_cache_hit_tokens が usage_log に cached として記録されていること
    rows = usage_log.read(usage_path)
    assert len(rows) == 2
    assert rows[0]["cached"] == 800
    assert rows[1]["cached"] == 900
    usage_log.configure(None)


def test_deepseek_fetch_models(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-secret")
    body = json.dumps({"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]}).encode("utf-8")

    def fake_urlopen(req, timeout=None):
        assert req.full_url == "https://api.deepseek.com/v1/models"
        return _FakeResponse(body, content_type="application/json")

    monkeypatch.setattr(oai_mod.urllib.request, "urlopen", fake_urlopen)
    out = ds_mod.fetch_models()
    assert out == ["deepseek-chat", "deepseek-reasoner"]
