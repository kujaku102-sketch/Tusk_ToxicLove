"""計画書の積み残し：部屋の設定をあとから変える・ワークスペース複数・room_change・添付・拡張機能・トーク画面・キャラの有効化。"""

import base64
import json

import pytest
from starlette.testclient import TestClient

from conftest import surface_records
from ttl.adapters import mock
from ttl.server import create_app

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _ws_call(ws, mid, cmd, **args):
    ws.send_json({"id": mid, "cmd": cmd, "args": args})
    while True:
        msg = ws.receive_json()
        if msg.get("id") == mid:
            return msg


# ---------------------------------------------------------------- room.update / delete


async def test_update_group_room_persists_and_rebuilds_sessions(kernel):
    kernel.rooms.create_group("dev", "開発", ["nanakiba_iroha", "claude"])
    mock.SCRIPT.extend(["a", "b"])
    await kernel.post("dev", "やっほ")
    await kernel.wait("dev")
    assert any(k[0] == "dev" for k in kernel.sessions)

    room = await kernel.update_room("dev", {"display_name": "作業場", "purpose": "custom", "model": "auto",
                                            "members": ["claude"], "order": "random",
                                            "a2a": {"enabled": False, "max_hops": 2}, "talk_screen": "iroha"})
    assert (room.display_name, room.purpose, room.model, room.members) == ("作業場", "custom", "auto", ["claude"])
    assert not any(k[0] == "dev" for k in kernel.sessions)  # 初期文脈が変わるので作り直す
    kernel.reload()
    again = kernel.rooms.get("dev")
    assert (again.display_name, again.model, again.order, again.talk_screen) == ("作業場", "auto", "random", "iroha")
    assert kernel._a2a(again) == (False, 2)

    # chat に戻すと model は chat にそろう
    room = await kernel.update_room("dev", {"purpose": "work"})
    assert room.model == "chat" and kernel._model_kind(room, "hi", []) == "work"


async def test_update_rejects_bad_values(kernel):
    kernel.rooms.create_group("dev", "開発", ["claude"])
    for bad in ({"purpose": "nap"}, {"model": "turbo"}, {"members": ["nobody"]}, {"members": []},
                {"order": "loud"}, {"kind": "private"}, {"workspace": "nowhere"}):
        with pytest.raises((ValueError, KeyError)):
            await kernel.update_room("dev", bad)
    assert kernel.rooms.get("dev").members == ["claude"]


async def test_update_private_room_keeps_only_overrides(kernel):
    room = await kernel.update_room("dm:nanakiba_iroha", {"purpose": "work", "talk_screen": "vanilla"})
    assert room.purpose == "work" and room.talk_screen == "vanilla"
    with pytest.raises(ValueError):
        await kernel.update_room("dm:nanakiba_iroha", {"members": ["claude"]})
    kernel.reload()
    assert kernel.rooms.get("dm:nanakiba_iroha").purpose == "work"
    # None でキャラの初期値（character.json の talk_screen）に戻る
    room = await kernel.update_room("dm:nanakiba_iroha", {"talk_screen": None})
    assert "iroha" in room.talk_screen


async def test_delete_group_keeps_history(kernel):
    kernel.rooms.create_group("tmp", "一時", ["claude"])
    mock.SCRIPT.append("ok")
    await kernel.post("tmp", "hi")
    await kernel.wait("tmp")
    assert await kernel.delete_room("tmp")
    assert kernel.rooms.get("tmp") is None
    assert not await kernel.delete_room("dm:claude")  # 個チャは消さない
    kernel.rooms.create_group("tmp", "一時", ["claude"])
    assert kernel.rooms.history("tmp")  # 同じIDで作り直せば会話が戻る


# ---------------------------------------------------------------- room_change


async def test_focus_writes_room_change(kernel, paths):
    kernel.rooms.create_group("dev", "開発", ["nanakiba_iroha", "claude"])
    kernel.focus_room("dev")
    rec = [r for r in surface_records(paths) if r["type"] == "room_change"][-1]
    assert rec["room_id"] == "dev" and rec["members"] == ["nanakiba_iroha", "claude"]


# ---------------------------------------------------------------- ワークスペース


