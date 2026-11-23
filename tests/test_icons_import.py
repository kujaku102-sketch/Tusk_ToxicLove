"""アイコンの差し替えと、外からフォルダごと取り込む口。"""

import base64
import json

import pytest
from starlette.testclient import TestClient

from ttl import bundles
from ttl.cli import main as cli_main
from ttl.server import create_app

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()
SVG = '<svg viewBox="0 0 24 24"><path d="M4 4h16v16H4z"/></svg>'


def _call(ws, mid, cmd, **args):
    ws.send_json({"id": mid, "cmd": cmd, "args": args})
    while True:
        msg = ws.receive_json()
        if msg.get("id") == mid:
            return msg


def _files(root, prefix=""):
    return [{"path": prefix + str(p.relative_to(root)).replace("\\", "/"),
             "data": base64.b64encode(p.read_bytes()).decode()} for p in sorted(root.rglob("*")) if p.is_file()]


def test_char_and_room_icons_set_serve_and_clear(kernel, paths):
    kernel.rooms.create_group("dev", "開発", ["claude"])
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            assert _call(ws, 1, "icon.set", character_id="claude", data=PNG_URL)["result"]["icon"] == "icon.png"
            assert _call(ws, 2, "icon.set", room_id="dev", data=PNG_URL)["result"]["icon"] == "dev.png"
            # 個チャを指してもキャラのアイコンになる
            assert _call(ws, 3, "icon.set", room_id="dm:nanakiba_iroha", data=PNG_URL)["result"]["icon"] == "icon.png"
            chars = {c["character_id"]: c for c in _call(ws, 4, "character.list")["result"]}
            rooms = {r["room_id"]: r for r in _call(ws, 5, "room.list")["result"]}
            bad = _call(ws, 6, "icon.set", character_id="claude", data="data:text/html;base64,PGI+")
        assert chars["claude"]["icon_v"] and rooms["dev"]["icon_v"] and rooms["dm:claude"]["icon_v"]
        assert "error" in bad
        r = client.get("/api/icons/char/claude")
        assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
        assert client.get("/api/icons/room/dev").content == PNG
        assert client.get("/api/icons/char/..%2Fsettings").status_code == 404
        assert json.loads((paths.characters / "claude" / "character.json").read_text("utf-8"))["icon"] == "icon.png"

        with client.websocket_connect("/ws") as ws:
            assert _call(ws, 7, "icon.set", character_id="claude", data=None)["result"]["icon"] is None
        assert client.get("/api/icons/char/claude").status_code == 404
        assert not (paths.characters / "claude" / "icon.png").exists()


def test_icon_dropped_into_char_folder_is_picked_up(kernel, paths):
    """後から絵を置くだけでも効く（character.json を書かなくていい）。"""
    (paths.characters / "claude" / "icon.webp").write_bytes(b"RIFF....WEBP")
    chars = {c["character_id"]: c for c in kernel.character_list()}
    assert chars["claude"]["icon_v"]
    assert chars["nanakiba_iroha"]["icon_v"]  # いろはは顔を同梱している


async def test_room_icon_removed_with_room(kernel, paths):
    kernel.rooms.create_group("dev", "開発", ["claude"])
    from ttl.server import _icon_set

    _icon_set(kernel, {"room_id": "dev", "data": PNG_URL})
    assert (paths.rooms / "icons" / "dev.png").is_file()
    await kernel.delete_room("dev")
    assert not (paths.rooms / "icons" / "dev.png").exists()


def test_ui_icons_override_and_reject_scripts(kernel, paths):
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            assert _call(ws, 1, "ui_icons.save", name="send", svg=SVG)["result"]["ok"]
            for bad in ('<svg onload="x()"><path d="M0 0"/></svg>', "<svg><script>x()</script></svg>",
                        '<svg><use href="http://evil/x.svg#a"/></svg>', "no svg"):
                assert "error" in _call(ws, 2, "ui_icons.save", name="gear", svg=bad)
            assert "error" in _call(ws, 3, "ui_icons.save", name="../x", svg=SVG)
            assert _call(ws, 4, "ui_icons.list")["result"] == {"send": SVG}
            _call(ws, 5, "ui_icons.save", name="send", svg=None)
            assert _call(ws, 6, "ui_icons.list")["result"] == {}


