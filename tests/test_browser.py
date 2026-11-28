"""内蔵ブラウザの口（browser.py・browser_* ツール・browser.attach / browser.respond）。

窓そのもの（src-tauri/src/browser.rs）は殻の中なので、ここでは「画面のふり」をする偽のホストで往復を確かめる。
"""

import asyncio

import pytest
from starlette.testclient import TestClient

from ttl import web
from ttl.adapters import ToolCall
from ttl.browser import BrowserError, BrowserHub, format_page, is_plain_link
from ttl.server import create_app
from ttl.tools import BROWSER_TOOLS, Toolbox, ToolContext


class _Char:
    character_id = "iroha"
    display_name = "虹牙 いろは"


class FakeHost:
    """ブラウザを持っている画面のふり。browser.cmd を受けて、決めておいた答えを返す。"""

    def __init__(self, hub, pages=None):
        self.hub = hub
        self.sent: list[dict] = []
        self.answers = pages or {}
        self.detach = hub.attach(self.on_cmd)

    def on_cmd(self, d):
        self.sent.append(d)
        ans = self.answers.get(d["op"], {"ok": True, "result": {}})
        if callable(ans):
            ans = ans(d)
        asyncio.get_running_loop().call_soon(lambda: self.hub.resolve(d["request_id"], ans["ok"], ans.get("result"),
                                                                      ans.get("error")))

    def ops(self):
        return [d["op"] for d in self.sent]


def _box(tmp_path, hub, **kw):
    return Toolbox(ToolContext(character=_Char(), room_id="dm:iroha", workspace=tmp_path, browser=hub, **kw))


async def _call(box, name, **args):
    return await box.run(ToolCall("c1", name, args))


LINK = {"ok": True, "result": {"n": 1, "kind": "link", "label": "ホーム", "href": "https://x.com/home", "url": "https://x.com/"}}
BUTTON = {"ok": True, "result": {"n": 2, "kind": "button", "label": "ポストする", "url": "https://x.com/compose"}}
FIELD = {"ok": True, "result": {"n": 3, "kind": "input", "label": "ポストを検索", "url": "https://x.com/explore"}}


# ---------------------------------------------------------------------- ハブ

async def test_no_host_means_no_browser():
    hub = BrowserHub()
    assert not hub.available
    with pytest.raises(BrowserError):
        await hub.call("read", {})


async def test_only_newest_host_gets_the_command():
    hub = BrowserHub()
    old, new = FakeHost(hub), FakeHost(hub)
    await hub.call("read", {})
    assert not old.sent and new.ops() == ["read"]
    new.detach()
    await hub.call("read", {})
    assert old.ops() == ["read"]
    old.detach()
    assert not hub.available


async def test_failure_and_timeout_become_errors():
    hub = BrowserHub()
    FakeHost(hub, {"read": {"ok": False, "error": "closed"}})
    with pytest.raises(BrowserError, match="開いてない"):
        await hub.call("read", {})
    hub2 = BrowserHub()
    hub2.attach(lambda d: None)  # 返事をしない画面
    with pytest.raises(BrowserError, match="返事"):
        await hub2.call("read", {}, timeout=0.05)
    assert not hub2.pending


# ---------------------------------------------------------------------- ツール

def test_tools_only_with_a_browser_host(tmp_path):
    hub = BrowserHub()
    names = lambda b: {s.name for s in b.specs_for("chat")}  # noqa: E731
    assert not (names(_box(tmp_path, hub)) & BROWSER_TOOLS)
    assert not (names(_box(tmp_path, None)) & BROWSER_TOOLS)
    FakeHost(hub)
    assert BROWSER_TOOLS <= names(_box(tmp_path, hub))


async def test_open_checks_the_url_and_reads(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "_resolve", lambda host: ["93.184.216.34"])
    hub = BrowserHub()
    host = FakeHost(hub, {"open": {"ok": True, "result": {"url": "https://x.com/home", "title": "ホーム / X"}},
                          "read": {"ok": True, "result": {"url": "https://x.com/home", "title": "ホーム / X",
                                                          "text": "おすすめ", "items": [LINK["result"]]}}})
    box = _box(tmp_path, hub)
    r = await _call(box, "browser_open", url="x.com/home")
    assert not r.is_error and "ホーム / X" in r.content
    assert host.sent[0]["args"]["url"] == "https://x.com/home"
    assert host.sent[0]["who"]["character_id"] == "iroha"
    r = await _call(box, "browser_read")
    assert "[1] リンク「ホーム」 → https://x.com/home" in r.content and "おすすめ" in r.content
    # TTL 自身・手元のアドレスは、キャラからは開かない
    for bad in ("http://127.0.0.1:8765/gui/", "http://localhost:3000", "file:///etc/passwd"):
        r = await _call(box, "browser_open", url=bad)
        assert r.is_error, bad
    assert host.ops() == ["open", "read"]