async def test_room_workspace_is_used_by_tools(kernel, tmp_path):
    other = tmp_path / "novel"
    roots = kernel.add_workspace("novel", str(other))
    assert roots["novel"] == str(other)
    kernel.rooms.create_group("w", "原稿", ["claude"], purpose="work")
    await kernel.update_room("w", {"workspace": "novel"})
    mock.SCRIPT.extend([{"tool": "write_artifact", "args": {"path": "a.md", "content": "# 1"}}, "書いた"])
    await kernel.post("w", "書いて")
    await kernel.wait("w")
    assert (other / "a.md").read_text(encoding="utf-8") == "# 1"
    assert not (kernel.paths.workspace / "a.md").exists()
    # 外したら default に戻る（フォルダは消さない）
    kernel.remove_workspace("novel")
    assert kernel.workspace_for(kernel.rooms.get("w")) == kernel.paths.workspace
    assert other.is_dir()
    with pytest.raises(ValueError):
        kernel.add_workspace("bad name", str(other))
    with pytest.raises(ValueError):
        kernel.remove_workspace("default")


def test_workspace_commands_follow_room(kernel, tmp_path):
    other = tmp_path / "ws2"
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            assert _ws_call(ws, 1, "workspace.add", name="two", path=str(other))["ok"]
            _ws_call(ws, 2, "room.create", room_id="r2", display_name="r2", members=["claude"])
            assert _ws_call(ws, 3, "room.update", room_id="r2", workspace="two")["result"]["workspace"] == "two"
            assert _ws_call(ws, 4, "workspace.write", room_id="r2", path="x.txt", text="hi")["ok"]
            assert (other / "x.txt").read_text() == "hi"
            files = _ws_call(ws, 5, "workspace.list", workspace="two")["result"]["files"]
            assert [f["path"] for f in files] == ["x.txt"]
            assert not _ws_call(ws, 6, "workspace.list", workspace="nope")["ok"]
            (other / "p.png").write_bytes(PNG)
            res = _ws_call(ws, 7, "workspace.read", workspace="two", path="p.png")["result"]
            assert res["reason"] == "image" and res["data_url"].startswith("data:image/png;base64,")
            assert _ws_call(ws, 8, "room.focus", room_id="r2")["ok"]
            assert _ws_call(ws, 9, "room.delete", room_id="r2")["result"] == {"deleted": True}


async def test_char_default_workspace(kernel, tmp_path):
    """キャラの既定の場所：個チャと新しく作る部屋の初期値。グループは作った後は部屋の設定のまま。"""
    repo = tmp_path / "iroha_repo"
    kernel.add_workspace("iroha_repo", str(repo))
    # 個チャで変えてあった場所は、キャラの場所を決めると外れて揃う
    other = tmp_path / "other"
    kernel.add_workspace("other", str(other))
    await kernel.update_room("dm:nanakiba_iroha", {"workspace": "other"})
    assert kernel.set_char_workspace("nanakiba_iroha", "iroha_repo") == {"workspace": "iroha_repo"}
    meta = json.loads((kernel.paths.characters / "nanakiba_iroha" / "character.json").read_text(encoding="utf-8"))
    assert meta["workspace"] == "iroha_repo"
    assert kernel.rooms.get("dm:nanakiba_iroha").workspace == "iroha_repo"
    assert kernel.workspace_for(kernel.rooms.get("dm:nanakiba_iroha")) == repo
    assert kernel.rooms.get("dm:claude").workspace == "default"
    kernel.reload()
    assert kernel.rooms.get("dm:nanakiba_iroha").workspace == "iroha_repo"
    assert next(c for c in kernel.character_list() if c["character_id"] == "nanakiba_iroha")["workspace"] == "iroha_repo"
    # 新しいグループは、既定の場所を持つ最初のメンバーのもの。明示したらそっち
    assert kernel.create_group("g1", "g1", ["claude", "nanakiba_iroha"]).workspace == "iroha_repo"
    assert kernel.create_group("g2", "g2", ["claude"]).workspace == "default"
    assert kernel.create_group("g3", "g3", ["nanakiba_iroha"], workspace="other").workspace == "other"
    with pytest.raises(ValueError):
        kernel.create_group("g4", "g4", ["claude"], workspace="nowhere")
    # 後からキャラの場所を変えてもグループはそのまま
    kernel.set_char_workspace("nanakiba_iroha", "other")
    assert kernel.rooms.get("g1").workspace == "iroha_repo"
    assert kernel.rooms.get("dm:nanakiba_iroha").workspace == "other"
    # 外すと default
    kernel.set_char_workspace("nanakiba_iroha", "default")
    assert "workspace" not in json.loads(
        (kernel.paths.characters / "nanakiba_iroha" / "character.json").read_text(encoding="utf-8"))
    assert kernel.rooms.get("dm:nanakiba_iroha").workspace == "default"
    for bad in (("nanakiba_iroha", "nowhere"), ("../x", "default"), ("nobody", "default")):
        with pytest.raises(ValueError):
            kernel.set_char_workspace(*bad)


