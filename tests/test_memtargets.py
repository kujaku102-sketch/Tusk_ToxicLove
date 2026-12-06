"""記憶の同期先をキャラごと・グループごとに（memtargets.py）。"""

import base64
import hashlib
import json

import pytest

from ttl import errors, memtargets
from ttl.memtargets import GhError


class FakeGitHub:
    """gh api の代わり。Git Data API と contents API の使う所だけ。"""

    def __init__(self, private=True, files=None, empty=False):
        self.private = private
        self.trees = {}
        self.commits = {}
        self.head = None
        self.calls = []
        self.race = 0  # 1 なら次の PATCH の前に誰かが送ったことにする
        if not empty:
            self.head = self._commit(dict(files or {"README.md": b"# home\n"}), None)

    def _tree(self, files):
        sha = hashlib.sha1(json.dumps(sorted((k, v.hex()) for k, v in files.items())).encode()).hexdigest()
        self.trees[sha] = dict(files)
        return sha

    def _commit(self, files, parent):
        t = self._tree(files)
        sha = hashlib.sha1(f"{t}{parent}{len(self.commits)}".encode()).hexdigest()
        self.commits[sha] = {"tree": t, "parent": parent}
        return sha

    def files(self):
        return dict(self.trees[self.commits[self.head]["tree"]]) if self.head else {}

    def __call__(self, endpoint, *, method="GET", body=None):
        self.calls.append((method, endpoint))
        ep = endpoint.split("?")[0]
        parts = ep.split("/")
        if len(parts) == 3 and method == "GET":
            return {"private": self.private}
        tail = "/".join(parts[3:])
        if tail.startswith("git/ref/heads/") and method == "GET":
            if self.head is None:
                raise GhError(409, "Git Repository is empty.")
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
            if self.race:
                self.race = 0
                f = self.files()
                f["long_term_memory/other_pc.md"] = "別のPC\n".encode()
                self.head = self._commit(f, self.head)
            if self.commits[body["sha"]]["parent"] != self.head:
                raise GhError(422, "Update is not a fast forward")
            self.head = body["sha"]
            return {}
        if tail.startswith("contents/") and method == "PUT":
            f = self.files()
            f[tail[len("contents/"):]] = base64.b64decode(body["content"])
            self.head = self._commit(f, self.head)
            return {}
        raise AssertionError(f"unexpected {method} {endpoint}")


def make_char(root, cid="nanakiba_tasko", diary="# 日記\n\n## 11/26\n最初の日\n"):
    c = root / "characters" / cid
    (c / "focus_cache" / "sessions").mkdir(parents=True)
    (c / "long_term_memory").mkdir(parents=True)
    (c / "character.json").write_text(json.dumps({"character_id": cid}), encoding="utf-8")
    (c / "focus_cache" / "sessions" / "dm.md").write_text("手元メモ", encoding="utf-8")
    (c / "focus_cache" / "state.json").write_text(json.dumps(
        {"affection": 0.3, "last_updated_iso": "2026-11-26T10:00:00+09:00"}), encoding="utf-8")
    (c / "long_term_memory" / "diary_log.md").write_text(diary, encoding="utf-8")
    return c


GH = {"provider": "github", "repo": "me/Nanakiba-Tasko"}


def test_char_to_its_own_repo_only_sends_memory(tmp_path):
    gh = FakeGitHub(files={"3d/model.blend": b"BIN", "README.md": b"# tasko\n"})
    c = make_char(tmp_path)
    res = memtargets.sync_character(tmp_path, c, api=gh, target=GH)
    assert res["result"] == "pushed"
    f = gh.files()
    assert "long_term_memory/diary_log.md" in f and "focus_cache/state.json" in f
    assert "focus_cache/sessions/dm.md" not in f and "character.json" not in f
    assert f["3d/model.blend"] == b"BIN"  # リポの他の物は触らない
    assert sum(1 for m, e in gh.calls if m == "PATCH") == 1  # 1回の同期で1コミット
    assert memtargets.sync_character(tmp_path, c, api=gh, target=GH)["result"] == "up_to_date"


