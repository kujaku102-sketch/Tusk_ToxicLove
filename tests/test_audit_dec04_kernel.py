"""2026-12-04 監査（カーネル・アダプタ・表面ログ）の回帰テスト。実 API は叩かない。"""

import asyncio
import io
import json
import time
import urllib.error
from types import SimpleNamespace

import pytest
from google.genai import types

from test_adapters import TOOLS, FakeModels, FakeStream, collect, final, resp
from ttl import errors, memory
from ttl.adapters import SessionSpec, ToolResult, mock
from ttl.adapters.anthropic import AnthropicSession
from ttl.adapters.gemini import GeminiSession
from ttl.context import AssembledContext
from ttl.surface import Shaper


async def _collect_until_error(it):
    out = []
    with pytest.raises(errors.TTLError) as ei:
        async for d in it:
            out.append(d)
    return out, ei.value


# ---------------------------------------------------------------- 4 / 27 openai_compat

def test_openai_compat_sends_layer_a_persona():
    from ttl.adapters.openai_compat import _build_messages

    asm = AssembledContext(layer_a_static="PERSONA_A", layer_b_snapshot="SNAP_B", layer_c_history=[],
                           layer_d_current="hi")
    # リモート API（既定 OpenAI / DeepSeek 等）：system は Layer A 固定、Layer B は最新 user 直前へ分離（キャッシュ保護）
    msgs = _build_messages(SessionSpec(model="m", system_context="SYS"), "hi", None, asm)
    assert msgs[0]["role"] == "system"
    assert msgs[0]["content"] == "PERSONA_A"
    assert "SNAP_B" not in msgs[0]["content"]
    assert msgs[-1]["role"] == "user"
    assert "SNAP_B" in msgs[-1]["content"] and "hi" in msgs[-1]["content"]

    # ローカル LLM（Ollama / LM Studio）：ルール拘束力優先で system に Layer A + Layer B を結合
    local_msgs = _build_messages(
        SessionSpec(model="m", system_context="SYS", options={"preset": "ollama"}), "hi", None, asm
    )
    assert local_msgs[0]["role"] == "system"
    assert "PERSONA_A" in local_msgs[0]["content"] and "SNAP_B" in local_msgs[0]["content"]


@pytest.mark.parametrize("status,code", [(404, "F602"), (401, "F600"), (403, "F600"), (429, "F603"),
                                         (500, "F603"), (503, "F603")])
def test_openai_compat_http_error_codes(monkeypatch, status, code):
    from ttl.adapters import openai_compat

    def boom(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(b"err"))

    monkeypatch.setattr(openai_compat.urllib.request, "urlopen", boom)
    with pytest.raises(errors.TTLError) as ei:
        openai_compat._stream_chat_sync("http://127.0.0.1:1/v1/chat/completions", "", {}, 1.0, [False])
    assert ei.value.code == code


def test_openai_compat_network_error_is_provider_fatal(monkeypatch):
    from ttl.adapters import openai_compat

    def boom(req, timeout=None):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(openai_compat.urllib.request, "urlopen", boom)
    with pytest.raises(errors.TTLError) as ei:
        openai_compat._stream_chat_sync("http://127.0.0.1:1/v1/chat/completions", "", {}, 1.0, [False])
    assert ei.value.code == "F603"


# ---------------------------------------------------------------- 7 / 25 anthropic

def _anthropic(stream):
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    return AnthropicSession(client, SessionSpec(model="m", system_context="sys"))


async def test_anthropic_invalid_tool_use_retries_are_capped():
    n = [0]

    def stream(**kw):
        n[0] += 1
        return FakeStream([], final([SimpleNamespace(type="tool_use", id=f"t{n[0]}", name="remember",
                                                     input={"text": "x"})], "max_tokens"))

    s = _anthropic(stream)
    _out, err = await _collect_until_error(s.send("x", TOOLS))
    assert err.code == "F603"
    assert n[0] == 3  # 1回目 + 出し直し2回まで
    # 答えの無い tool_use を履歴に残さない（次の送信が壊れない）
    assert s.messages[-1]["role"] == "user"


async def test_anthropic_json_error_after_text_does_not_retry():
    n = [0]

    class BadStream(FakeStream):
        async def get_final_message(self):
            raise ValueError("bad json")

    def stream(**kw):
        n[0] += 1
        if n[0] == 1:
            return BadStream(["こんにちは"], None)
        return FakeStream(["こんにちは"], final([SimpleNamespace(type="text", text="こんにちは")], "end_turn"))

    out, err = await _collect_until_error(_anthropic(stream).send("x", []))
    assert err.code == "F603"
    assert "".join(d.text for d in out if d.kind == "text") == "こんにちは"
    assert n[0] == 1