def test_char_workspace_command(kernel, tmp_path):
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            assert _ws_call(ws, 1, "workspace.add", name="cw", path=str(tmp_path / "cw"))["ok"]
            res = _ws_call(ws, 2, "character.workspace", character_id="claude", workspace="cw")
            assert res["result"] == {"workspace": "cw"}
            room = _ws_call(ws, 3, "room.create", room_id="r", members=["claude"])["result"]
            assert room["workspace"] == "cw"
            assert not _ws_call(ws, 4, "character.workspace", character_id="claude", workspace="nope")["ok"]


# ---------------------------------------------------------------- 添付（画像・ファイル）


async def test_image_and_file_attachments(kernel):
    (kernel.paths.workspace / "shot.png").write_bytes(PNG)
    mock.SCRIPT.append("見えた")
    atts = [{"kind": "image", "path": "shot.png"},
            {"kind": "image", "name": "paste.png", "data": "data:image/png;base64," + base64.b64encode(PNG).decode()},
            {"kind": "image", "data": base64.b64encode(b"not an image").decode(), "mime": "text/plain"},
            {"kind": "file", "path": "notes/plan.md"}]
    await kernel.post("dm:claude", "これ見て", attachments=atts)
    await kernel.wait("dm:claude")
    session = kernel.adapters.get("mock").sessions[-1]
    assert [m for m, _ in session.images[-1]] == ["image/png", "image/png"]  # 画像でないものは捨てる
    sent = session.received[-1]
    assert "[🖼 shot.png]" in sent and "[📎 notes/plan.md]" in sent and "read_artifact" in sent
    assert kernel.rooms.history("dm:claude")[0]["images"] == 2


async def test_image_goes_only_to_first_receivers_in_group(kernel):
    kernel.rooms.create_group("g", "g", ["nanakiba_iroha", "claude"])
    (kernel.paths.workspace / "shot.png").write_bytes(PNG)
    mock.SCRIPT.extend(["いろは", "くろーど"])
    await kernel.post("g", "見て", attachments=[{"kind": "image", "path": "shot.png"}])
    await kernel.wait("g")
    sess = kernel.adapters.get("mock").sessions
    assert all(len(s.images[-1]) == 1 for s in sess[-2:])  # どちらもユーザー発言を初めて受け取る
    mock.SCRIPT.extend(["2回目", "2回目"])
    await kernel.post("g", "次")
    await kernel.wait("g")
    assert all(s.images[-1] == [] for s in sess[-2:])


# ---------------------------------------------------------------- 拡張機能


def _ext(paths, ext_id, kind, **extra):
    d = paths.extensions / ext_id
    d.mkdir(parents=True, exist_ok=True)
    data = {"schema_version": 1, "extension_id": ext_id, "version": "0.1.0", "kind": kind,
            "core_compatibility": {"ttl_surface_schema": 1}, "subscribes": ["speech"], **extra}
    (d / "extension.json").write_text(json.dumps(data), encoding="utf-8")
    return d


MODULE = '''
calls = []

class Mod:
    def on_raw_text(self, ctx, text):
        return text.replace("ばか", "すき")

    def on_speech_chunk(self, ctx, rec):
        rec["text"] = rec["text"] + "♪"
        rec["seq"] = -1   # 順番は変えさせない
        return rec

    def on_room_change(self, ctx, room_id, members):
        calls.append(room_id)

def create_module():
    return Mod()
'''