def test_two_pcs_keep_both_diaries_and_newer_state(tmp_path):
    gh = FakeGitHub()
    pc1 = make_char(tmp_path / "pc1")
    pc2 = make_char(tmp_path / "pc2")
    memtargets.sync_character(tmp_path, pc1, api=gh, target=GH, runtime=pc1.parent / "rt")
    memtargets.sync_character(tmp_path, pc2, api=gh, target=GH, runtime=pc2.parent / "rt")
    (pc1 / "long_term_memory" / "diary_log.md").write_text(
        "# 日記\n\n## 11/26\n最初の日\n\n## 11/27 PC1\nPC1で話した\n", encoding="utf-8")
    (pc2 / "long_term_memory" / "diary_log.md").write_text(
        "# 日記\n\n## 11/26\n最初の日\n\n## 11/27 PC2\nPC2で話した\n", encoding="utf-8")
    (pc2 / "focus_cache" / "state.json").write_text(json.dumps(
        {"affection": 0.6, "last_updated_iso": "2026-11-27T10:00:00+09:00"}), encoding="utf-8")
    memtargets.sync_character(tmp_path, pc1, api=gh, target=GH, runtime=pc1.parent / "rt")
    res = memtargets.sync_character(tmp_path, pc2, api=gh, target=GH, runtime=pc2.parent / "rt")
    assert res["result"] == "merged"
    d2 = (pc2 / "long_term_memory" / "diary_log.md").read_text(encoding="utf-8")
    assert "PC1で話した" in d2 and "PC2で話した" in d2
    assert list((pc2 / ".sync_backups").rglob("diary_log.md"))  # 書き換える前の控え
    assert memtargets.sync_character(tmp_path, pc1, api=gh, target=GH, runtime=pc1.parent / "rt")["result"] == "pulled"
    d1 = (pc1 / "long_term_memory" / "diary_log.md").read_text(encoding="utf-8")
    assert "PC2で話した" in d1
    assert json.loads((pc1 / "focus_cache" / "state.json").read_text(encoding="utf-8"))["affection"] == 0.6
    for pc in (pc1, pc2):  # 落ち着く（行ったり来たりしない）
        assert memtargets.sync_character(tmp_path, pc, api=gh, target=GH, runtime=pc.parent / "rt")["result"] == "up_to_date"


def test_remote_moved_while_sending_retries(tmp_path):
    gh = FakeGitHub()
    c = make_char(tmp_path)
    gh.race = 1
    res = memtargets.sync_character(tmp_path, c, api=gh, target=GH)
    assert res["pushed"]
    assert (c / "long_term_memory" / "other_pc.md").read_text(encoding="utf-8") == "別のPC\n"
    assert "long_term_memory/diary_log.md" in gh.files()


def test_empty_repo_uses_contents_api(tmp_path):
    gh = FakeGitHub(empty=True)
    c = make_char(tmp_path)
    assert memtargets.sync_character(tmp_path, c, api=gh, target=GH)["result"] == "pushed"
    assert "long_term_memory/diary_log.md" in gh.files()


def test_public_and_distribution_repos_are_refused(tmp_path):
    c = make_char(tmp_path)
    with pytest.raises(errors.TTLError) as e:
        memtargets.sync_character(tmp_path, c, api=FakeGitHub(private=False), target=GH)
    assert e.value.code == "F623" and "public" in e.value.reason
    with pytest.raises(errors.TTLError) as e:
        memtargets.set_target(tmp_path, "character", "x", {"provider": "github", "repo": "me/Tusk_ToxicLove"})
    assert "distribution_repo" in e.value.reason


def test_targets_are_per_character_and_group(tmp_path):
    d = tmp_path / "d"
    tmp_path = tmp_path / "home"
    memtargets.set_target(tmp_path, "character", "nanakiba_tasko",
                          {"provider": "github", "repo": "https://github.com/me/Nanakiba-Tasko.git"})
    memtargets.set_target(tmp_path, "character", "hiro", {"provider": "drive", "path": str(d)})
    memtargets.set_target(tmp_path, "group", "lab", {"provider": "drive", "path": str(d)})
    cfg = memtargets.load_config(tmp_path)
    assert cfg["characters"]["nanakiba_tasko"] == {"provider": "github", "repo": "me/Nanakiba-Tasko",
                                                   "branch": "main"}
    assert cfg["groups"]["lab"]["provider"] == "drive"
    assert memtargets.get_target(tmp_path, "character", "iroha") is None
    known = memtargets.known(tmp_path, legacy_remote="https://github.com/me/old-memory.git")
    assert known[0] == {"provider": "github", "repo": "me/old-memory", "url": "https://github.com/me/old-memory",
                        "label": "me/old-memory"} and len(known) == 3
    memtargets.set_target(tmp_path, "character", "hiro", None)
    assert memtargets.get_target(tmp_path, "character", "hiro") is None


