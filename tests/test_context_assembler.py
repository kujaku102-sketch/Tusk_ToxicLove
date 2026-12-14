"""Stateless + ContextAssembler（docs/spec/11）のテスト。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from google.genai import types

from ttl import context, memory
from ttl.adapters import SessionSpec, ToolResult, ToolSpec, mock
from ttl.adapters.anthropic import AnthropicSession
from ttl.adapters.gemini import GeminiSession


def test_strip_bookmark_block_removes_stale_hints():
    raw = (
        "[記憶のしおり候補]\n"
        "- long_term_memory/people/文豪/diary_log.md L10-L30（関連度高）\n"
        "- focus_cache/current_focus.md\n\n"
        "ねぇ、昨日の続き話そ？"
    )
    cleaned = context.strip_bookmark_block(raw)
    assert "[記憶のしおり候補]" not in cleaned
    assert "diary_log.md" not in cleaned
    assert cleaned == "ねぇ、昨日の続き話そ？"


def test_session_store_compacts_old_tool_results_and_strips_bookmarks():
    store = context.SessionStore()
    # Turn 1 (will become age=2 -> compacted)
    store.record_turn(
        user_text="[記憶のしおり候補]\n- long_term_memory/a.md\n\n昔の記憶読んで",
        assistant_text="読んだよ！",
        tool_rounds=[(
            [{"call_id": "c1", "name": "read_memory", "args": {"path": "long_term_memory/a.md", "start_line": 12, "end_line": 48}}],
            [{"call_id": "c1", "name": "read_memory", "content": "めっちゃ長い生テキスト" * 100, "is_error": False}],
        )],
    )
    # Turn 2 (age=1 -> kept detailed)
    store.record_turn(
        user_text="今のファイル確認して",
        assistant_text="確認したよ",
        tool_rounds=[(
            [{"call_id": "c2", "name": "read_artifact", "args": {"path": "app.py"}}],
            [{"call_id": "c2", "name": "read_artifact", "content": "print('hello')", "is_error": False}],
        )],
    )

    hist = store.compact_history(max_turns=10, compress_age=2)
    assert len(hist) == 4
    # Turn 1 user: bookmark stripped
    assert "[記憶のしおり候補]" not in hist[0].text
    assert hist[0].text == "昔の記憶読んで"
    # Turn 1 assistant: raw tool text compressed to 1-line summary
    assert "[過去ツール参照済: read_memory (long_term_memory/a.md L12-L48" in hist[1].text
    assert "めっちゃ長い生テキスト" not in hist[1].text
    assert "読んだよ！" in hist[1].text
    # Turn 2 assistant: age=1 keeps raw snippet
    assert "print('hello')" in hist[3].text


async def test_gemini_stateless_assembled_layers_and_fresh_snapshot():
    sent_contents = []
    sent_configs = []

    class FakeModels:
        async def generate_content_stream(self, *, model, contents, config=None):
            sent_contents.append(list(contents))
            sent_configs.append(config)

            async def gen():
                yield types.GenerateContentResponse(
                    candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text="了解！")]))],
                    usage_metadata=types.GenerateContentResponseUsageMetadata(total_token_count=200),
                )
            return gen()

    client = SimpleNamespace(aio=SimpleNamespace(models=FakeModels()))
    s = GeminiSession(client, SessionSpec(model="gemini-3.5-flash-lite", system_context="STATIC", options={"context_cache": False}))

    asm1 = context.AssembledContext(
        layer_a_static="PERSONA_V4",
        layer_b_snapshot="affection: 0.30",
        layer_c_history=[],
        layer_d_current="おはよう",
    )
    _ = [d async for d in s.send("おはよう", [], assembled=asm1)]

    # Next turn: Layer B is refreshed to affection: 0.75, Layer C has compacted Turn 1
    asm2 = context.AssembledContext(
        layer_a_static="PERSONA_V4",
        layer_b_snapshot="affection: 0.75",
        layer_c_history=[
            context.NeutralMessage(role="user", text="おはよう"),
            context.NeutralMessage(role="assistant", text="了解！"),
        ],
        layer_d_current="いまの気分は？",
    )
    _ = [d async for d in s.send("いまの気分は？", [], assembled=asm2)]

    assert sent_configs[0].system_instruction == "PERSONA_V4"
    assert sent_configs[1].system_instruction == "PERSONA_V4"
    assert "affection: 0.30" in sent_contents[0][-1].parts[0].text
    assert [c.role for c in sent_contents[1]] == ["user", "model", "user"]
    assert sent_contents[1][0].parts[0].text == "おはよう"
    assert "affection: 0.30" not in sent_contents[1][-1].parts[0].text
    assert "affection: 0.75" in sent_contents[1][-1].parts[0].text
    assert sent_contents[1][-1].parts[0].text.endswith("いまの気分は？")


async def test_anthropic_stateless_splits_cached_layer_a_and_fresh_layer_b():
    captured = []

    class FakeStream:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        def __aiter__(self):
            async def gen():
                yield SimpleNamespace(type="text", text="OK")
            return gen()
        async def get_final_message(self):
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="OK")],
                stop_reason="end_turn",
                usage=SimpleNamespace(input_tokens=10, output_tokens=2, cache_read_input_tokens=0, cache_creation_input_tokens=0),
            )

    def stream(**kw):
        captured.append({**kw, "messages": list(kw["messages"])})
        return FakeStream()

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    s = AnthropicSession(client, SessionSpec(model="claude-opus-5-5", system_context="sys"))
    asm = context.AssembledContext(
        layer_a_static="STATIC_PERSONA",
        layer_b_snapshot="FRESH_STATE_0.88",
        layer_c_history=[
            context.NeutralMessage(role="user", text="前ターン"),
            context.NeutralMessage(role="assistant", text="前返答"),
        ],
        layer_d_current="今回ターン",
    )
    _ = [d async for d in s.send("今回ターン", [], assembled=asm)]
    sys_blocks = captured[0]["system"]
    assert len(sys_blocks) == 2
    assert sys_blocks[0]["text"] == "STATIC_PERSONA" and sys_blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert sys_blocks[1]["text"] == "FRESH_STATE_0.88" and "cache_control" not in sys_blocks[1]
    assert [m["role"] for m in captured[0]["messages"]] == ["user", "assistant", "user"]


async def test_kernel_shares_session_store_across_chat_and_work_and_dumps_debug(kernel, paths):
    kernel.settings.set("context.debug_dump", True)
    char = kernel.registry.get("nanakiba_iroha")
    assert char is not None

    mock.SCRIPT.extend(["雑談返答だよ", "作業返答だよ"])
    await kernel.post("dm:nanakiba_iroha", "雑談しよ")
    await kernel.wait("dm:nanakiba_iroha")

    # Update state.json between turns -> Layer B must reflect fresh state immediately
    st = memory.load_state(char)
    st["affection"] = 0.82
    memory.save_state(char, st)

    # Switch to /work (work model) in the same DM -> must still see Turn 1 in Layer C!
    await kernel.post("dm:nanakiba_iroha", "/work これ調べて")
    await kernel.wait("dm:nanakiba_iroha")

    asm = kernel.last_assembled[("dm:nanakiba_iroha", "nanakiba_iroha")]
    # on_user_input adds +0.01 per message -> 0.83 is reflected fresh in Layer B
    assert "0.83" in asm.layer_b_snapshot
    assert "沼" in asm.layer_b_snapshot
    assert any("雑談しよ" in m.text for m in asm.layer_c_history)
    assert any("雑談返答だよ" in m.text for m in asm.layer_c_history)
    tb = asm.token_breakdown()
    assert tb["total"] == tb["layer_a"] + tb["layer_b"] + tb["layer_c"] + tb["layer_d"]

    dump_file = paths.runtime / "context_debug.jsonl"
    assert dump_file.exists()
    rows = [json.loads(ln) for ln in dump_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) == 2
    assert rows[-1]["tokens"]["total"] > 0