async def test_module_extension_hooks(kernel, paths):
    d = _ext(paths, "decor", "module", entry="mod.py")
    (d / "mod.py").write_text(MODULE, encoding="utf-8")
    kernel.settings.set("extensions.enabled", ["decor"])
    kernel.reload()
    assert "decor" in kernel.ext.modules
    mock.SCRIPT.append("ばかだなあ。")
    await kernel.post("dm:claude", "hi")
    await kernel.wait("dm:claude")
    speech = [r for r in surface_records(paths) if r["type"] == "speech"]
    assert speech and all(r["text"].endswith("♪") and r["seq"] > 0 for r in speech)
    assert "すき" in "".join(r["text"] for r in speech)
    kernel.focus_room("dm:claude")
    assert kernel.ext.modules["decor"].on_room_change.__self__ is not None


async def test_broken_module_is_stopped_not_the_turn(kernel, paths):
    d = _ext(paths, "boom", "module", entry="mod.py")
    (d / "mod.py").write_text("def on_speech_chunk(ctx, rec):\n    raise RuntimeError('x')\n", encoding="utf-8")
    kernel.settings.set("extensions.enabled", ["boom"])
    kernel.reload()
    mock.SCRIPT.append("話せる。")
    await kernel.post("dm:claude", "hi")
    await kernel.wait("dm:claude")
    assert kernel.rooms.history("dm:claude")[-1]["text"] == "話せる。"
    assert "boom" not in kernel.ext.modules
    assert "M260" in paths.issue_log.read_text(encoding="utf-8")


def test_extension_manifest_validation(kernel, paths):
    _ext(paths, "ok-reader", "log_reader", sends_events=["touch"], capabilities=["post_ext_event"])
    _ext(paths, "wrong-id", "log_reader")
    (paths.extensions / "wrong-id" / "extension.json").write_text(
        json.dumps({"extension_id": "other", "kind": "log_reader"}), encoding="utf-8")
    _ext(paths, "bad-event", "log_reader", sends_events=["explode"])
    _ext(paths, "no-entry", "module", entry="missing.py")
    kernel.settings.set("extensions.enabled", ["ok-reader", "wrong-id", "bad-event", "no-entry"])
    kernel.reload()
    rows = {r["extension_id"]: r for r in kernel.ext.list()}
    assert rows["ok-reader"]["problems"] == [] and kernel.ext.can_send("ok-reader", "touch")
    assert not kernel.ext.can_send("ok-reader", "voice_text")
    for bad in ("wrong-id", "bad-event", "no-entry"):
        assert rows[bad]["problems"], bad


# ---------------------------------------------------------------- トーク画面・キャラ・キー


def test_talk_screen_save_and_list(kernel, paths):
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            names = [t["name"] for t in _ws_call(ws, 1, "talk_screen.list")["result"]]
            assert names[0] == "vanilla" and "iroha" in names
            css = ":root { --talk-accent: #ff00aa; }"
            assert _ws_call(ws, 2, "talk_screen.save", name="mine", css=css)["result"]["created"]
            got = _ws_call(ws, 3, "talk_screen.read", name="mine")["result"]
            assert got["css"] == css and got["edited"]
            for bad_name, bad_css in (("../x", css), ("ok", "@import url(x.css);"),
                                      ("ok", ":root{--talk-bg-image:url('https://evil')}"),
                                      ("ok", "</style><script>")):
                assert not _ws_call(ws, 4, "talk_screen.save", name=bad_name, css=bad_css)["ok"], bad_css
        assert "#ff00aa" in client.get("/api/talk_screens/mine.css").text


async def test_character_disable_keeps_folder(kernel, paths):
    from ttl.server import _disable

    await _disable(kernel, "claude")
    assert "claude" not in kernel.settings.get("characters.enabled")
    assert kernel.rooms.get("dm:claude") is None
    assert (paths.characters / "claude" / "character.json").exists()
    rows = {c["character_id"]: c for c in kernel.character_list()}
    assert rows["claude"]["enabled"] is False and rows["nanakiba_iroha"]["model_chat"]