def _char_folder(root, cid="hiro"):
    src = root / "kit" / cid
    (src / "00_AGENT").mkdir(parents=True)
    for d in ("focus_cache", "10_SOURCE", "20_INTERPRETATION", "long_term_memory"):
        (src / d).mkdir()  # 空のフォルダは画面からは届かない（取り込み側で足す）
    (src / "00_AGENT" / "00_PERSONA_main.md").write_text("# ひろ", encoding="utf-8")
    meta = {"character_id": cid, "display_name": "ひろ", "provider": {"adapter": "mock"}}
    (src / "character.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    (src / "icon.png").write_bytes(PNG)
    return src


def test_detect_kinds(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "character.json").write_text("{}")
    assert bundles.detect(tmp_path)[0] == "character"  # 中がフォルダ1つならその中を見る
    css = tmp_path / "css"
    css.mkdir()
    (css / "night.css").write_text(":root{}")
    assert bundles.detect(css)[0] == "talk_screens"
    svg = tmp_path / "svg"
    svg.mkdir()
    (svg / "send.svg").write_text(SVG)
    assert bundles.detect(svg)[0] == "ui_icons"
    empty = tmp_path / "empty"
    (empty / "x").mkdir(parents=True)
    (empty / "x" / "readme.txt").write_text("?")
    with pytest.raises(ValueError):
        bundles.detect(empty)


def test_bundle_import_upload_character_extension_screens_icons(kernel, paths, tmp_path):
    from ttl import characters as chars_mod

    if chars_mod.validate(_char_folder(tmp_path)):
        pytest.skip("キャラフォルダの必須物が増えた")
    ext = tmp_path / "kit" / "reader"
    ext.mkdir()
    (ext / "extension.json").write_text(json.dumps({"extension_id": "reader", "kind": "log_reader"}))
    screens = tmp_path / "screens"
    screens.mkdir()
    (screens / "night.css").write_text(":root{--bg:#000}")
    icons = tmp_path / "icons"
    icons.mkdir()
    (icons / "Send.svg").write_text(SVG)
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            got = _call(ws, 1, "bundle.import", files=_files(tmp_path / "kit" / "hiro", "hiro/"))["result"]["added"]
            assert got == [{"kind": "character", "id": "hiro"}]
            assert "hiro" in kernel.settings.get("characters.enabled")
            assert {c["character_id"]: c for c in kernel.character_list()}["hiro"]["icon_v"]
            got = _call(ws, 2, "bundle.import", files=_files(ext, "reader/"))["result"]["added"]
            assert got == [{"kind": "extension", "id": "reader"}]
            assert "reader" not in kernel.settings.get("extensions.enabled", [])  # 拡張は勝手に有効にしない
            assert _call(ws, 3, "bundle.import", files=_files(screens))["result"]["added"] == [
                {"kind": "talk_screen", "id": "night"}]
            assert _call(ws, 4, "bundle.import", files=_files(icons))["result"]["added"] == [
                {"kind": "ui_icon", "id": "send"}]
            # 同じキャラをもう一度は断る・パスの抜け道は断る
            dup = _call(ws, 5, "bundle.import", files=_files(tmp_path / "kit" / "hiro", "hiro/"))["result"]
            assert dup["added"] == [] and not dup["check"]["ok"]
            assert any("もういる" in (i["why"] or "") for i in dup["check"]["items"])
            assert "error" in _call(ws, 6, "bundle.import", files=[{"path": "../x/character.json", "data": "e30="}])
            assert "error" in _call(ws, 7, "bundle.import", files=[{"path": "/etc/character.json", "data": "e30="}])
    assert (paths.talk_screens / "night.css").is_file()
    assert (paths.ui_icons / "send.svg").is_file()


def test_cli_import_and_icon(kernel, paths, tmp_path, capsys):
    from ttl import characters as chars_mod

    src = _char_folder(tmp_path, "mio")
    if chars_mod.validate(src):
        pytest.skip("キャラフォルダの必須物が増えた")
    assert cli_main(["import", str(src.parent)]) == 0
    assert "character" in capsys.readouterr().out
    img = tmp_path / "face.png"
    img.write_bytes(PNG)
    assert cli_main(["icon", "set", "claude", str(img)]) == 0
    assert (paths.characters / "claude" / "icon.png").read_bytes() == PNG
    assert cli_main(["icon", "rm", "claude"]) == 0
    assert not (paths.characters / "claude" / "icon.png").exists()


def test_untouched_old_vanilla_is_replaced_but_edits_are_kept(paths):
    import subprocess
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    old = subprocess.run(["git", "show", "d9825dd:talk_screens/vanilla.css"], cwd=repo, capture_output=True).stdout
    if not old:
        pytest.skip("git の履歴が無い")
    dst = paths.talk_screens / "vanilla.css"
    dst.write_bytes(old)
    paths.ensure()
    assert dst.read_bytes() == (repo / "talk_screens" / "vanilla.css").read_bytes()
    dst.write_text(":root{--talk-accent:#123456}", encoding="utf-8")
    paths.ensure()
    assert "#123456" in dst.read_text(encoding="utf-8")


def test_check_lists_what_is_missing(kernel, paths, tmp_path):
    """足りない物は例外でなく check で返し、何も入れない。"""
    src = tmp_path / "bad" / "mio"
    src.mkdir(parents=True)
    (src / "character.json").write_text(json.dumps({"character_id": "mio"}), encoding="utf-8")
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            res = _call(ws, 1, "bundle.import", files=_files(src, "mio/"))["result"]
    assert res["added"] == []
    bad = {i["path"] for i in res["check"]["items"] if not i["ok"] and not i["optional"]}
    assert bad == {"character.json › display_name", "character.json › provider.adapter", "00_AGENT/00_PERSONA_*.md"}
    assert not (paths.characters / "mio").exists()
    # 何か分からないフォルダは形の一覧を返す
    junk = tmp_path / "junk"
    junk.mkdir()
    (junk / "a.txt").write_text("?")
    (junk / "b.txt").write_text("?")
    check = bundles.check_folder(junk)
    assert check["kind"] is None and set(check["formats"]) == set(bundles.KIT_KINDS)


@pytest.mark.parametrize("kind", ["character", "extension", "talk_screens", "ui_icons"])
def test_kit_has_readme_and_imports_as_is(kernel, paths, tmp_path, kind):
    """雛形は説明書つきで、そのまま落としても取り込める。"""
    import io
    import zipfile

    name, data = bundles.build_kit(kernel, kind, {"gear": SVG})
    z = zipfile.ZipFile(io.BytesIO(data))
    names = z.namelist()
    assert any(n.endswith("README.md") for n in names)
    if kind == "character":
        assert any(n.endswith("INSTRUCTIONS.md") for n in names)
        assert any(n.endswith("GUIDE_v4ゼロから構築工程.md") for n in names)
        assert any("00_PERSONA_01_" in n and "_AGENT_v4.md" in n for n in names)
        assert any("00_PERSONA_02_感情ステート＆スタイル制御仕様書.md" in n for n in names)
        assert any("10_SOURCE/01_ストーリー・背景_TEMPLATE.md" in n for n in names)
    z.extractall(tmp_path)
    top = tmp_path / name[:-4]
    check = bundles.check_folder(top, paths.characters, paths.extensions)
    assert check["ok"], check
    added = bundles.import_folder(kernel, top)
    assert added and {a["kind"] for a in added} <= {"character", "extension", "talk_screen", "ui_icon"}


def test_cli_kit_writes_folder(paths, tmp_path, capsys):
    assert cli_main(["kit", "character", str(tmp_path)]) == 0
    assert (tmp_path / "ttl_character_kit" / "new_char" / "character.json").is_file()
    assert (tmp_path / "ttl_character_kit" / "README.md").is_file()
    assert cli_main(["kit", "character", str(tmp_path)]) == 1  # 上書きしない
