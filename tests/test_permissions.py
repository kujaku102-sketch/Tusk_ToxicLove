"""許可の白リスト（プログラム・サイト・フォルダ）・開発者モード・ワークスペースの外（permissions.py）。"""

import asyncio
import sys

from ttl import permissions
from ttl.adapters import ToolCall, mock
from ttl.browser import BrowserHub
from ttl.tools import Toolbox, ToolContext

from test_browser import BUTTON, FakeHost


class _Char:
    character_id = "iroha"
    display_name = "虹牙 いろは"


def _box(ws, **kw):
    return Toolbox(ToolContext(character=_Char(), room_id="dm:iroha", workspace=ws, **kw))


async def _call(box, name, **args):
    return await box.run(ToolCall("c1", name, args))


def _asker(answer, log):
    async def ask(p):
        log.append(p)
        return answer
    return ask


# ---------------------------------------------------------------------- 小道具

def test_program_site_folder_helpers(tmp_path):
    assert permissions.program_of("npm test") == "npm"
    assert permissions.program_of(r'"C:\Program Files\nodejs\npm.cmd" run build') == "npm"
    assert permissions.program_of("git status && rm -rf x") is None  # つなぎ入りは出さない
    assert permissions.program_of("powershell -c ls") is None  # シェルは丸ごと許さない
    assert permissions.program_of("python -c 1") is None
    assert permissions.site_of("https://www.Example.com/a?b") == "example.com"
    assert permissions.site_of("file:///etc") is None
    assert permissions.site_allowed("https://sub.example.com/x", ["example.com"])
    assert not permissions.site_allowed("https://badexample.com/", ["example.com"])
    f = tmp_path / "a" / "b.txt"
    assert permissions.folder_of(f) == tmp_path / "a"
    assert permissions.inside(f, [tmp_path]) == tmp_path.resolve()


def test_add_dedupes(tmp_path):
    from ttl.settings import Settings

    s = Settings(tmp_path / "settings.json")
    assert permissions.add(s, "site", "example.com")
    assert not permissions.add(s, "site", "EXAMPLE.com")
    assert not permissions.add(s, "nope", "x")
    assert s.get("browser.allow_sites") == ["example.com"]


# ---------------------------------------------------------------------- ワークスペースの外

async def test_outside_asks_then_allows_folder_for_the_turn(tmp_path):
    ws, out = tmp_path / "ws", tmp_path / "other"
    ws.mkdir()
    out.mkdir()
    (out / "a.txt").write_text("A", encoding="utf-8")
    (out / "b.txt").write_text("B", encoding="utf-8")
    log = []
    box = _box(ws, request_approval=_asker(True, log))
    r = await _call(box, "read_artifact", path=str(out / "a.txt"))
    assert not r.is_error and "A" in r.content
    p = log[0]
    assert p["tool"] == "outside_path" and p["op"] == "read" and p["always"] == {"kind": "folder", "value": str(out)}
    r = await _call(box, "read_artifact", path="../other/b.txt")  # 同じ発言の間は聞かない
    assert not r.is_error and len(log) == 1


async def test_outside_declined_or_no_asker_is_f042(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "x.txt").write_text("x", encoding="utf-8")
    r = await _call(_box(ws), "read_artifact", path="../x.txt")
    assert r.is_error and "F042" in r.content
    log = []
    r = await _call(_box(ws, request_approval=_asker(False, log)), "write_artifact", path="../x.txt", content="y")
    assert r.is_error and "F042" in r.content and log[0]["op"] == "write"
    assert (tmp_path / "x.txt").read_text(encoding="utf-8") == "x"


async def test_allow_dirs_and_developer_mode_skip_asking(tmp_path):
    ws, out = tmp_path / "ws", tmp_path / "other"
    ws.mkdir()
    out.mkdir()
    log = []
    r = await _call(_box(ws, allow_dirs=[str(out)], request_approval=_asker(False, log)),
                    "write_artifact", path=str(out / "n.txt"), content="n")
    assert not r.is_error and not log and (out / "n.txt").read_text(encoding="utf-8") == "n"
    r = await _call(_box(ws, developer_mode=True, request_approval=_asker(False, log)),
                    "read_artifact", path=str(out / "n.txt"))
    assert not r.is_error and not log


async def test_secret_outside_is_never_asked(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "id_rsa").write_text("k", encoding="utf-8")
    log = []
    for dev in (False, True):
        r = await _call(_box(ws, developer_mode=dev, request_approval=_asker(True, log)),
                        "read_artifact", path=str(tmp_path / ".ssh" / "id_rsa"))
        assert r.is_error and "F700" in r.content
    assert not log


# ---------------------------------------------------------------------- コマンド

async def test_run_cmd_offers_always_for_the_program(tmp_path):
    log = []
    box = _box(tmp_path, request_approval=_asker(False, log))
    await _call(box, "run_cmd", command="npm test")
    assert log[-1]["always"] == {"kind": "program", "value": "npm"}
    await _call(box, "run_cmd", command="echo a > b.txt")
    assert "always" not in log[-1]