def test_keys_status_never_returns_the_key(kernel, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "abcd-secret-1234")
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            rows = {r["name"]: r for r in _ws_call(ws, 1, "keys.status")["result"]}
    assert rows["GEMINI_API_KEY"]["set"] is True
    assert "secret" not in json.dumps(rows) and rows["GEMINI_API_KEY"]["hint"].endswith("1234）")


# ---------------------------------------------------------------- 🎤


async def test_voice_transcribe_with_fake_client():
    from ttl import voice

    class Res:
        text = " こんにちは \n"

    class Models:
        async def generate_content(self, model, contents):
            assert contents[0].inline_data.mime_type == "audio/webm"
            return Res()

    class Aio:
        models = Models()

    class Client:
        aio = Aio()

    data = "data:audio/webm;codecs=opus;base64," + base64.b64encode(b"\x1a\x45\xdf\xa3").decode()
    assert await voice.transcribe(data, "audio/webm;codecs=opus", client=Client()) == "こんにちは"
    with pytest.raises(voice.VoiceError):
        voice.decode("")


# ---------------------------------------------------------------- Gemini の文脈キャッシュ


def test_stable_prefix_is_head_of_system_context(kernel):
    from ttl import context

    char = kernel.registry.get("nanakiba_iroha")
    room = kernel.rooms.get("dm:nanakiba_iroha")
    full = context.build_system_context(char, room, member_names=[], recent=[], model_kind="chat")
    prefix = context.stable_prefix(char)
    assert prefix and full.startswith(prefix) and len(full) > len(prefix)


async def test_gemini_cache_falls_back_when_create_fails(kernel):
    pytest.importorskip("google.genai")
    from ttl.adapters import SessionSpec, gemini

    class Caches:
        async def create(self, model, config):
            raise RuntimeError("too small")

    class Aio:
        caches = Caches()

    class Client:
        aio = Aio()

    spec = SessionSpec(model="gemini-x", system_context="PERSONA\n\n---\n\nSTATE", cache_prefix="PERSONA",
                       cache_key="c:chat", options={"context_cache": True})
    gemini._CACHE_FAILED.clear()
    s = gemini.GeminiSession(Client(), spec)
    config, using_cache = await s._build_config([], assembled=None)
    assert using_cache is False
    assert config.system_instruction == "PERSONA\n\n---\n\nSTATE"  # 全部 system_instruction に戻す
    assert s._use_cache is False  # 次からは前提を発言の頭に付けない
    assert "M202" in kernel.paths.issue_log.read_text(encoding="utf-8")


def _fake_stream_client(seen, *, cache_name="cachedContents/abc"):
    from google.genai import types

    class Cache:
        name = cache_name

    class Caches:
        async def create(self, model, config):
            seen.setdefault("cache_si", []).append(config.system_instruction)
            return Cache()

    class Models:
        async def generate_content_stream(self, *, model, contents, config=None):
            seen.setdefault("contents", []).append(list(contents))
            seen.setdefault("configs", []).append(config)

            async def gen():
                yield types.GenerateContentResponse(
                    candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text="ok")]))])
            return gen()

    class Aio:
        caches = Caches()
        models = Models()

    class Client:
        aio = Aio()

    return Client()


async def test_gemini_cache_used_and_rest_goes_first(kernel):
    pytest.importorskip("google.genai")
    from ttl.adapters import SessionSpec, gemini

    gemini._CACHES.clear()
    gemini._CACHE_FAILED.clear()
    spec = SessionSpec(model="gemini-y", system_context="PERSONA\n\n---\n\nSTATE", cache_prefix="PERSONA",
                       cache_key="c:chat", options={"context_cache": True})
    seen: dict = {}
    s = gemini.GeminiSession(_fake_stream_client(seen), spec)
    _ = [d async for d in s.send("hi", [])]
    assert seen["cache_si"] == ["PERSONA"] and seen["configs"][0].cached_content == "cachedContents/abc"
    first = seen["contents"][0][0].parts[0].text
    assert first.startswith("【このセッションの前提】\nSTATE") and first.endswith("hi")
    _ = [d async for d in s.send("again", [])]
    assert seen["contents"][1][-1].parts[0].text == "again"  # 前提は最初の1回だけ
    # 別のセッションでも同じキャッシュを使い回す（作り直さない）
    seen.clear()
    s2 = gemini.GeminiSession(_fake_stream_client(seen), spec)
    _ = [d async for d in s2.send("hi", [])]
    assert "cache_si" not in seen and seen["configs"][0].cached_content == "cachedContents/abc"


