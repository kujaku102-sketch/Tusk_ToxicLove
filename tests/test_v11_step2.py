"""v1.1-2：記憶の GitHub 同期、キャラ追加、web_search / web_fetch / view_image / set_reminder。"""

import io
import json
import subprocess
from datetime import datetime, timedelta

import pytest

from ttl import errors, memsync, web
from ttl.adapters import ToolCall, ToolResult, mock
from ttl.characters import DEFAULT_MODELS, import_character, load_character, scaffold
from ttl.reminders import ReminderStore, looks_like_reminder_request, parse_when
from ttl.tools import ToolContext, Toolbox


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True).stdout


# ---------------------------------------------------------------- 記憶の同期

def test_parse_github():
    assert memsync.parse_github("https://github.com/a/b.git") == ("a", "b")
    assert memsync.parse_github("git@github.com:a/b") == ("a", "b")
    assert memsync.parse_github("/tmp/x.git") is None


def test_check_remote_refuses_public_and_distribution():
    with pytest.raises(errors.TTLError) as e:
        memsync.check_remote("https://github.com/me/mem.git", lambda u: "public")
    assert e.value.code == "F223"
    with pytest.raises(errors.TTLError):
        memsync.check_remote("https://github.com/me/Tusk_ToxicLove.git", lambda u: "private_or_missing")
    assert memsync.check_remote("https://github.com/me/mem.git", lambda u: "private_or_missing") == []
    assert memsync.check_remote("https://github.com/me/mem.git", lambda u: None)  # 確かめられない時は注意だけ