def test_external_tool_fields_are_kept(tmp_path):
    (tmp_path / "memory_sync.json").write_text(json.dumps({"characters": {"nanakiba_tasko": {
        "provider": "github", "repo": "me/Nanakiba-Tasko", "include_files": ["focus_cache/state.json"]}}}),
        encoding="utf-8")
    t = memtargets.set_target(tmp_path, "character", "nanakiba_tasko",
                              {"provider": "github", "repo": "me/Nanakiba-Tasko", "branch": "memory"})
    assert t["include_files"] == ["focus_cache/state.json"] and t["branch"] == "memory"


def test_drive_folder_not_inside_user_data(tmp_path):
    with pytest.raises(errors.TTLError) as e:
        memtargets.set_target(tmp_path, "character", "x", {"provider": "drive", "path": str(tmp_path / "sub")})
    assert e.value.reason == "inside_user_data"


def test_drive_folder_two_pcs_for_a_group(tmp_path):
    drive = tmp_path / "Drive"
    drive.mkdir()
    t = {"provider": "drive", "path": str(drive)}
    homes = []
    for name in ("pc1", "pc2"):
        rooms = tmp_path / name / "rooms"
        (rooms / "history").mkdir(parents=True)
        (rooms / "lab.json").write_text(json.dumps({"room_id": "lab", "display_name": "研究室"}), encoding="utf-8")
        homes.append(rooms)
    (homes[0] / "history" / "lab.jsonl").write_text('{"id": "a", "ts": 1, "text": "1台目"}\n', encoding="utf-8")
    (homes[1] / "history" / "lab.jsonl").write_text('{"id": "b", "ts": 2, "text": "2台目"}\n', encoding="utf-8")
    assert memtargets.sync_group(tmp_path, homes[0], "lab", target=t, runtime=homes[0].parent / "rt")["result"] == "pushed"
    assert (drive / "ttl_rooms" / "lab" / "history.jsonl").is_file()
    assert memtargets.sync_group(tmp_path, homes[1], "lab", target=t, runtime=homes[1].parent / "rt")["result"] == "merged"
    memtargets.sync_group(tmp_path, homes[0], "lab", target=t, runtime=homes[0].parent / "rt")
    for h in homes:
        lines = (h / "history" / "lab.jsonl").read_text(encoding="utf-8").splitlines()
        assert [json.loads(x)["id"] for x in lines] == ["a", "b"]


def test_drive_folder_missing_is_f223(tmp_path):
    c = make_char(tmp_path)
    with pytest.raises(errors.TTLError) as e:
        memtargets.sync_character(tmp_path, c, target={"provider": "drive", "path": str(tmp_path.parent / "nope")})
    assert e.value.code == "F623" and e.value.reason == "folder_missing"


def test_same_length_conflict_keeps_local(tmp_path):
    drive = tmp_path / "Drive"
    c = make_char(tmp_path)
    (drive / "nanakiba_tasko" / "long_term_memory").mkdir(parents=True)
    (c / "long_term_memory" / "note.md").write_text("AAAA\n", encoding="utf-8")
    (drive / "nanakiba_tasko" / "long_term_memory" / "note.md").write_text("BBBB\n", encoding="utf-8")
    res = memtargets.sync_character(tmp_path, c, target={"provider": "drive", "path": str(drive)})
    # 2026-12-04 監査 #18：同じ長さでも片方を捨てない。行単位で両方を残し、ぶつかりとして記録する
    assert res["conflicts"] == ["long_term_memory/note.md"]
    assert (c / "long_term_memory" / "note.md").read_text(encoding="utf-8") == "AAAA\nBBBB\n"


# ---------------------------------------------------------------- 画面の口