# ---------------------------------------------------------------- 画面の配線


def test_gui_scripts_and_ids_are_wired():
    """index.html が読む script があり、JS が $("id") で触る要素が index.html にある。TypeScript・ES モジュールは使わない。"""
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src"
    html = (src / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r'<script src="([^"]+)"', html)
    assert {
        "js/panel_screens.js", "js/panel_rooms.js", "js/panel_chars.js",
        "js/panel_persona.js", "js/panel_settings.js", "js/voice.js", "js/preview.js",
    }.issubset(set(scripts))
    ids = set(re.findall(r'id="([^"]+)"', html))
    for name in scripts:
        js = (src / name).read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import|export)\s", js, re.M), name
        for used in re.findall(r'\$\("([\w-]+)"\)', js):
            assert used in ids, f"{name}: #{used}"
    assert not list(src.rglob("*.ts"))


def test_extension_set_over_ws(kernel, paths):
    _ext(paths, "reader", "log_reader", sends_events=["touch"], capabilities=["post_ext_event"])
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            rows = _ws_call(ws, 1, "extension.set", extension_id="reader", enabled=True)["result"]
            assert {r["extension_id"]: r["enabled"] for r in rows}["reader"] is True
    assert kernel.ext.can_send("reader", "touch")
    assert kernel.settings.get("extensions.enabled") == ["reader"]


WEBM = "data:audio/webm;codecs=opus;base64," + base64.b64encode(b"\x1a\x45\xdf\xa3voice").decode()


async def test_voice_goes_straight_to_model(kernel, monkeypatch):
    """🎤 の声は文字にせず、聞けるモデルにそのまま渡す。声だけの発言でも雑談モデルのまま。"""
    from ttl import voice

    async def no_transcribe(*a, **k):
        raise AssertionError("聞けるモデルには文字起こしを挟まない")

    monkeypatch.setattr(voice, "transcribe_bytes", no_transcribe)
    kernel.rooms.create_group("v", "v", ["nanakiba_iroha"], purpose="custom", model="auto")
    mock.SCRIPT.append("聞こえた")
    await kernel.post("v", "", attachments=[{"kind": "audio", "data": WEBM, "seconds": 75.4}])
    await kernel.wait("v")
    session = kernel.adapters.get("mock").sessions[-1]
    assert session.spec.model_kind == "chat"
    assert session.images[-1] == [("audio/webm", b"\x1a\x45\xdf\xa3voice")]
    assert "[🎤 1:15]" in session.received[-1] and "ユーザーの声が付いてる" in session.received[-1]
    first = kernel.rooms.history("v")[0]
    assert first["text"] == "[🎤 1:15]" and first["audio"] == 1


async def test_voice_is_transcribed_only_for_deaf_adapters(kernel, monkeypatch):
    from ttl import voice
    from ttl.adapters import mock as mock_mod

    calls = []

    async def fake(raw, mime, model=None, client=None):
        calls.append(mime)
        return "あしたの天気は？"

    monkeypatch.setattr(voice, "transcribe_bytes", fake)
    monkeypatch.setattr(mock_mod.MockAdapter, "hears_audio", False)
    kernel.rooms.create_group("g2", "g2", ["nanakiba_iroha", "claude"])
    mock.SCRIPT.extend(["a", "b"])
    await kernel.post("g2", "ねえ", attachments=[{"kind": "audio", "data": WEBM, "seconds": 3}])
    await kernel.wait("g2")
    sess = kernel.adapters.get("mock").sessions[-2:]
    assert all(s.images[-1] == [] for s in sess)
    assert all("ユーザーの声（文字にしたもの）：あしたの天気は？" in s.received[-1] for s in sess)
    assert calls == ["audio/webm"]  # 2人いても起こすのは1回