async def test_anthropic_json_error_before_text_still_retries():
    n = [0]

    class BadStream(FakeStream):
        async def get_final_message(self):
            raise ValueError("bad json")

    def stream(**kw):
        n[0] += 1
        if n[0] == 1:
            return BadStream([], None)
        return FakeStream(["やあ"], final([SimpleNamespace(type="text", text="やあ")], "end_turn"))

    out = await collect(_anthropic(stream).send("x", []))
    assert "".join(d.text for d in out if d.kind == "text") == "やあ"
    assert n[0] == 2


# ---------------------------------------------------------------- 23 gemini

async def test_gemini_forced_tool_turn_keeps_layer_b_in_second_round():
    models = FakeModels([
        [resp(types.Part(function_call=types.FunctionCall(id="c1", name="remember", args={"text": "x"})))],
        [resp(types.Part(text="ok"))],
    ])
    created = []

    async def create(**kw):
        created.append(kw)
        return SimpleNamespace(name="cachedContents/abc", usage_metadata=None)

    client = SimpleNamespace(aio=SimpleNamespace(models=models, caches=SimpleNamespace(create=create)))
    s = GeminiSession(client, SessionSpec(model="gemini-x-audit", system_context="A\nB", cache_prefix="A",
                                          options={"context_cache": True}))
    asm = AssembledContext(layer_a_static="LAYER_A", layer_b_snapshot="LAYER_B_STATE", layer_c_history=[],
                           layer_d_current="hi")
    await collect(s.send("hi", TOOLS, force_tool="remember", assembled=asm))
    await collect(s.send_tool_results([ToolResult("c1", "remember", "ok")], TOOLS))
    cfg2, contents2 = models.configs[1], models.sent[1]
    blob = str(cfg2.system_instruction) + " ".join(str(p.text) for c in contents2 for p in (c.parts or []))
    assert cfg2.cached_content is None
    assert "LAYER_B_STATE" in blob


# ---------------------------------------------------------------- 6 / 21 / 22 / 20 kernel

async def test_concurrent_posts_leave_one_generation(kernel):
    room = "dm:nanakiba_iroha"
    mock.DELAY = 0.02
    mock.SCRIPT.extend(["一つ目の長い返事だよ" * 5, "二つ目" * 5, "三つ目" * 5])
    try:
        await kernel.post(room, "a")
        await asyncio.sleep(0.05)
        t1, t2 = await asyncio.gather(kernel.post(room, "b"), kernel.post(room, "c"))
        await asyncio.sleep(0)
        alive = [t for t in (t1, t2) if not t.done()]
        assert len(alive) <= 1
        assert kernel.runs.get(room) is None or kernel.runs[room].task in alive
        await asyncio.gather(t1, t2, return_exceptions=True)
    finally:
        mock.DELAY = 0.0


async def test_a2a_cap_keeps_user_addressed_responders(kernel):
    kernel.settings.set("characters.enabled", ["nanakiba_iroha", "claude", "domeki_kabane"])
    kernel.reload()
    members = [c.character_id for c in kernel.registry][:3]
    assert len(members) == 3
    kernel.rooms.create_group("g1", "G", members)
    kernel.rooms.update("g1", {"a2a": {"max_hops": 0}})
    calls = []

    async def fake_speak(turn, char, kind):
        calls.append(char.character_id)
        if char.character_id == members[1]:
            return f"@{kernel.registry.get(members[0]).short_name} ねえ"
        return "うん"

    kernel._speak = fake_speak
    await kernel.post("g1", "みんなおはよう")
    await kernel.wait("g1")
    assert calls == members


def test_ascii_mention_needs_left_boundary(kernel):
    assert kernel._mentions("連絡は x@claude.com まで", ["claude"]) == []
    assert kernel._mentions("@claude ねえ", ["claude"]) == ["claude"]
    assert kernel._mentions("ねえ@claude", ["claude"]) == ["claude"]