async def test_api_target_status_and_group_sync(kernel, tmp_path):
    from ttl.server import dispatch

    drive = tmp_path / "Drive"
    drive.mkdir()
    await dispatch(kernel, "room.create", {"room_id": "lab", "display_name": "研究室",
                                           "members": ["nanakiba_iroha", "claude"]})
    kernel.rooms.append("lab", speaker="user", name="せんせー", text="こんにちは", kind="user")
    res = await dispatch(kernel, "memory.target", {"scope": "group", "id": "lab",
                                                   "target": {"provider": "drive", "path": str(drive)}})
    assert res["result"]["result"] == "pushed"
    res = await dispatch(kernel, "memory.target", {"scope": "character", "id": "nanakiba_iroha",
                                                   "target": {"provider": "drive", "path": str(drive)}})
    assert (drive / "nanakiba_iroha" / "focus_cache" / "state.json").is_file()
    st = await dispatch(kernel, "memory.status", {})
    rows = {c["character_id"]: c for c in st["chars"]}
    assert rows["nanakiba_iroha"]["label"] == str(drive) and rows["claude"]["target"] is None
    assert rows["nanakiba_iroha"]["last"]["result"] == "pushed"
    assert st["groups"][0]["room_id"] == "lab" and st["groups"][0]["target"]["provider"] == "drive"
    # 別の PC が足した発言を取り込む
    h = drive / "ttl_rooms" / "lab" / "history.jsonl"
    h.write_text(h.read_text(encoding="utf-8") + '{"id": "zz", "ts": 9999999999, "text": "別PC"}\n',
                 encoding="utf-8")
    res = await dispatch(kernel, "memory.sync", {"scope": "group", "id": "lab"})
    assert res["result"]["pulled"] == ["history.jsonl"]
    assert kernel.rooms.history("lab")[-1]["text"] == "別PC"
    all_ = await dispatch(kernel, "memory.sync", {})
    assert set(all_["result"]["characters"]) == {"nanakiba_iroha"} and set(all_["result"]["groups"]) == {"lab"}
    await dispatch(kernel, "memory.target", {"scope": "character", "id": "nanakiba_iroha", "target": None})
    st = await dispatch(kernel, "memory.status", {})
    assert {c["character_id"]: c["target"] for c in st["chars"]}["nanakiba_iroha"] is None


# ---------------------------------------------------------------- 前回そろえた版（片方だけ変わった側を採る）

def _drive_pc(tmp_path, name):
    c = make_char(tmp_path / name)
    return c, c.parent / "rt"


def test_newer_shorter_edit_on_other_pc_wins(tmp_path):
    drive = tmp_path / "Drive"
    drive.mkdir()
    t = {"provider": "drive", "path": str(drive)}
    c, rt = _drive_pc(tmp_path, "pc1")
    focus = c / "focus_cache" / "current_focus.md"
    focus.write_text("# 今の焦点\n古い話題A\n古い話題B\n古い話題C\n", encoding="utf-8")
    memtargets.sync_character(tmp_path, c, target=t, runtime=rt)
    remote = drive / "nanakiba_tasko" / "focus_cache" / "current_focus.md"
    remote.write_text("# 今の焦点\n新しい話題X\n", encoding="utf-8")  # 別の端末（AG）が短く書き直した
    res = memtargets.sync_character(tmp_path, c, target=t, runtime=rt)
    assert res["pulled"] == ["focus_cache/current_focus.md"] and not res["pushed"] and not res["conflicts"]
    assert "新しい話題X" in focus.read_text(encoding="utf-8")
    assert "古い話題A" not in remote.read_text(encoding="utf-8")


def test_local_line_removal_is_sent_not_undone(tmp_path):
    drive = tmp_path / "Drive"
    drive.mkdir()
    t = {"provider": "drive", "path": str(drive)}
    c, rt = _drive_pc(tmp_path, "pc1")
    mine = c / "focus_cache" / "landmine.md"
    mine.write_text("地雷1\n地雷2\n", encoding="utf-8")
    memtargets.sync_character(tmp_path, c, target=t, runtime=rt)
    mine.write_text("地雷1\n", encoding="utf-8")
    res = memtargets.sync_character(tmp_path, c, target=t, runtime=rt)
    assert res["pushed"] == ["focus_cache/landmine.md"] and not res["pulled"]
    assert mine.read_text(encoding="utf-8") == "地雷1\n"
    assert (drive / "nanakiba_tasko" / "focus_cache" / "landmine.md").read_text(encoding="utf-8") == "地雷1\n"
    # json も：向こうでだけ変えたキーは向こうの値を採る（前はキーがぶつかると手元が勝っていた）
    routes = c / "focus_cache" / "associative_routes.json"
    routes.write_text(json.dumps({"ゲーム": "a"}), encoding="utf-8")
    memtargets.sync_character(tmp_path, c, target=t, runtime=rt)
    (drive / "nanakiba_tasko" / "focus_cache" / "associative_routes.json").write_text(
        json.dumps({"ゲーム": "b"}), encoding="utf-8")
    memtargets.sync_character(tmp_path, c, target=t, runtime=rt)
    assert json.loads(routes.read_text(encoding="utf-8")) == {"ゲーム": "b"}


