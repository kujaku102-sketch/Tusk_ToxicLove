"""遊びのスラッシュコマンド（actions.py）・command.list・毒パープルのトーク画面・gui の設定。"""

from starlette.testclient import TestClient

from ttl import actions
from ttl.adapters import mock
from ttl.server import _talk_screen_save, create_app


def _ws_call(ws, i, cmd, **args):
    ws.send_json({"id": i, "cmd": cmd, "args": args})
    while True:
        m = ws.receive_json()
        if m.get("id") == i:
            return m


def test_parse_accepts_names_and_japanese_aliases():
    assert actions.parse("/pat") == ("pat", "")
    assert actions.parse("/撫でる @いろは") == ("pat", "いろは")
    assert actions.parse(" /CLAP ") == ("clap", "")
    assert actions.parse("/8888") == ("clap", "")
    assert actions.parse("/affection 0.5") is None  # 裏コードはここに無い
    assert actions.parse("/work 直して") is None
    assert actions.parse("pat") is None
    assert actions.parse("/") is None


def test_listing_has_no_hidden_commands():
    names = {a["name"] for a in actions.listing()}
    assert {"pat", "poke", "hug", "clap", "heart"} <= names
    assert not names & {"affection", "好感度", "work"}
    assert all(a["text"].startswith("（") for a in actions.listing())


async def test_slash_pat_goes_to_the_character_as_action(kernel):
    mock.SCRIPT.append("えへへ♡")
    task = await kernel.post("dm:nanakiba_iroha", "/pat")
    await task
    hist = kernel.rooms.history("dm:nanakiba_iroha")
    assert hist[0]["kind"] == "action" and hist[0]["text"] == "（頭を撫でられた）"
    assert hist[1]["speaker"] == "nanakiba_iroha"


async def test_slash_action_in_group_targets_the_named_member(kernel):
    kernel.rooms.create_group("dev", "開発", ["nanakiba_iroha", "claude"])
    mock.SCRIPT.append("ぱちぱち")
    task = await kernel.post("dev", "/拍手 claude")
    await task
    hist = kernel.rooms.history("dev")
    assert hist[0]["text"] == "（拍手された）"
    assert [m["speaker"] for m in hist[1:]] == ["claude"]


def test_command_list_and_gui_settings_over_ws(kernel):
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            got = _ws_call(ws, 1, "command.list")["result"]
            assert [a["name"] for a in got] == list(actions.ACTIONS)
            gui = _ws_call(ws, 2, "settings.get", key="gui")["result"]
            assert gui == {"theme": None, "danmaku": True, "portrait": True, "fx": {"crt": True, "tint": True, "bubbles": True},
                           "syntax": {"preset": None, "colors": {}}}
            _ws_call(ws, 3, "settings.set", key="gui.fx.crt", value=False)
            assert kernel.settings.get("gui.fx") == {"crt": False, "tint": True, "bubbles": True}


def test_toxic_talk_screens_ship_and_pass_the_save_check(kernel, paths):
    for name in ("poison", "swamp", "dream"):
        p = paths.talk_screens / f"{name}.css"
        css = p.read_text(encoding="utf-8")
        assert "--ttl-skin: toxic;" in css and "--fx-title:" in css
        # 設定 → トーク画面 で保存し直しても断られない（CSS 変数だけ）
        assert _talk_screen_save(kernel, name, css)["name"] == name