async def test_allowlisted_program_still_asks_for_outside_args(tmp_path):
    log = []
    box = _box(tmp_path, run_cmd_allowlist=["cp"], request_approval=_asker(False, log))
    assert await box._cmd_allowed("cp a.txt b.txt", ".")
    assert not await box._cmd_allowed("cp a.txt /etc/x", ".")
    assert log and "always" not in log[-1]


async def test_developer_mode_runs_without_asking(tmp_path):
    log = []
    box = _box(tmp_path, developer_mode=True, request_approval=_asker(False, log))
    assert await box._cmd_allowed(f'"{sys.executable}" -c "print(1)" > o.txt', ".")
    assert not await box._cmd_allowed("cat .env", ".")  # 秘密は開発者モードでも聞く
    assert log and log[-1]["secret"]


# ---------------------------------------------------------------------- ブラウザ

async def test_browser_site_whitelist_and_developer_mode(tmp_path):
    hub = BrowserHub()
    host = FakeHost(hub, {"inspect": BUTTON})
    log = []
    r = await _call(_box(tmp_path, browser=hub, request_approval=_asker(False, log)), "browser_click", n=2)
    assert r.is_error and log[0]["always"] == {"kind": "site", "value": "x.com"}
    r = await _call(_box(tmp_path, browser=hub, browser_allow_sites=["x.com"], request_approval=_asker(False, log)),
                    "browser_click", n=2)
    assert not r.is_error and len(log) == 1 and host.ops()[-1] == "click"
    r = await _call(_box(tmp_path, browser=hub, developer_mode=True, browser_write_policy="deny"), "browser_click", n=2)
    assert not r.is_error


async def test_developer_mode_opens_localhost_but_not_core(tmp_path):
    hub = BrowserHub()
    FakeHost(hub, {"open": {"ok": True, "result": {"title": "dev", "url": "http://localhost:3000/"}}})
    r = await _call(_box(tmp_path, browser=hub), "browser_open", url="http://localhost:3000/")
    assert r.is_error
    box = _box(tmp_path, browser=hub, developer_mode=True, core_port=8765)
    assert not (await _call(box, "browser_open", url="http://localhost:3000/")).is_error
    assert (await _call(box, "browser_open", url="http://127.0.0.1:8765/")).is_error


# ---------------------------------------------------------------------- カーネル（Chat の部屋でも聞く・常に許可で足す）

async def test_chat_room_always_allow_adds_to_settings(kernel, paths):
    kernel.settings.set("tools.run_cmd.policy", "ask")
    asked = []

    def listener(ev, data):
        if ev == "approval.request":
            asked.append(data)
            asyncio.get_running_loop().call_soon(kernel.resolve_approval, data["request_id"], True, True)

    kernel.subscribe(listener)
    cmd = "git --version"
    mock.SCRIPT.extend([{"tool": "run_cmd", "args": {"command": cmd}}, "やったよ"])
    await kernel.post("dm:nanakiba_iroha", "git のバージョン見て")  # 個チャ（Chat モデル）
    await kernel.wait("dm:nanakiba_iroha")
    assert asked and asked[0]["always"]["value"] == "git"
    assert "git" in kernel.settings.get("tools.run_cmd.allowlist")
    mock.SCRIPT.extend([{"tool": "run_cmd", "args": {"command": "git --version"}}, "また"])
    await kernel.post("dm:nanakiba_iroha", "もう一回")
    await kernel.wait("dm:nanakiba_iroha")
    assert len(asked) == 1  # 2回目は聞かない


# ---------------------------------------------------------------------- レビューの直し

async def test_ssh_dir_and_deny_policy_and_bad_urls(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "config").write_text("Host x", encoding="utf-8")
    log = []
    for dev in (False, True):
        r = await _call(_box(ws, developer_mode=dev, request_approval=_asker(True, log)),
                        "read_artifact", path=str(tmp_path / ".ssh" / "config"))
        assert r.is_error and "F700" in r.content
    assert not log
    hub = BrowserHub()
    FakeHost(hub, {"inspect": BUTTON})
    r = await _call(_box(tmp_path, browser=hub, browser_allow_sites=["x.com"], browser_write_policy="deny"),
                    "browser_click", n=2)
    assert r.is_error  # deny は白リストより強い
    box = _box(tmp_path, browser=hub, developer_mode=True)
    assert (await _call(box, "browser_open", url="http://localhost:abc/")).is_error
    assert (await _call(box, "browser_open", url="http://192.168.1.1/")).is_error


async def test_allowlist_matches_normalized_and_source_is_read(tmp_path):
    box = _box(tmp_path, run_cmd_allowlist=["npm"])
    assert box._in_allowlist("/usr/bin/npm test") and box._in_allowlist("npm.cmd run build")
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "s.png").write_bytes(b"x")
    log = []
    await _call(_box(ws, request_approval=_asker(False, log)), "generate_image", prompt="p", source="../s.png")
    assert log[0]["op"] == "read"