def test_init_and_sync_roundtrip(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    root = tmp_path / "characters"
    (root / "iroha" / "focus_cache" / "sessions").mkdir(parents=True)
    (root / "iroha" / "focus_cache" / "sessions" / "dm.md").write_text("手元メモ", encoding="utf-8")
    (root / "iroha" / "diary.md").write_text("日記1", encoding="utf-8")

    st = memsync.init(root, remote=str(remote), visibility=lambda u: None)
    assert st["is_repo"] and st["upstream"] and st["remote"] == str(remote)
    tracked = git(root, "ls-files")
    assert "iroha/diary.md" in tracked and "sessions" not in tracked  # 手元メモは同期しない

    # 別の PC で育った記憶を、次の同期で取り込む
    other = tmp_path / "other"
    subprocess.run(["git", "clone", str(remote), str(other)], check=True, capture_output=True)
    git(other, "config", "user.email", "o@x"), git(other, "config", "user.name", "o")
    (other / "iroha" / "diary2.md").write_text("別PCの日記", encoding="utf-8")
    git(other, "add", "-A"), git(other, "commit", "-m", "other"), git(other, "push")

    (root / "iroha" / "diary.md").write_text("日記1\n日記追記", encoding="utf-8")
    assert memsync.sync(root, "memory(distill): test") == "pushed"
    assert (root / "iroha" / "diary2.md").exists()
    log = git(remote, "log", "--oneline", "main")
    assert "memory(distill): test" in log and "other" in log


def test_sync_without_repo_is_f222(tmp_path):
    with pytest.raises(errors.TTLError) as e:
        memsync.sync(tmp_path, "x")
    assert e.value.code == "F222"


def test_cli_memory_init(paths, tmp_path, monkeypatch):
    from ttl import cli
    from ttl.settings import Settings

    remote = tmp_path / "r.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    monkeypatch.setattr(memsync, "github_visibility", lambda u: None)
    assert cli.main(["memory", "init", "--remote", str(remote)]) == 0
    assert Settings(paths.settings_file).get("memory.sync") == "github"
    assert cli.main(["memory", "status"]) == 0
    assert cli.main(["memory", "off"]) == 0
    assert Settings(paths.settings_file).get("memory.sync") == "local"


# ---------------------------------------------------------------- キャラ追加

def test_scaffold_fills_models_and_aliases(tmp_path):
    root = scaffold(tmp_path, "mio", "澪", "anthropic", aliases=["みお", " "], first_person="わたし",
                    call_user="先輩")
    char = load_character(root)
    assert char.model_for("chat") == DEFAULT_MODELS["anthropic"][0]
    assert char.model_for("work") == DEFAULT_MODELS["anthropic"][1]
    assert "みお" in char.aliases
    persona = next((root / "00_AGENT").glob("00_PERSONA_*.md")).read_text(encoding="utf-8")
    assert "わたし" in persona and "先輩" in persona
    assert json.loads((root / "focus_cache" / "state.json").read_text(encoding="utf-8"))["active_target_person"] == "先輩"
    with pytest.raises(ValueError):
        scaffold(tmp_path, "x", "x", "openai")


def test_import_character(tmp_path):
    src = scaffold(tmp_path / "kit", "mio", "澪")
    (src / "focus_cache" / "session_scratchpad.md").write_text("旧形式", encoding="utf-8")
    dest = tmp_path / "chars"
    dest.mkdir()
    root = import_character(src, dest, "mio2")
    assert load_character(root).character_id == "mio2"
    assert (root / "focus_cache" / "sessions" / "dm.md").exists()  # 旧レイアウトも直す
    assert (src / "focus_cache" / "session_scratchpad.md").exists()  # 元は触らない
    with pytest.raises(FileExistsError):
        import_character(src, dest, "mio2")
    with pytest.raises(ValueError):
        import_character(tmp_path, dest)


def test_cli_char_new_and_add(paths, tmp_path):
    from ttl import cli
    from ttl.settings import Settings

    assert cli.main(["char", "new", "mio", "--name", "澪", "--alias", "みお", "-y"]) == 0
    assert "mio" in Settings(paths.settings_file).get("characters.enabled")
    kit = scaffold(tmp_path / "kit", "rin", "凛")
    assert cli.main(["char", "add", str(kit)]) == 0
    assert "rin" in Settings(paths.settings_file).get("characters.enabled")


# ---------------------------------------------------------------- web

def fake_resolver(host):
    return {"example.test": ["93.184.216.34"], "evil.test": ["127.0.0.1"], "lan.test": ["192.168.1.5"]}[host]


@pytest.mark.parametrize("url", ["http://127.0.0.1:8765/api/rooms", "http://localhost/", "file:///etc/passwd",
                                 "http://evil.test/", "http://lan.test/", "http://[::1]/", "ftp://example.test/"])
def test_check_url_blocks_local(url):
    with pytest.raises(web.WebError):
        web.check_url(url, fake_resolver)


def test_fetch_html_to_text():
    class Resp(io.BytesIO):
        headers = {"Content-Type": "text/html; charset=utf-8"}

        def geturl(self):
            return "https://example.test/a"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    page = "<html><head><title>見出し</title><script>x()</script></head><body><p>本文&amp;です</p></body></html>"

    class Opener:
        def open(self, req, timeout):
            return Resp(page.encode("utf-8"))

    out = web.fetch("https://example.test/a", resolver=fake_resolver, opener=Opener())
    assert out.startswith("見出し\nhttps://example.test/a")
    assert "本文&です" in out and "x()" not in out


def test_pick_backend(monkeypatch):
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert web.pick_backend("auto") is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert web.pick_backend("auto") == "anthropic"
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    assert web.pick_backend("auto") == "gemini"
    assert web.pick_backend("off") is None


async def test_web_search_without_key_is_tool_error(kernel, monkeypatch):
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    box = kernel_toolbox(kernel)
    r = await box.run(ToolCall("1", "web_search", {"query": "今日の天気"}))
    assert r.is_error and "API キー" in r.content


def kernel_toolbox(kernel, **kw):
    char = kernel.registry.get("nanakiba_iroha")
    return Toolbox(ToolContext(character=char, room_id="dm:nanakiba_iroha", workspace=kernel.paths.workspace,
                               reminders=kernel.reminders, **kw))


def test_specs_include_new_tools(kernel):
    names = {s.name for s in kernel_toolbox(kernel).specs_for("chat")}
    assert {"view_image", "set_reminder"} <= names
    # web は作業モデルだけ（2026-11-19：雑談は書き込み・web を外す）
    assert "web_search" not in names and "web_fetch" not in names
    assert {"web_search", "web_fetch"} <= {s.name for s in kernel_toolbox(kernel).specs_for("work")}
    names = {s.name for s in kernel_toolbox(kernel, web_enabled=False).specs_for("work")}
    assert "web_search" not in names and "web_fetch" not in names


# ---------------------------------------------------------------- view_image

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


async def test_view_image_reaches_model(kernel):
    (kernel.paths.workspace / "a.png").write_bytes(PNG)
    box = kernel_toolbox(kernel)
    r = await box.run(ToolCall("1", "view_image", {"path": "a.png"}))
    assert not r.is_error and r.images == [("image/png", PNG)]
    bad = await box.run(ToolCall("2", "view_image", {"path": "../x.png"}))
    assert bad.is_error and "F042" in bad.content

    mock.SCRIPT.extend([{"tool": "view_image", "args": {"path": "a.png"}}, "見た"])
    await kernel.post("dm:nanakiba_iroha", "この絵見て")
    await kernel.wait("dm:nanakiba_iroha")
    assert kernel.rooms.history("dm:nanakiba_iroha")[-1]["text"] == "見た"


def test_anthropic_tool_result_carries_image():
    from ttl.adapters.anthropic import AnthropicSession

    blocks = AnthropicSession._result_blocks([ToolResult("t1", "view_image", "画像", images=[("image/png", PNG)])])
    content = blocks[0]["content"]
    assert content[0] == {"type": "text", "text": "画像"}
    assert content[1]["type"] == "image" and content[1]["source"]["media_type"] == "image/png"


# ---------------------------------------------------------------- set_reminder

NOW = datetime(2026, 11, 18, 22, 0, 0)


@pytest.mark.parametrize("text,expect", [
    ("30分後", NOW + timedelta(minutes=30)),
    ("+2h", NOW + timedelta(hours=2)),
    ("1時間半後", NOW + timedelta(minutes=90)),
    ("あと10分", NOW + timedelta(minutes=10)),
    ("23:15", NOW.replace(hour=23, minute=15)),
    ("21:00", (NOW + timedelta(days=1)).replace(hour=21, minute=0)),
    ("明日 8:00", (NOW + timedelta(days=1)).replace(hour=8, minute=0)),
    ("明日 午後3時半", (NOW + timedelta(days=1)).replace(hour=15, minute=30)),
    ("2026-11-20 09:30", datetime(2026, 11, 20, 9, 30)),
    ("２３：４５", NOW.replace(hour=23, minute=45)),
])
def test_parse_when(text, expect):
    assert parse_when(text, NOW) == expect


@pytest.mark.parametrize("text", ["", "いつか", "25:00", "0分後"])
def test_parse_when_rejects(text):
    with pytest.raises(ValueError):
        parse_when(text, NOW)


def test_store_pop_due_skips_busy(tmp_path):
    s = ReminderStore(tmp_path / "r.json")
    now = NOW.timestamp()
    a = s.add("iroha", "dm:iroha", NOW + timedelta(minutes=1), "a", now=now)
    s.add("iroha", "room:x", NOW + timedelta(minutes=1), "b", now=now)
    s.add("iroha", "dm:iroha", NOW + timedelta(hours=1), "c", now=now)
    due = s.pop_due(now + 120, busy={"room:x"})
    assert [r.text for r in due] == ["a"]
    assert sorted(r.text for r in s.list()) == ["b", "c"]
    assert not s.cancel(a.reminder_id)
    with pytest.raises(ValueError):
        s.add("iroha", "dm:iroha", NOW - timedelta(minutes=1), "past", now=now)


async def test_reminder_tool_and_fire(kernel):
    mock.SCRIPT.extend([{"tool": "set_reminder", "args": {"at": "30分後", "text": "お風呂"}}, "30分後に言うね"])
    await kernel.post("dm:nanakiba_iroha", "30分後にお風呂って言って")
    await kernel.wait("dm:nanakiba_iroha")
    [r] = kernel.reminders.list()
    assert r.text == "お風呂" and r.room_id == "dm:nanakiba_iroha"

    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))
    mock.SCRIPT.append("お風呂の時間だよ〜")
    assert await kernel.fire_due_reminders(now=r.at + 1) == [r.reminder_id]
    await kernel.wait("dm:nanakiba_iroha")
    hist = kernel.rooms.history("dm:nanakiba_iroha")
    assert hist[-2]["name"] == "リマインダー" and "お風呂" in hist[-2]["text"]
    assert hist[-1]["text"] == "お風呂の時間だよ〜"
    assert any(ev == "reminder.fired" and not d["late"] for ev, d in events)
    assert kernel.reminders.list() == []


