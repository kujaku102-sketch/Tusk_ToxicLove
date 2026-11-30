"""キャラごとの裏の git（memgit.py）と、それに載せた GitHub 同期（memsync.py）。"""

import json
import subprocess

import pytest

from ttl import errors, memgit, memsync


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout


def make_char(root, cid="iroha", **meta):
    c = root / cid
    (c / "focus_cache" / "sessions").mkdir(parents=True)
    (c / "long_term_memory" / "people" / "区民").mkdir(parents=True)
    (c / "character.json").write_text(json.dumps({"character_id": cid, **meta}), encoding="utf-8")
    (c / "focus_cache" / "sessions" / "dm.md").write_text("手元メモ", encoding="utf-8")
    (c / "focus_cache" / "state.json").write_text(json.dumps(
        {"affection": 0.3, "boredom": 0.0, "last_updated_iso": "2026-11-19T10:00:00+09:00"}), encoding="utf-8")
    (c / "long_term_memory" / "people" / "区民" / "diary_log.md").write_text("# 日記\n\n## 11/18\n最初の日\n",
                                                                         encoding="utf-8")
    return c


def bare(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    return remote


def clone_pc(remote, dest, branch):
    subprocess.run(["git", "clone", "-b", branch, str(remote), str(dest)], check=True, capture_output=True)
    git(dest, "config", "user.email", "o@x")
    git(dest, "config", "user.name", "o")
    return dest


# ---------------------------------------------------------------- ON / OFF と commit

def test_is_on_default_and_set(tmp_path):
    c = make_char(tmp_path)
    assert memgit.is_on({}) and not memgit.is_on({"memory_git": False})
    assert memgit.set_on(c, False)["memory_git"] is False
    assert json.loads((c / "character.json").read_text(encoding="utf-8"))["memory_git"] is False


def test_ensure_repo_ignores_scratchpad_and_commits(tmp_path):
    c = make_char(tmp_path)
    assert memgit.ensure_repo(c) is True
    assert memgit.ensure_repo(c) is False
    tracked = git(c, "ls-files")
    assert "diary_log.md" in tracked and "sessions" not in tracked
    assert ".gitattributes" in tracked
    assert not memgit.commit(c, "nothing")
    (c / "focus_cache" / "state.json").write_text('{"affection": 0.4}', encoding="utf-8")
    assert not memgit.commit(c, "state only", skip_state_only=True)  # Heartbeat が毎分書くだけの変化は待つ
    (c / "focus_cache" / "current_focus.md").write_text("# focus\n", encoding="utf-8")
    assert memgit.commit(c, "auto", skip_state_only=True)
    assert memgit.dirty_files(c) == []


# ---------------------------------------------------------------- 合流（3方向）

def test_merge_json_three_way():
    base = {"affection": 0.3, "boredom": 0.0, "mode": "a", "last_updated_iso": "2026-11-19T10:00:00+09:00",
            "routes": [{"id": "r1", "w": 1}, {"id": "r2", "w": 1}], "tags": ["x", "y"]}
    ours = {**base, "boredom": 0.5, "mode": "b", "last_updated_iso": "2026-11-19T11:00:00+09:00",
            "routes": [{"id": "r1", "w": 2}, {"id": "r2", "w": 1}], "tags": ["x", "y", "o"]}
    theirs = {**base, "affection": 0.6, "mode": "c", "last_updated_iso": "2026-11-19T12:00:00+09:00",
              "routes": [{"id": "r1", "w": 1}, {"id": "r3", "w": 1}], "tags": ["x", "t"], "new": 1}
    m = memgit.merge_json(base, ours, theirs)
    assert m["affection"] == 0.6 and m["boredom"] == 0.5       # 片方だけ変えたキーはその値
    assert m["mode"] == "c"                                    # 両方変えたら新しい方
    assert m["last_updated_iso"].startswith("2026-11-19T12")
    assert m["routes"] == [{"id": "r1", "w": 2}, {"id": "r3", "w": 1}]  # id ごと。向こうで消した r2 は消える
    assert m["tags"] == ["x", "o", "t"]
    assert m["new"] == 1


def test_union_text_no_duplicates():
    assert memgit.union_text(None, "a\nb\n", "a\nb\nc\n") == "a\nb\nc\n"
    assert memgit.union_text(None, "a\nb", "b\nz") == "a\nb\nz\n"


# ---------------------------------------------------------------- GitHub 同期（2台の PC）

def test_two_pcs_conflict_merges_by_history(tmp_path):
    remote = bare(tmp_path)
    pc1 = tmp_path / "pc1"
    c1 = make_char(pc1)
    st = memsync.init(pc1, remote=str(remote), visibility=lambda u: None)
    assert st["remote"] == str(remote) and st["chars"][0]["is_repo"]
    assert "iroha" in git(remote, "branch")                      # キャラごとのブランチ

    other = clone_pc(remote, tmp_path / "pc2", "iroha")
    # 同じ日記と同じ state.json を両方の PC で書き換える
    with (other / "long_term_memory/people/区民/diary_log.md").open("a", encoding="utf-8") as fh:
        fh.write("\n## 11/19 PC2\n家で話した\n")
    st2 = json.loads((other / "focus_cache/state.json").read_text(encoding="utf-8"))
    st2.update(affection=0.7, last_updated_iso="2026-11-19T12:00:00+09:00")
    (other / "focus_cache/state.json").write_text(json.dumps(st2, indent=2), encoding="utf-8")
    git(other, "commit", "-am", "pc2")
    git(other, "push", "origin", "HEAD:iroha")

    with (c1 / "long_term_memory/people/区民/diary_log.md").open("a", encoding="utf-8") as fh:
        fh.write("\n## 11/19 PC1\n会社で話した\n")
    st1 = json.loads((c1 / "focus_cache/state.json").read_text(encoding="utf-8"))
    st1.update(boredom=0.4, last_updated_iso="2026-11-19T11:00:00+09:00")
    (c1 / "focus_cache/state.json").write_text(json.dumps(st1, indent=2), encoding="utf-8")

    res = memsync.sync(pc1, "memory(distill): test")
    assert res["iroha"]["result"] == "pushed"
    assert "focus_cache/state.json" in res["iroha"]["merged"]
    diary = (c1 / "long_term_memory/people/区民/diary_log.md").read_text(encoding="utf-8")
    assert "家で話した" in diary and "会社で話した" in diary and "<<<<<<<" not in diary
    state = json.loads((c1 / "focus_cache/state.json").read_text(encoding="utf-8"))
    assert state["affection"] == 0.7 and state["boredom"] == 0.4  # 別々のキーはどちらも残る
    assert git(c1, "status", "--porcelain").strip() == ""
    log = git(remote, "log", "--oneline", "iroha")
    assert "pc2" in log and "memory(distill): test" in log

    # PC2 も次の同期で合流後の記憶を受け取る
    git(other, "pull", "origin", "iroha")
    assert "会社で話した" in (other / "long_term_memory/people/区民/diary_log.md").read_text(encoding="utf-8")


def test_second_pc_unrelated_history_no_duplicates(tmp_path):
    """別の PC で別々に履歴を始めていても、同じ行を2回入れずに合わせる。"""
    remote = bare(tmp_path)
    pc1 = tmp_path / "pc1"
    c1 = make_char(pc1)
    memsync.init(pc1, remote=str(remote), visibility=lambda u: None)
    with (c1 / "long_term_memory/people/区民/diary_log.md").open("a", encoding="utf-8") as fh:
        fh.write("## 11/19\nPC1で育った\n")
    memsync.sync(pc1, "grow")

    pc2 = tmp_path / "pc2"
    c2 = make_char(pc2)  # テンプレから同じ中身で別に始まった
    memgit.ensure_repo(c2)
    res = memsync.sync(pc2, "join", remote=str(remote))
    assert res["iroha"]["result"] == "pushed"
    diary = (c2 / "long_term_memory/people/区民/diary_log.md").read_text(encoding="utf-8")
    assert diary.count("最初の日") == 1 and "PC1で育った" in diary
    assert not (c2 / ".git" / "info" / "attributes").exists()


def test_off_char_is_left_alone(tmp_path):
    remote = bare(tmp_path)
    make_char(tmp_path / "chars", "iroha")
    off = make_char(tmp_path / "chars", "claude", memory_git=False)
    memsync.init(tmp_path / "chars", remote=str(remote), visibility=lambda u: None)
    assert not (off / ".git").exists()
    branches = git(remote, "branch")
    assert "iroha" in branches and "claude" not in branches


def test_sync_without_remote_commits_locally(tmp_path):
    c = make_char(tmp_path)
    res = memsync.sync(tmp_path, "x")
    assert res["iroha"]["result"] == "local" and memgit.is_repo(c)


def test_sync_failure_is_f222(tmp_path):
    c = make_char(tmp_path)
    memgit.ensure_repo(c)
    git(c, "remote", "add", "origin", str(tmp_path / "nowhere.git"))
    with pytest.raises(errors.TTLError) as e:
        memsync.sync(tmp_path, "x")
    assert e.value.code == "F222"


def test_legacy_root_remote_is_inherited(tmp_path):
    remote = bare(tmp_path)
    root = tmp_path / "chars"
    make_char(root)
    git(root, "init", "-b", "main")
    git(root, "remote", "add", "origin", str(remote))
    st = memsync.status(root)
    assert st["legacy"] and st["remote"] == str(remote)
    assert memsync.sync(root, "x")["iroha"]["result"] == "pushed"



def test_status_says_whether_gh_is_there(tmp_path, monkeypatch):
    # 画面は gh が無い時「リポを作る」を出さない
    root = tmp_path / "chars"
    make_char(root)
    monkeypatch.setattr(memsync.shutil, "which", lambda name: None if name == "gh" else "/usr/bin/" + name)
    assert memsync.status(root)["gh"] is False
    monkeypatch.setattr(memsync.shutil, "which", lambda name: "/usr/bin/" + name)
    assert memsync.status(root)["gh"] is True

# ---------------------------------------------------------------- カーネル・CLI・API

def test_cli_memory_target_and_git_toggle(paths, tmp_path):
    from ttl import characters as chars_mod
    from ttl import cli, memtargets

    chars_mod.install_templates(paths.templates, paths.characters)
    drive = tmp_path / "drive"
    drive.mkdir()
    assert cli.main(["memory", "git", "claude", "off"]) == 0
    assert cli.main(["memory", "target", "nanakiba_iroha", "drive", str(drive)]) == 0
    assert memtargets.get_target(paths.user_data, "character", "nanakiba_iroha")["path"] == str(drive)
    assert (drive / "nanakiba_iroha" / "focus_cache" / "state.json").is_file()
    assert cli.main(["memory", "status"]) == 0
    assert cli.main(["memory", "sync"]) == 0
    assert cli.main(["memory", "target", "nanakiba_iroha", "none"]) == 0
    assert memtargets.get_target(paths.user_data, "character", "nanakiba_iroha") is None


async def test_kernel_tick_commits_and_toggle(kernel):
    from ttl.server import dispatch

    iroha = kernel.registry.get("nanakiba_iroha")
    claude = kernel.registry.get("claude")
    await dispatch(kernel, "character.memory_git", {"character_id": "claude", "on": False})
    assert kernel.memory_git_on(iroha) and not kernel.memory_git_on(claude)
    assert await kernel.memory_git_tick() == []          # 始めた直後は変化なし（作った時に commit 済み）
    assert memgit.is_repo(iroha.root) and not memgit.is_repo(claude.root)
    (iroha.focus / "current_focus.md").write_text("# 変えた\n", encoding="utf-8")
    assert await kernel.memory_git_tick() == ["nanakiba_iroha"]
    assert "memory(auto)" in git(iroha.root, "log", "--oneline")
    lst = {c["character_id"]: c for c in await dispatch(kernel, "character.list", {})}
    assert lst["claude"]["memory_git"] is False and lst["nanakiba_iroha"]["memory_git"] is True
    st = await dispatch(kernel, "memory.status", {})
    on_map = {c["character_id"]: c["on"] for c in st["chars"]}
    assert on_map["claude"] is False and on_map["nanakiba_iroha"] is True


# ---------------------------------------------------------------- ぶつかりを画面で直す

def _two_pcs_conflict(tmp_path):
    """PC1・PC2 で同じ日記と state.json を書き換えて、PC1 で同期（合流）する。"""
    remote = bare(tmp_path)
    pc1 = tmp_path / "pc1"
    c1 = make_char(pc1)
    memsync.init(pc1, remote=str(remote), visibility=lambda u: None)
    other = clone_pc(remote, tmp_path / "pc2", "iroha")
    with (other / "long_term_memory/people/区民/diary_log.md").open("a", encoding="utf-8") as fh:
        fh.write("\n## 11/19 PC2\n家で話した\n")
    st2 = json.loads((other / "focus_cache/state.json").read_text(encoding="utf-8"))
    st2.update(affection=0.7, last_updated_iso="2026-11-19T12:00:00+09:00")
    (other / "focus_cache/state.json").write_text(json.dumps(st2, indent=2), encoding="utf-8")
    (other / "long_term_memory/only_pc2.md").write_text("PC2だけ\n", encoding="utf-8")
    git(other, "add", "-A")
    git(other, "commit", "-m", "pc2")
    git(other, "push", "origin", "HEAD:iroha")
    with (c1 / "long_term_memory/people/区民/diary_log.md").open("a", encoding="utf-8") as fh:
        fh.write("\n## 11/19 PC1\n会社で話した\n")
    st1 = json.loads((c1 / "focus_cache/state.json").read_text(encoding="utf-8"))
    st1.update(affection=0.1, last_updated_iso="2026-11-19T11:00:00+09:00")
    (c1 / "focus_cache/state.json").write_text(json.dumps(st1, indent=2), encoding="utf-8")
    memsync.sync(pc1, "memory(distill): test")
    return remote, pc1, c1, other


def test_conflicts_are_recorded_after_merge(tmp_path):
    _, _, c1, _ = _two_pcs_conflict(tmp_path)
    got = {x["path"]: x for x in memgit.conflicts(c1)}
    diary = "long_term_memory/people/区民/diary_log.md"
    assert set(got) == {diary, "focus_cache/state.json"}       # 片方だけで変わった only_pc2.md は入らない
    assert got[diary]["how"] == "union" and got["focus_cache/state.json"]["how"] == "json"
    one = memgit.conflict(c1, diary)
    assert "会社で話した" in one["ours"] and "会社で話した" not in one["theirs"]
    assert "家で話した" in one["theirs"] and "家で話した" in one["merged"]
    assert one["base"].endswith("最初の日\n") and one["changed"] is False
    assert git(c1, "status", "--porcelain").strip() == ""      # 記録は .git の中なので履歴に乗らない
    with pytest.raises(ValueError):
        memgit.conflict(c1, "nope.md")


def test_resolve_pick_and_text(tmp_path):
    remote, _, c1, other = _two_pcs_conflict(tmp_path)
    diary = "long_term_memory/people/区民/diary_log.md"
    out = memgit.resolve(c1, "focus_cache/state.json", pick="ours")
    assert out["committed"] and out["left"] == 1
    assert json.loads((c1 / "focus_cache/state.json").read_text(encoding="utf-8"))["affection"] == 0.1
    assert "memory(fix)" in git(c1, "log", "-1", "--format=%s")
    out = memgit.resolve(c1, diary, text="# 日記\n\n手で直した\n")
    assert out["left"] == 0 and memgit.conflicts(c1) == []
    assert (c1 / diary).read_text(encoding="utf-8") == "# 日記\n\n手で直した\n"
    assert not (c1 / ".git" / memgit.CONFLICTS).exists()
    # 直した分も送れて、向こうの PC に届く
    assert memsync.sync_char(c1, "x")["result"] == "pushed"
    git(other, "pull", "origin", "iroha")
    assert (other / diary).read_text(encoding="utf-8") == "# 日記\n\n手で直した\n"


def test_resolve_merged_without_change_does_not_commit(tmp_path):
    _, _, c1, _ = _two_pcs_conflict(tmp_path)
    head = git(c1, "rev-parse", "HEAD")
    out = memgit.resolve(c1, "focus_cache/state.json", pick="merged")
    assert out["committed"] is False and git(c1, "rev-parse", "HEAD") == head
    with pytest.raises(ValueError):
        memgit.resolve(c1, "long_term_memory/people/区民/diary_log.md", pick="mine")


async def test_api_conflicts_and_resolve(kernel):
    from ttl.server import dispatch

    iroha = kernel.registry.get("nanakiba_iroha")
    memgit.ensure_repo(iroha.root)
    seen = []
    kernel.emit = lambda ev, data: seen.append((ev, data))
    # 別の端末の版を枝で作って合流させる
    f = iroha.focus / "current_focus.md"
    f.write_text("# base\n", encoding="utf-8")
    memgit.commit(iroha.root, "base")
    git(iroha.root, "checkout", "-q", "-b", "pc2")
    f.write_text("# base\n向こう\n", encoding="utf-8")
    memgit.commit(iroha.root, "pc2")
    git(iroha.root, "checkout", "-q", "main")
    f.write_text("# base\n手元\n", encoding="utf-8")
    memgit.commit(iroha.root, "pc1")
    memgit.merge(iroha.root, "pc2")
    lst = await dispatch(kernel, "memory.conflicts", {})
    assert lst == [{"character_id": "nanakiba_iroha", "path": "focus_cache/current_focus.md",
                    "at": lst[0]["at"], "how": "union"}]
    one = await dispatch(kernel, "memory.conflict", {"character_id": "nanakiba_iroha", "path": lst[0]["path"]})
    assert "手元" in one["merged"] and "向こう" in one["merged"]
    out = await dispatch(kernel, "memory.resolve", {"character_id": "nanakiba_iroha", "path": lst[0]["path"],
                                                    "pick": "theirs"})
    assert out["committed"] and out["synced"] is None
    assert f.read_text(encoding="utf-8") == "# base\n向こう\n"
    assert await dispatch(kernel, "memory.conflicts", {}) == []
    assert ("memory.conflicts", {"count": 0}) in seen
    with pytest.raises(ValueError):
        await dispatch(kernel, "memory.conflict", {"character_id": "../x", "path": "a"})