def test_a2a_max_hops_bad_values(kernel):
    kernel.rooms.create_group("g2", "G", ["nanakiba_iroha", "claude"])
    room = kernel.rooms.get("g2")
    for bad in (None, "abc", True):
        with pytest.raises(ValueError):
            kernel.rooms.update("g2", {"a2a": {"max_hops": bad}})
    room.a2a = {"max_hops": None}  # 手で書いた設定
    assert kernel._a2a(room) == (True, 4)
    room.a2a = {"max_hops": "x"}
    assert kernel._a2a(room) == (True, 4)
    room.a2a = {"max_hops": "2"}
    assert kernel._a2a(room) == (True, 2)


async def test_regenerate_drops_rejected_reply_from_scratchpad(kernel):
    room = "dm:nanakiba_iroha"
    mock.SCRIPT.append("ボツ返事ABC")
    await kernel.post(room, "質問X")
    await kernel.wait(room)
    char = kernel.registry.get("nanakiba_iroha")
    assert "ボツ返事ABC" in memory.scratchpad_path(char, room).read_text(encoding="utf-8")
    mock.SCRIPT.append("新しい返事")
    await kernel.rewind_room(room, regenerate=True)
    await kernel.wait(room)
    pad = memory.scratchpad_path(char, room).read_text(encoding="utf-8")
    assert "ボツ返事ABC" not in pad and "新しい返事" in pad
    assert pad.count("質問X") == 1
    asm = kernel.adapters.get("mock").sessions[-1].assembled[-1]
    assert not any("ボツ返事ABC" in (m.text or "") for m in asm.layer_c_history)


async def test_undo_drops_reply_and_rehears_user_message(kernel):
    room = "dm:nanakiba_iroha"
    mock.SCRIPT.append("ボツ返事DEF")
    await kernel.post(room, "質問Y")
    await kernel.wait(room)
    await kernel.rewind_room(room, regenerate=False)
    char = kernel.registry.get("nanakiba_iroha")
    pad = memory.scratchpad_path(char, room).read_text(encoding="utf-8")
    assert "ボツ返事DEF" not in pad
    mock.SCRIPT.append("つぎ")
    await kernel.post(room, "質問Z")
    await kernel.wait(room)
    pad = memory.scratchpad_path(char, room).read_text(encoding="utf-8")
    # 答えてもらえなかった質問Yは、次のターンで聞き直して③に残る
    assert "質問Y" in pad and "質問Z" in pad and "ボツ返事DEF" not in pad


class _SlowAfterExt:
    modules = [object()]

    def on_before_turn(self, ctx):
        return {}

    def on_raw_text(self, ctx, t):
        return t

    def on_speech_chunk(self, ctx, rec):
        return rec

    def __init__(self):
        self.entered = False

    def on_after_turn(self, ctx):
        self.entered = True
        time.sleep(0.3)
        return {"mode": "default"}

    def on_room_change(self, *a):
        pass

    def can_send(self, *a):
        return False


async def test_cancel_during_after_turn_still_writes_turn_end(kernel, paths):
    ext = _SlowAfterExt()
    kernel.ext = ext
    room = "dm:nanakiba_iroha"
    mock.SCRIPT.append("やっほー、元気？")
    await kernel.post(room, "hi")
    for _ in range(200):
        if ext.entered:
            break
        await asyncio.sleep(0.01)
    assert ext.entered
    await kernel.cancel(room)
    recs = [json.loads(l) for l in paths.surface_log.read_text(encoding="utf-8").splitlines() if l.strip()]
    ends = [r for r in recs if r["type"] == "turn_end"]
    assert ends and ends[-1]["room_id"] == room
    assert all(r.speaking is None for r in kernel.runs.values())


# ---------------------------------------------------------------- 14 グループID

def test_group_ids_colliding_with_scratchpad_files_are_rejected(kernel):
    from ttl.toxic_pipes import resolve_session_filename

    for bad in ("dm", "DM", "dm_x", "room_lab", "Room_x"):
        with pytest.raises(ValueError):
            kernel.rooms.create_group(bad, "G", ["nanakiba_iroha"])
    kernel.rooms.create_group("lab", "G", ["nanakiba_iroha"])
    assert resolve_session_filename("lab") == "room_lab.md"  # 既にある有効な ID のファイル名は変えない
    assert resolve_session_filename("dm:nanakiba_iroha") == "dm.md"


# ---------------------------------------------------------------- rooms（低）

def test_room_history_survives_truncated_utf8_and_missing_newline(tmp_path):
    from ttl.rooms import RoomStore

    rs = RoomStore(tmp_path)
    p = rs._path("dm:x")
    p.write_bytes('{"id":"a","kind":"user","text":"ok"}\n'.encode() + "あ".encode()[:2])
    assert [m["id"] for m in rs.history("dm:x")] == ["a"]
    rs.append("dm:x", speaker="user", name="u", text="next", kind="user")
    rs2 = RoomStore(tmp_path)
    assert [m["text"] for m in rs2.history("dm:x")] == ["ok", "next"]


