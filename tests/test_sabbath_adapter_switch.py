"""サバスちゃん（neutral_hub）の駆動API・モデル設定切替と options 引き渡しテスト。"""

from __future__ import annotations

import pytest

from ttl import neutral_hub
from ttl.adapters import Delta, SessionSpec
from ttl.rpc import core_system


class _CaptureAdapter:
    def __init__(self, adapter_id: str, reply: str) -> None:
        self.adapter_id = adapter_id
        self.reply = reply
        self.specs: list[SessionSpec] = []

    def open_session(self, spec: SessionSpec):
        self.specs.append(spec)
        reply = self.reply

        class _Sess:
            async def send(self, text, tools, **kw):
                yield Delta("text", text=reply)
                yield Delta("done", reason="end")

            async def close(self):
                pass

        return _Sess()


def test_pick_adapters_supports_deepseek_and_local_openai_compat():
    assert neutral_hub.pick_adapters("auto", {"DEEPSEEK_API_KEY": "sk-ds"}) == ["deepseek"]
    assert neutral_hub.pick_adapters(
        "auto",
        {},
        openai_options={"base_url": "http://127.0.0.1:11434/v1", "api_key_env": ""},
    ) == ["openai_compat"]
    assert neutral_hub.pick_adapters("deepseek", {}) == ["deepseek"]
    assert neutral_hub.pick_adapters("off", {"ANTHROPIC_API_KEY": "sk-a"}) == []


@pytest.mark.asyncio
async def test_hub_switch_adapter_and_pass_options(kernel):
    ds = _CaptureAdapter("deepseek", '{"seeds":[{"topic":"テスト","summary":"DeepSeek駆動","source":"inbox","privacy":"PUBLIC_SAFE","ttl_hours":24}],"report":"OK"}')
    oai = _CaptureAdapter("openai_compat", '{"action":"reply","reply":"ローカル応答OK"}')
    kernel.adapters._loaded["deepseek"] = ds
    kernel.adapters._loaded["openai_compat"] = oai
    kernel.settings.set("adapters.deepseek", {"base_url": "https://custom.deepseek.example/v1"})
    kernel.settings.set("adapters.openai_compat", {"base_url": "http://127.0.0.1:11434/v1", "api_key_env": ""})

    # DeepSeek へ切替 → 巡回で custom base_url とカスタムモデルが渡る
    cmds = core_system.commands()
    kernel._mark_hub_dead("deepseek")
    cmds["settings.set"](kernel, {"key": "neutral_hub.adapter", "value": "deepseek"})
    cmds["settings.set"](kernel, {"key": "neutral_hub.model", "value": "deepseek-reasoner"})
    assert "deepseek" not in getattr(kernel, "_hub_dead_adapters", set())

    st = kernel.hub_status()
    assert st["adapter"] == "deepseek"
    assert st["model"] == "deepseek-reasoner"
    assert st["setting_adapter"] == "deepseek"

    (kernel.hub.inbox / "memo.txt").write_text("新しいテストメモだよ", encoding="utf-8")
    res = await kernel.hub_crawl(reason="manual")
    assert len(res["added"]) == 1
    assert ds.specs and ds.specs[0].model == "deepseek-reasoner"
    assert ds.specs[0].options.get("base_url") == "https://custom.deepseek.example/v1"

    # OpenAI互換（ローカル）へ切替 → hub_command でローカル base_url が渡る
    cmds["settings.set"](kernel, {"key": "neutral_hub.adapter", "value": "openai_compat"})
    cmds["settings.set"](kernel, {"key": "neutral_hub.model", "value": None})
    out = await kernel.hub_command("なんか面白いことある？")
    assert out["reply"] == "ローカル応答OK"
    assert oai.specs and oai.specs[0].options.get("base_url") == "http://127.0.0.1:11434/v1"