@pytest.mark.parametrize("text,expect", [
    ("30分後に「お茶飲め」って言って", True),
    ("1時間後に洗濯物取り込めって言って", True),
    ("明日8時に起こして", True),
    ("+1m で休憩しろってリマインドして", True),
    ("5分経ったら教えて", True),
    ("21:00に声かけてね", True),
    ("3時に会議ってお前が言ってたっけ", False),
    ("今日は3時間寝た", False),
    ("Python 3.14 のリリース日調べて", False),
])
def test_looks_like_reminder_request(text, expect):
    assert looks_like_reminder_request(text) is expect


async def test_reminder_request_forces_set_reminder(kernel):
    """対話モデルが set_reminder を呼ばずに返すのを防ぐ：頼みごとの時だけ force_tool を付ける。"""
    mock.SCRIPT.extend([{"tool": "set_reminder", "args": {"at": "30分後", "text": "お茶"}}, "言うね", "おはよ"])
    await kernel.post("dm:nanakiba_iroha", "30分後にお茶飲めって言って")
    await kernel.wait("dm:nanakiba_iroha")
    await kernel.post("dm:nanakiba_iroha", "おはよ")
    await kernel.wait("dm:nanakiba_iroha")
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session
    assert sess.forced == ["set_reminder", None]


async def test_late_reminder_is_marked(kernel):
    r = kernel.reminders.add("nanakiba_iroha", "dm:nanakiba_iroha", datetime.now() + timedelta(minutes=1), "会議")
    mock.SCRIPT.append("ごめん遅れた")
    await kernel.fire_due_reminders(now=r.at + 3600)
    await kernel.wait("dm:nanakiba_iroha")
    assert "遅れた" in kernel.rooms.history("dm:nanakiba_iroha")[-2]["text"]
    assert "M320" in kernel.paths.issue_log.read_text(encoding="utf-8")