async def test_bad_audio_is_dropped(kernel):
    mock.SCRIPT.append("ok")
    await kernel.post("dm:claude", "これ", attachments=[{"kind": "audio", "data": "data:text/plain;base64,aGk="}])
    await kernel.wait("dm:claude")
    assert kernel.adapters.get("mock").sessions[-1].images[-1] == []


# ---------------------------------------------------------------- キャラのモデル（Chat / Work を API ごと選ぶ）


async def test_char_models_per_kind(kernel):
    kernel.settings.set("adapters.enabled", ["mock", "gemini", "anthropic"])
    res = await kernel.set_char_models("claude", {"adapter": "mock", "model": "m-chat"},
                                       {"adapter": "anthropic", "model": "claude-x"})
    assert res == {"adapter_chat": "mock", "model_chat": "m-chat", "adapter_work": "anthropic", "model_work": "claude-x"}
    prov = json.loads((kernel.paths.characters / "claude" / "character.json").read_text(encoding="utf-8"))["provider"]
    assert (prov["adapter"], prov["model_chat"], prov["adapter_work"], prov["model_work"]) == \
        ("mock", "m-chat", "anthropic", "claude-x")
    c = kernel.registry.get("claude")
    assert (c.adapter_for("chat"), c.model_for("chat")) == ("mock", "m-chat")
    assert (c.adapter_for("work"), c.model_for("work")) == ("anthropic", "claude-x")
    row = next(x for x in kernel.character_list() if x["character_id"] == "claude")
    assert (row["adapter_work"], row["model_work"]) == ("anthropic", "claude-x")
    # work を省くと Chat と同じ（adapter_work / model_work は消える）
    await kernel.set_char_models("claude", {"adapter": "mock", "model": "m2"}, None)
    prov = json.loads((kernel.paths.characters / "claude" / "character.json").read_text(encoding="utf-8"))["provider"]
    assert "model_work" not in prov and "adapter_work" not in prov
    assert (c.adapter_for("work"), c.model_for("work")) == ("mock", "m2")
    # 話すと Chat のアダプタ・モデルで開く
    mock.SCRIPT.append("やあ")
    await kernel.post("dm:claude", "こんにちは")
    await kernel.wait("dm:claude")
    assert any(k[1] == "claude" for k in kernel.sessions)
    for chat, work in (({"adapter": "openai", "model": "x"}, None), ({"adapter": "mock", "model": "bad id"}, None),
                       ({"adapter": "mock", "model": "ok"}, {"adapter": "nope", "model": "y"})):
        with pytest.raises(ValueError):
            await kernel.set_char_models("claude", chat, work)
    with pytest.raises(ValueError):
        await kernel.set_char_models("../x", {"adapter": "mock", "model": "m"})


def test_models_list_uses_fetchers_and_reports_failures():
    from ttl import models

    models.clear_cache()
    calls = []

    def ok():
        calls.append(1)
        return ["gemini-3.5-flash", "gemini-4-carbon", "gemini-3.5-flash"]

    def bad():
        raise RuntimeError("ANTHROPIC_API_KEY_not_set")

    f = {"gemini": ok, "anthropic": bad}
    res = models.list_models(["gemini", "anthropic", "mock"], fetchers=f)
    assert res["gemini"] == {"models": ["gemini-4-carbon", "gemini-3.5-flash"], "error": None}
    assert res["anthropic"]["models"] == [] and "KEY" in res["anthropic"]["error"]
    assert "mock" not in res
    models.list_models(["gemini"], fetchers=f)
    assert len(calls) == 1  # 覚えている
    models.list_models(["gemini"], fetchers=f, refresh=True)
    assert len(calls) == 2
    models.clear_cache()


def test_char_models_command(kernel):
    kernel.settings.set("adapters.enabled", ["mock", "gemini", "anthropic"])
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            res = _ws_call(ws, 1, "character.models", character_id="claude",
                           chat={"adapter": "anthropic", "model": "claude-a"}, work={"adapter": "gemini", "model": "g-w"})
            assert res["result"]["adapter_work"] == "gemini"
            assert not _ws_call(ws, 2, "character.models", character_id="claude", chat={"adapter": "x", "model": "m"})["ok"]