def test_room_json_written_atomically(tmp_path):
    from ttl.rooms import RoomStore

    rs = RoomStore(tmp_path)
    rs.create_group("g", "G", ["a"])
    rs.update("g", {"display_name": "G2"})
    assert json.loads((tmp_path / "g.json").read_text(encoding="utf-8"))["display_name"] == "G2"
    assert not list(tmp_path.glob("*.tmp"))


# ---------------------------------------------------------------- 24 表面ログ

def _shaper(**kw):
    return Shaper(room_id="r", turn_id="t", speaker="s", speaker_name="S", mode="default", modes={}, **kw)


def _run(sh, pieces):
    recs = []
    for p in pieces:
        recs += sh.feed(p)
    recs += sh.finish()
    return recs


def _speech(recs):
    return [r["text"] for r in recs if r["type"] == "speech" and r["text"]]


def test_mid_line_flush_does_not_cut_url():
    text = "これ見てねえねえすごく長い前置きのテキストなんだけど https://example.com/search?q=abc&x=1 だよ。"
    i = text.index("?") + 2
    recs = _run(_shaper(), [text[:i], text[i:]])
    assert "q=abc" not in "".join(_speech(recs))
    assert [r["preview"] for r in recs if r["type"] == "attachment"] == ["https://example.com/search?q=abc&x=1"]


def test_mid_line_flush_does_not_leak_unfinished_tag():
    body = "あ" * 60
    text = body + "[EMO: joy+0.2]おわり。"
    i = len(body) + 6
    sp = "".join(_speech(_run(_shaper(), [text[:i], text[i:]])))
    assert "EMO" not in sp and "[" not in sp
    assert sp.endswith("おわり。")


def test_mid_line_flush_keeps_english_spaces_and_words():
    text = "ねえ Hello world this is a very long sentence without punctuation from the model okay"
    sp = _speech(_run(_shaper(), [text[i:i + 5] for i in range(0, len(text), 5)]))
    joined = " ".join(sp)
    for w in ("Hello world", "very long", "from the model okay"):
        assert w in joined, sp
    assert "Helloworld" not in "".join(sp)


def test_meta_english_line_still_filtered_when_streamed():
    text = "I'll call the tool now to check the files\nうん、見たよ。"
    sp = "".join(_speech(_run(_shaper(), [text[i:i + 4] for i in range(0, len(text), 4)])))
    assert "tool" not in sp and "見たよ" in sp


def test_forced_split_keeps_ellipsis_and_zwj_emoji():
    sp = _speech(_run(_shaper(), ["あ" * 24 + "……" + "い" * 30]))
    assert all(not c.startswith("…") or c.startswith("……") for c in sp), sp
    assert not any(c.endswith("…") and not c.endswith("……") for c in sp), sp
    fam = "👨‍👩‍👧"
    sp = _speech(_run(_shaper(), ["あ" * 23 + fam + "い" * 30]))
    assert all(not c.startswith("‍") and not c.endswith("‍") for c in sp), sp
    assert fam in "".join(sp)


# ---------------------------------------------------------------- auto.py（低）

async def test_idle_distill_skips_when_buffer_files_vanished(kernel, monkeypatch, tmp_path):
    monkeypatch.setattr(memory, "all_room_ids_with_buffer", lambda c: ["dm:gone"])
    monkeypatch.setattr(memory, "scratchpad_path", lambda c, r: tmp_path / "nope.md")
    monkeypatch.setattr(memory, "pending_archives", lambda c, r: [])
    monkeypatch.setattr(memory, "load_state", lambda c: {})
    assert await kernel.check_idle_distill() == []


def test_notice_carries_room_id_when_given():
    """発言の失敗の notice は room_id を付ける（CLI がよそのルームの強制停止を数えない）。"""
    from ttl.kernel import Kernel

    got = []

    class _K:
        def emit(self, ev, data):
            got.append((ev, data))

    Kernel.notice(_K(), "[TUSK_FORCE_STOP] x", "dm:iroha")
    Kernel.notice(_K(), "ただのお知らせ")
    assert got == [("notice", {"line": "[TUSK_FORCE_STOP] x", "room_id": "dm:iroha"}),
                   ("notice", {"line": "ただのお知らせ"})]