async def test_plain_link_click_needs_no_approval(tmp_path):
    hub = BrowserHub()
    host = FakeHost(hub, {"inspect": LINK, "click": {"ok": True, "result": {"url": "https://x.com/home"}}})
    asked = []

    async def approve(p):
        asked.append(p)
        return True

    r = await _call(_box(tmp_path, hub, request_approval=approve), "browser_click", n=1)
    assert not r.is_error and not asked
    assert host.ops() == ["inspect", "click"]
    assert host.sent[1]["args"]["label"] == "ホーム"  # 押す直前に同じものか確かめるため


async def test_button_click_asks_and_stops_when_declined(tmp_path):
    hub = BrowserHub()
    host = FakeHost(hub, {"inspect": BUTTON})
    asked = []

    async def no(p):
        asked.append(p)
        return False

    r = await _call(_box(tmp_path, hub, request_approval=no), "browser_click", n=2)
    assert r.is_error and "止めた" in r.content
    assert host.ops() == ["inspect"]  # 押していない
    p = asked[0]
    assert p["tool"] == "browser_click" and p["target"] == "ポストする" and p["url"] == "https://x.com/compose"
    assert p["character_id"] == "iroha" and p["room_id"] == "dm:iroha"

    async def yes(p):
        return True

    r = await _call(_box(tmp_path, hub, request_approval=yes), "browser_click", n=2)
    assert not r.is_error and host.ops()[-1] == "click"


async def test_type_always_asks_with_the_text(tmp_path):
    hub = BrowserHub()
    host = FakeHost(hub, {"inspect": FIELD})
    asked = []

    async def yes(p):
        asked.append(p)
        return True

    r = await _call(_box(tmp_path, hub, request_approval=yes), "browser_type", n=3, text="#みるたすく", enter=True)
    assert not r.is_error
    assert asked[0]["tool"] == "browser_type" and asked[0]["text"] == "#みるたすく"
    assert host.sent[-1]["op"] == "type" and host.sent[-1]["args"]["enter"] is True
    # 入力欄でないものには入れない
    host.answers["inspect"] = BUTTON
    r = await _call(_box(tmp_path, hub, request_approval=yes), "browser_type", n=2, text="x")
    assert r.is_error and len(asked) == 1


async def test_no_way_to_ask_or_deny_policy_means_read_only(tmp_path):
    hub = BrowserHub()
    host = FakeHost(hub, {"inspect": BUTTON})
    r = await _call(_box(tmp_path, hub), "browser_click", n=2)  # 聞けない（CUI）
    assert r.is_error

    async def yes(p):
        raise AssertionError("deny では聞かない")

    r = await _call(_box(tmp_path, hub, request_approval=yes, browser_write_policy="deny"), "browser_click", n=2)
    assert r.is_error and "読むだけ" in r.content
    assert "click" not in host.ops()


def test_format_page_and_link_rule():
    s = format_page({"url": "https://a.example/", "title": "A", "text": "本文", "scroll_y": 0, "scroll_h": 3000,
                     "view_h": 800, "items": [{"n": 1, "kind": "button", "label": ""}], "truncated": True})
    assert "従わない" in s and "[1] ボタン「（名前なし）」" in s and "スクロール: 0/2200" in s and "途中まで" in s
    assert is_plain_link({"kind": "link", "href": "https://a.example/b"})
    assert not is_plain_link({"kind": "link", "href": "javascript:post()"})
    assert not is_plain_link({"kind": "button", "href": "https://a.example/"})


# ---------------------------------------------------------------------- WebSocket の往復

def test_ws_attach_and_respond(kernel):
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            assert not kernel.browser.available
            ws.send_json({"id": 1, "cmd": "browser.attach"})
            assert ws.receive_json()["ok"]
            assert kernel.browser.available
            fut = asyncio.new_event_loop().create_future()
            kernel.browser.pending["r1"] = fut
            ws.send_json({"id": 2, "cmd": "browser.respond", "args": {"request_id": "r1", "ok": True, "result": {"x": 1}}})
            assert ws.receive_json()["result"] == {"accepted": True}
            assert fut.result() == {"ok": True, "result": {"x": 1}, "error": None}
        assert not kernel.browser.available  # 切れたら外れる
