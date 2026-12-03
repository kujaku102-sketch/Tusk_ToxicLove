"""Persona Studio（安全編集・即反映・診断・バックアップ復元）と専用ペルソナ同期の総合テスト。"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest

from ttl import characters as chars_mod
from ttl import errors, memgit, memtargets, persona_ops, secret_guard, server
from ttl.adapters import mock
from ttl.kernel import Kernel
from ttl.memtargets import GhError
from ttl.settings import Settings


class FakeGitHub:
    """gh api の最小モック（配布リポ pull / private 双方向テスト用）。"""

    def __init__(self, private: bool = True, files: dict[str, bytes] | None = None):
        self.private = private
        self.trees: dict[str, dict[str, bytes]] = {}
        self.commits: dict[str, dict[str, str | None]] = {}
        self.head = self._commit(dict(files or {"README.md": b"# repo\n"}), None)
        self.calls: list[tuple[str, str]] = []

    def _tree(self, files: dict[str, bytes]) -> str:
        sha = hashlib.sha1(json.dumps(sorted((k, v.hex()) for k, v in files.items())).encode()).hexdigest()
        self.trees[sha] = dict(files)
        return sha

    def _commit(self, files: dict[str, bytes], parent: str | None) -> str:
        t = self._tree(files)
        sha = hashlib.sha1(f"{t}{parent}{len(self.commits)}".encode()).hexdigest()
        self.commits[sha] = {"tree": t, "parent": parent}
        return sha

    def files(self) -> dict[str, bytes]:
        return dict(self.trees[self.commits[self.head]["tree"]])

    def __call__(self, endpoint: str, *, method: str = "GET", body=None):
        self.calls.append((method, endpoint))
        ep = endpoint.split("?")[0]
        parts = ep.split("/")
        if len(parts) == 3 and method == "GET":
            return {"private": self.private}
        tail = "/".join(parts[3:])
        if tail.startswith("git/ref/heads/") and method == "GET":
            return {"object": {"sha": self.head}}
        if tail.startswith("git/trees/") and method == "GET":
            files = self.trees[self.commits[parts[-1]]["tree"]]
            return {"tree": [{"path": p, "type": "blob", "sha": memtargets.blob_sha(b)} for p, b in files.items()]}
        if tail.startswith("git/blobs/"):
            for files in self.trees.values():
                for b in files.values():
                    if memtargets.blob_sha(b) == parts[-1]:
                        return {"content": base64.b64encode(b).decode()}
            raise GhError(404, "no blob")
        if tail.startswith("git/commits/") and method == "GET":
            return {"tree": {"sha": self.commits[parts[-1]]["tree"]}}
        if tail == "git/trees" and method == "POST":
            files = dict(self.trees[body["base_tree"]])
            for e in body["tree"]:
                files[e["path"]] = e["content"].encode("utf-8")
            return {"sha": self._tree(files)}
        if tail == "git/commits" and method == "POST":
            sha = hashlib.sha1(f"{body['tree']}{body['parents']}{len(self.commits)}".encode()).hexdigest()
            self.commits[sha] = {"tree": body["tree"], "parent": body["parents"][0]}
            return {"sha": sha}
        if tail.startswith("git/refs/heads/") and method == "PATCH":
            self.head = body["sha"]
            return {}
        raise AssertionError(f"unexpected {method} {endpoint}")


def _make_kernel(paths, enabled_modules: list[str] | None = None, ids: list[str] | None = None) -> Kernel:
    s = Settings(paths.settings_file)
    s.set("adapters.enabled", ["mock", "gemini", "anthropic"])
    if enabled_modules is not None:
        s.set("modules.enabled", list(enabled_modules))
    target_ids = ids or ["nanakiba_iroha", "domeki_kabane"]
    s.set("characters.enabled", list(target_ids))
    chars_mod.install_templates(paths.templates, paths.characters, ids=target_ids)
    for cid in target_ids:
        f = paths.characters / cid / "character.json"
        if f.is_file():
            meta = json.loads(f.read_text(encoding="utf-8"))
            meta["provider"]["adapter"] = "mock"
            f.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    mock.SCRIPT.clear()
    mock.DELAY = 0.0
    return Kernel(paths, s)


# ---------------------------------------------------------------- 1. ホワイトリスト・境界・検証


async def test_persona_whitelist_blocks_memory_state_and_traversal(paths):
    """記憶・state.json・セッション・親ディレクトリは読み書き削除すべて拒否される。"""
    k = _make_kernel(paths)
    forbidden = [
        "long_term_memory/diary_log.md",
        "focus_cache/state.json",
        "focus_cache/sessions/dm.md",
        "../settings.json",
        ".git/config",
        "00_AGENT/script.py",
    ]
    for rel in forbidden:
        with pytest.raises(ValueError, match="path_not_in_persona_scope"):
            await server.dispatch(k, "persona.read", {"character_id": "nanakiba_iroha", "path": rel})
        with pytest.raises(ValueError, match="path_not_in_persona_scope"):
            await server.dispatch(k, "persona.write", {"character_id": "nanakiba_iroha", "path": rel, "text": "x"})
        with pytest.raises(ValueError, match="path_not_in_persona_scope"):
            await server.dispatch(k, "persona.delete", {"character_id": "nanakiba_iroha", "path": rel})

    # AI ツール用の secret_guard は緩まっていないことも確認
    secret_guard.protect(paths.user_data)
    assert secret_guard.protected_hit(paths.characters / "nanakiba_iroha" / "character.json") is not None


async def test_persona_write_validation_and_required_delete_guard(paths):
    """壊れた character.json は保存前拒否、必須ファイル削除も拒否、追加ファイル削除はバックアップ付きで成功。"""
    k = _make_kernel(paths)
    cid = "nanakiba_iroha"
    cjson = paths.characters / cid / "character.json"
    orig_json = cjson.read_text(encoding="utf-8")

    # 壊れた JSON
    with pytest.raises(ValueError, match="JSON"):
        await server.dispatch(k, "persona.write", {"character_id": cid, "path": "character.json", "text": "{broken"})
    # display_name 欠落
    bad_meta = json.loads(orig_json)
    bad_meta["display_name"] = ""
    with pytest.raises(ValueError, match="display_name"):
        await server.dispatch(
            k, "persona.write", {"character_id": cid, "path": "character.json", "text": json.dumps(bad_meta)}
        )
    # character_id 不一致
    bad_id = json.loads(orig_json)
    bad_id["character_id"] = "other_char"
    with pytest.raises(ValueError, match="character_id"):
        await server.dispatch(
            k, "persona.write", {"character_id": cid, "path": "character.json", "text": json.dumps(bad_id)}
        )
    assert cjson.read_text(encoding="utf-8") == orig_json

    # 必須ファイルは削除不可（character.json と最後の 00_PERSONA_*.md）
    listing = await server.dispatch(k, "persona.files", {"character_id": cid})
    persona_mains = [f["path"] for f in listing["files"] if f["path"].startswith("00_AGENT/00_PERSONA_")]
    assert persona_mains
    with pytest.raises(ValueError, match="cannot_delete_required"):
        await server.dispatch(k, "persona.delete", {"character_id": cid, "path": "character.json"})
    for extra_p in persona_mains[1:]:
        await server.dispatch(k, "persona.delete", {"character_id": cid, "path": extra_p})
    with pytest.raises(ValueError, match="cannot_delete_required"):
        await server.dispatch(k, "persona.delete", {"character_id": cid, "path": persona_mains[0]})

    # 追加ファイルは作成・削除でき、バックアップが残る
    w = await server.dispatch(
        k, "persona.write", {"character_id": cid, "path": "10_SOURCE/extra_note.md", "text": "# メモ\nテスト\n"}
    )
    assert w["created"] is True
    assert (paths.characters / cid / "10_SOURCE" / "extra_note.md").is_file()
    d = await server.dispatch(k, "persona.delete", {"character_id": cid, "path": "10_SOURCE/extra_note.md"})
    assert d["deleted"] is True and d["backup_id"]
    assert not (paths.characters / cid / "10_SOURCE" / "extra_note.md").exists()


# ---------------------------------------------------------------- 2. フォーム編集・即反映・バックアップ復元


async def test_persona_meta_patch_hot_reloads_and_preserves_local_and_extra_fields(paths):
    """meta_patch は端末固有設定と per-level heartbeat_directives（かばね等）を壊さずに即反映＆診断する。"""
    k = _make_kernel(paths)
    cid = "domeki_kabane"
    cjson = paths.characters / cid / "character.json"
    before = json.loads(cjson.read_text(encoding="utf-8"))
    before["workspace"] = str(paths.workspace / "custom_ws")
    before["provider"]["model"] = "custom-local-model"
    before["affection"]["enabled"] = False
    cjson.write_text(json.dumps(before, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    k.reload()

    got = await server.dispatch(k, "persona.meta_get", {"character_id": cid})
    assert got["display_name"]
    levels = got["affection"]["levels"]
    assert any("heartbeat_directives" in lv for lv in levels)
    levels[0]["tone"] = "テスト口調へ更新"

    res = await server.dispatch(
        k,
        "persona.meta_patch",
        {
            "character_id": cid,
            "patch": {
                "display_name": "百目鬼かばね・改",
                "aliases": ["かばね", "ばねっち"],
                "affection": {"levels": levels},
                "heartbeat_directives": {"1": "テストHB1"},
            },
        },
    )
    assert res["reloaded"] is True
    assert res["eval"] and res["eval"]["context"]["layer_a_chars"] > 0
    assert res["eval"]["context"]["tokens"]["layer_a"] > 0
    assert k.registry.get(cid).display_name == "百目鬼かばね・改"

    after = json.loads(cjson.read_text(encoding="utf-8"))
    assert after["workspace"] == str(paths.workspace / "custom_ws")
    assert after["provider"]["model"] == "custom-local-model"
    assert after["affection"]["enabled"] is False
    assert after["affection"]["levels"][0]["tone"] == "テスト口調へ更新"
    assert any("heartbeat_directives" in lv for lv in after["affection"]["levels"])

    # バックアップから元へ戻せる
    backups = await server.dispatch(k, "persona.backups", {"character_id": cid})
    assert backups
    restored = await server.dispatch(k, "persona.restore", {"character_id": cid, "backup_id": backups[0]["id"]})
    assert "character.json" in restored["restored"]
    assert restored["pre_backup"]
    assert k.registry.get(cid).display_name == before["display_name"]


# ---------------------------------------------------------------- 3. 同梱テンプレート差分と更新


async def test_persona_template_diff_and_refresh_keeps_memory_and_backs_up(paths):
    """テンプレート差分を検出し、更新時に記憶を残しつつ Persona Studio バックアップも作成する。"""
    k = _make_kernel(paths)
    cid = "nanakiba_iroha"
    root = paths.characters / cid
    diary = root / "long_term_memory" / "diary_log.md"
    diary.write_text("# 大切な記憶\nこれは絶対に消えない\n", encoding="utf-8")

    listing = await server.dispatch(k, "persona.files", {"character_id": cid})
    rel = next(f["path"] for f in listing["files"] if f["path"].startswith("00_AGENT/00_PERSONA_"))
    orig = (root / rel).read_text(encoding="utf-8")
    await server.dispatch(k, "persona.write", {"character_id": cid, "path": rel, "text": orig + "\n# ローカル追記\n"})

    td = await server.dispatch(k, "persona.template_diff", {"character_id": cid})
    assert td["has_template"] is True
    assert rel in td["changed"]

    ref = await server.dispatch(k, "persona.refresh", {"character_id": cid})
    assert rel in ref["changed"]
    assert ref["persona_backup_id"]
    assert (root / rel).read_text(encoding="utf-8") == orig
    assert "これは絶対に消えない" in diary.read_text(encoding="utf-8")

    # テンプレート更新直前の版へワンクリック復元できる
    await server.dispatch(k, "persona.restore", {"character_id": cid, "backup_id": ref["persona_backup_id"]})
    assert "# ローカル追記" in (root / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------- 4. 専用ペルソナ同期（ローカル / 配布リポ / 衝突 / 起動時 pull）


def test_persona_sync_local_folder_pull_bidirectional_and_conflict(paths, tmp_path):
    """ローカル同期先での pull・character.json 部分マージ・双方向 push・両側衝突（長い方優先禁止）を検証。"""
    cid = "nanakiba_iroha"
    chars_mod.install_templates(paths.templates, paths.characters, ids=[cid])
    root = paths.characters / cid

    # 端末固有設定を仕込む
    cjson = root / "character.json"
    lmeta = json.loads(cjson.read_text(encoding="utf-8"))
    lmeta["provider"] = {"adapter": "mock", "model": "my-local-model"}
    lmeta["workspace"] = str(tmp_path / "my_ws")
    lmeta["affection"] = {**(lmeta.get("affection") or {}), "enabled": False}
    cjson.write_text(json.dumps(lmeta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # リモート（キャラフォルダ直指定）を用意
    remote_dir = tmp_path / "remote_iroha"
    remote_dir.mkdir()
    (remote_dir / "00_AGENT").mkdir()
    persona_rel = next(
        f.relative_to(root).as_posix() for f in (root / "00_AGENT").glob("00_PERSONA_*.md")
    )
    remote_persona = "# リモート改訂版 v5\n口調を更新。\n"
    (remote_dir / persona_rel).write_text(remote_persona, encoding="utf-8")
    rmeta = dict(lmeta)
    rmeta["display_name"] = "七木場いろは・同期版"
    rmeta["provider"] = {"adapter": "gemini", "model": "should-NOT-overwrite"}
    rmeta["workspace"] = "/remote/should-NOT-overwrite"
    rmeta["affection"] = {**(rmeta.get("affection") or {}), "enabled": True}
    (remote_dir / "character.json").write_text(json.dumps(rmeta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # 記憶ファイルがリモートにあってもペルソナ同期では絶対に触らない
    (remote_dir / "long_term_memory").mkdir()
    (remote_dir / "long_term_memory" / "diary_log.md").write_text("リモート記憶", encoding="utf-8")

    # 記憶同期設定なしでも persona_sync を独立構成できる
    cfg = memtargets.set_persona_sync_config(
        paths.user_data, cid, {"mode": "pull", "provider": "drive", "path": str(remote_dir)}
    )
    assert cfg["mode"] == "pull" and cfg["provider"] == "drive"
    assert memtargets.get_target(paths.user_data, "character", cid) is None

    # 1) 初回 pull：ペルソナが取り込まれ、character.json の端末固有設定は一切壊れない
    r1 = memtargets.sync_persona(paths.user_data, root, runtime=paths.runtime)
    assert persona_rel in r1["pulled"]
    assert "character.json" in r1["pulled"]
    assert "long_term_memory/diary_log.md" not in r1["pulled"]
    assert r1["backup_id"]
    assert (root / persona_rel).read_text(encoding="utf-8") == remote_persona
    after_pull = json.loads(cjson.read_text(encoding="utf-8"))
    assert after_pull["display_name"] == "七木場いろは・同期版"
    assert after_pull["provider"] == {"adapter": "mock", "model": "my-local-model"}
    assert after_pull["workspace"] == str(tmp_path / "my_ws")
    assert after_pull["affection"]["enabled"] is False

    # 2) pull モードで手元だけ character.json を変えた場合、未変更リモートで上書き戻ししない
    after_pull["display_name"] = "手元だけカスタム名"
    cjson.write_text(json.dumps(after_pull, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    r_keep = memtargets.sync_persona(paths.user_data, root, runtime=paths.runtime)
    assert "character.json" not in r_keep["pulled"]
    assert json.loads(cjson.read_text(encoding="utf-8"))["display_name"] == "手元だけカスタム名"

    # 3) bidirectional へ切替えてローカル編集を push
    memtargets.set_persona_sync_config(
        paths.user_data, cid, {"mode": "bidirectional", "provider": "drive", "path": str(remote_dir)}
    )
    (root / persona_rel).write_text(remote_persona + "\n手元から追記。\n", encoding="utf-8")
    r2 = memtargets.sync_persona(paths.user_data, root, runtime=paths.runtime)
    assert persona_rel in r2["pushed"]
    assert "character.json" in r2["pushed"]
    assert "手元から追記。" in (remote_dir / persona_rel).read_text(encoding="utf-8")
    # リモートの character.json へローカルの provider/workspace は漏れない
    rem_after = json.loads((remote_dir / "character.json").read_text(encoding="utf-8"))
    assert rem_after["display_name"] == "手元だけカスタム名"
    assert rem_after["provider"]["model"] == "should-NOT-overwrite"

    # 4) 両側同時変更：リモートが圧倒的に長くても「長い方優先」で上書きせず、手元保護＋ぶつかり画面登録
    local_short = "短い手元編集\n"
    remote_huge = "とても長いリモートの編集内容\n" * 50
    (root / persona_rel).write_text(local_short, encoding="utf-8")
    (remote_dir / persona_rel).write_text(remote_huge, encoding="utf-8")
    r3 = memtargets.sync_persona(paths.user_data, root, runtime=paths.runtime)
    assert r3["result"] == "conflict"
    assert persona_rel in r3["conflicts"]
    assert (root / persona_rel).read_text(encoding="utf-8") == local_short
    assert any(c["path"] == persona_rel for c in memgit.conflicts(root))


def test_distribution_repo_allows_pull_only_and_blocks_bidirectional_with_f223(paths):
    """配布リポ Tusk_ToxicLove は pull のみ許可（characters/<cid> 自動設定）し、bidirectional は F623 で絶対拒否。"""
    cid = "domeki_kabane"
    chars_mod.install_templates(paths.templates, paths.characters, ids=[cid])
    root = paths.characters / cid
    persona_rel = next(
        f.relative_to(root).as_posix() for f in (root / "00_AGENT").glob("00_PERSONA_*.md")
    )

    # bidirectional 設定は F623 で拒否
    with pytest.raises(errors.TTLError) as ei:
        memtargets.set_persona_sync_config(
            paths.user_data,
            cid,
            {"mode": "bidirectional", "provider": "github", "repo": "kujaku102-sketch/Tusk_ToxicLove"},
        )
    assert ei.value.code == "F623"
    assert "distribution_repo_pull_only" in ei.value.reason

    # pull 設定は許可され、dir=characters/<cid>, allow_public=True が自動設定される
    cfg = memtargets.set_persona_sync_config(
        paths.user_data,
        cid,
        {"mode": "pull", "provider": "github", "repo": "kujaku102-sketch/Tusk_ToxicLove"},
    )
    assert cfg["mode"] == "pull"
    assert cfg["dir"] == f"characters/{cid}"
    assert cfg["allow_public"] is True

    # mode_override="bidirectional" で実行しようとしても F623 で拒否
    gh = FakeGitHub(
        private=False,
        files={
            f"characters/{cid}/{persona_rel}": "# 配布リポ最新版かばね\n".encode("utf-8"),
        },
    )
    with pytest.raises(errors.TTLError) as ei2:
        memtargets.sync_persona(paths.user_data, root, api=gh, runtime=paths.runtime, mode_override="bidirectional")
    assert ei2.value.code == "F623"

    # pull は公開配布リポから安全に取り込める（一切 write 系 API を呼ばない）
    res = memtargets.sync_persona(paths.user_data, root, api=gh, runtime=paths.runtime)
    assert persona_rel in res["pulled"]
    assert (root / persona_rel).read_text(encoding="utf-8") == "# 配布リポ最新版かばね\n"
    assert all(method == "GET" for method, _ in gh.calls)


async def test_startup_pull_runs_persona_pull_once(paths, tmp_path):
    """起動時 pull（memory_pull_startup）は persona_sync=pull のキャラを取り込んでリロードする。"""
    k = _make_kernel(paths, enabled_modules=["memory_sync"], ids=["nanakiba_iroha"])
    cid = "nanakiba_iroha"
    root = paths.characters / cid
    persona_rel = next(f.relative_to(root).as_posix() for f in (root / "00_AGENT").glob("00_PERSONA_*.md"))

    remote = tmp_path / "startup_remote"
    (remote / "00_AGENT").mkdir(parents=True)
    (remote / "character.json").write_text((root / "character.json").read_text(encoding="utf-8"), encoding="utf-8")
    (remote / persona_rel).write_text("# 起動時 pull で入ったペルソナ\n", encoding="utf-8")

    await server.dispatch(
        k,
        "persona.sync_config",
        {"character_id": cid, "config": {"mode": "pull", "provider": "drive", "path": str(remote)}},
    )
    await k.memory_pull_startup()
    assert (root / persona_rel).read_text(encoding="utf-8") == "# 起動時 pull で入ったペルソナ\n"


# ---------------------------------------------------------------- 5. Tusk_core 隔離（極小コア vs memory_sync モジュール）


async def test_persona_edit_works_in_minimal_core_while_sync_requires_memory_sync_module(paths):
    """modules.enabled=[] でもペルソナ編集・診断・復元はコアで動き、外部同期だけ F795 になる。"""
    k = _make_kernel(paths, enabled_modules=[], ids=["nanakiba_iroha"])
    cid = "nanakiba_iroha"

    # コア RPC はすべて動作
    files = await server.dispatch(k, "persona.files", {"character_id": cid})
    assert files["files"]
    ev = await server.dispatch(k, "persona.eval", {"character_id": cid})
    assert ev["context"]["layer_a_chars"] > 0
    assert ev["context"]["tokens"]["layer_a"] > 0
    meta = await server.dispatch(k, "persona.meta_get", {"character_id": cid})
    assert meta["character_id"] == cid

    # 外部同期 RPC は memory_sync 無効により F795 で拒否
    for cmd in ("persona.sync_config", "persona.sync"):
        with pytest.raises(errors.TTLError) as ei:
            await server.dispatch(k, cmd, {"character_id": cid})
        assert ei.value.code == "F795"
        assert "module_disabled:memory_sync" in ei.value.reason


# ---------------------------------------------------------------- 6. CLI `ttl persona`


def test_cli_persona_files_read_write_restore_and_sync(paths, tmp_path, capsys):
    """CLI の ttl persona files/read/write/backups/restore/sync が一通り動作する。"""
    from ttl import cli

    cid = "nanakiba_iroha"
    chars_mod.install_templates(paths.templates, paths.characters, ids=[cid])
    root = paths.characters / cid
    # mock 化
    cjson = root / "character.json"
    m = json.loads(cjson.read_text(encoding="utf-8"))
    m["provider"]["adapter"] = "mock"
    cjson.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    assert cli.main(["persona", "files", cid]) == 0
    out = capsys.readouterr().out
    assert "00_AGENT" in out and "character.json" in out

    # 新規ファイル書き込み → 読み取り → 更新 → バックアップ一覧 → 復元
    src_file = tmp_path / "draft.md"
    src_file.write_text("# v1\n最初のメモ\n", encoding="utf-8")
    assert cli.main(["persona", "write", cid, "10_SOURCE/cli_test.md", "--file", str(src_file)]) == 0
    capsys.readouterr()

    assert cli.main(["persona", "read", cid, "10_SOURCE/cli_test.md"]) == 0
    assert "最初のメモ" in capsys.readouterr().out

    src_file.write_text("# v2\n書き換え後\n", encoding="utf-8")
    assert cli.main(["persona", "write", cid, "10_SOURCE/cli_test.md", "--file", str(src_file)]) == 0
    capsys.readouterr()

    assert cli.main(["persona", "backups", cid]) == 0
    bout = capsys.readouterr().out
    assert "10_SOURCE/cli_test.md" in bout
    bid = bout.strip().splitlines()[0].split()[0]

    assert cli.main(["persona", "restore", cid, bid]) == 0
    capsys.readouterr()
    assert "最初のメモ" in (root / "10_SOURCE" / "cli_test.md").read_text(encoding="utf-8")

    # ローカル同期設定＆実行
    remote = tmp_path / "cli_remote"
    (remote / "10_SOURCE").mkdir(parents=True)
    (remote / "character.json").write_text(cjson.read_text(encoding="utf-8"), encoding="utf-8")
    (remote / "10_SOURCE" / "from_remote.md").write_text("# 外部から来た設定\n", encoding="utf-8")
    assert cli.main(["persona", "sync", cid, "--mode", "pull", "--provider", "drive", "--path", str(remote)]) == 0
    sout = capsys.readouterr().out
    assert "pulled=" in sout
    assert (root / "10_SOURCE" / "from_remote.md").is_file()