def test_both_changed_goes_to_conflict_screen_and_resolve_is_sent(tmp_path):
    from ttl import memgit

    drive = tmp_path / "Drive"
    drive.mkdir()
    t = {"provider": "drive", "path": str(drive)}
    c, rt = _drive_pc(tmp_path, "pc1")
    note = c / "long_term_memory" / "note.md"
    note.write_text("はじめ\n", encoding="utf-8")
    memtargets.sync_character(tmp_path, c, target=t, runtime=rt)
    remote = drive / "nanakiba_tasko" / "long_term_memory" / "note.md"
    note.write_text("手元で書いた長いほう\n", encoding="utf-8")
    remote.write_text("向こうで書いた\n", encoding="utf-8")
    res = memtargets.sync_character(tmp_path, c, target=t, runtime=rt)
    assert res["conflicts"] == ["long_term_memory/note.md"]
    rows = memgit.conflicts(c)  # 裏の git が無くても記録は残る
    assert [r["path"] for r in rows] == ["long_term_memory/note.md"]
    one = memgit.conflict(c, "long_term_memory/note.md")
    # Windows では write_text が CRLF で書くので改行は揃えて比べる
    assert one["ours"].replace("\r\n", "\n") == "手元で書いた長いほう\n"
    assert one["theirs"].replace("\r\n", "\n") == "向こうで書いた\n"
    with pytest.raises(ValueError):
        memgit.resolve(c, "long_term_memory/note.md", pick="base")  # 前の版は無い：消さない
    assert note.is_file()
    memgit.resolve(c, "long_term_memory/note.md", pick="theirs")
    assert memgit.conflicts(c) == []
    res = memtargets.sync_character(tmp_path, c, target=t, runtime=rt)
    assert res["pushed"] == ["long_term_memory/note.md"] and not res["conflicts"]
    assert remote.read_text(encoding="utf-8") == "向こうで書いた\n"


def test_changing_target_forgets_base(tmp_path):
    d1, d2 = tmp_path / "D1", tmp_path / "D2"
    d1.mkdir(), d2.mkdir()
    c, rt = _drive_pc(tmp_path, "pc1")
    memtargets.sync_character(tmp_path, c, target={"provider": "drive", "path": str(d1)}, runtime=rt)
    assert memtargets.load_base(rt, "character", "nanakiba_tasko", {"provider": "drive", "path": str(d1)})
    assert memtargets.load_base(rt, "character", "nanakiba_tasko", {"provider": "drive", "path": str(d2)}) == {}


# ---------------------------------------------------------------- 取り込み（起動時・文脈を組む前）

async def test_pull_before_building_context(kernel, tmp_path):
    from ttl.adapters import mock
    from ttl.server import dispatch

    drive = tmp_path / "Drive"
    drive.mkdir()
    await dispatch(kernel, "memory.target", {"scope": "character", "id": "nanakiba_iroha",
                                             "target": {"provider": "drive", "path": str(drive)}})
    far = drive / "nanakiba_iroha" / "long_term_memory" / "from_other_pc.md"
    far.parent.mkdir(parents=True, exist_ok=True)
    far.write_text("別の端末で覚えた\n", encoding="utf-8")
    mock.SCRIPT.append("うん")
    await kernel.post("dm:nanakiba_iroha", "やあ")
    await kernel.wait("dm:nanakiba_iroha")
    got = kernel.paths.characters / "nanakiba_iroha" / "long_term_memory" / "from_other_pc.md"
    assert got.read_text(encoding="utf-8") == "別の端末で覚えた\n"
    # 間隔の中では取り込まない
    assert await kernel.memory_pull("nanakiba_iroha") is None
    kernel.settings.set("memory.pull_interval_sec", 0)
    assert await kernel.memory_pull("claude", force=False) is None  # 0 は止める


async def test_pull_on_startup(kernel, tmp_path):
    drive = tmp_path / "Drive"
    (drive / "nanakiba_iroha" / "long_term_memory").mkdir(parents=True)
    (drive / "nanakiba_iroha" / "long_term_memory" / "x.md").write_text("起動時\n", encoding="utf-8")
    memtargets.set_target(kernel.paths.user_data, "character", "nanakiba_iroha",
                          {"provider": "drive", "path": str(drive)})
    await kernel.start()
    try:
        await kernel._startup_pull
    finally:
        await kernel.stop()
    assert (kernel.paths.characters / "nanakiba_iroha" / "long_term_memory" / "x.md").is_file()
