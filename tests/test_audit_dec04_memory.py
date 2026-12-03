"""2026-12-04 監査（記憶・同期まわり）の穴を塞いだことの確認。

#5 蒸留中に足されたターン・クリップ / #8 配布 ZIP / #15 run_cmd 控えの打ち切り / #16 antigravity の corpus 上書き /
#17 配布リポへの記憶同期 / #18 合流で片方が消える / #19 旧 session_scratchpad.md / 低：入力の揺れ・パス・グループの読み取り。
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

from ttl import bundles, changes, characters, errors, memgit, memmerge, memory, memtargets
from ttl.adapters import mock
from ttl.characters import Character
from ttl.toxic_pipes import AutoLogPipe, ToxicPipes

ROOT = Path(__file__).resolve().parents[1]
SYNC_DIR = ROOT / "tools" / "memory_sync"
if str(SYNC_DIR) not in sys.path:
    sys.path.insert(0, str(SYNC_DIR))

DM = "dm:nanakiba_iroha"


def mkchar(base: Path, name: str = "c1") -> Character:
    root = base / name
    for d in characters.REQUIRED_DIRS:
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "focus_cache" / "sessions").mkdir(parents=True, exist_ok=True)
    meta = {"character_id": name, "display_name": name, "provider": {"adapter": "mock"}}
    (root / "character.json").write_text(json.dumps(meta), encoding="utf-8")
    (root / "focus_cache" / "state.json").write_text("{}", encoding="utf-8")
    return Character(name, root, meta)


# ---------------------------------------------------------------- #5 蒸留中に足されたターン

def test_archive_upto_snapshot_keeps_turns_added_while_waiting(tmp_path):
    c = mkchar(tmp_path)
    rid = "dm:c1"
    memory.ensure_scratchpad(c, rid)
    log = AutoLogPipe(char_dir=c.root, room_id=rid, char_name="c1")
    log.append_turn(user_text="A-old", reply_text="r1", turn_id="t1")
    snap = memory.scratchpad_snapshot(c, rid)
    assert "A-old" in memory.buffer_from_snapshot(snap)
    log.append_turn(user_text="B-new-during-generate", reply_text="r2", turn_id="t2")  # LLM を待つ間に来た
    p = memory.archive_scratchpad(c, rid, status=memory.ARCHIVE_DISTILLED, upto=snap)
    archived = p.read_text(encoding="utf-8")
    assert "A-old" in archived and "B-new" not in archived
    buf = memory.scratchpad_buffer(c, rid)
    assert "B-new-during-generate" in buf and "A-old" not in buf
    # 直前の生会話（①②と同じく残す所）には読んだ分だけが入る
    kept = memory.scratchpad_kept_text(c, rid)
    assert "A-old" in kept and "B-new" not in kept


def test_reset_upto_snapshot_without_keep_raw(tmp_path):
    c = mkchar(tmp_path)
    rid = "dm:c1"
    memory.ensure_scratchpad(c, rid)
    log = AutoLogPipe(char_dir=c.root, room_id=rid, char_name="c1")
    log.append_turn(user_text="A-old", reply_text="r1", turn_id="t1")
    snap = memory.scratchpad_snapshot(c, rid)
    log.append_turn(user_text="B-new", reply_text="r2", turn_id="t2")
    memory.reset_scratchpad(c, rid, keep_recent=0, upto=snap)
    buf = memory.scratchpad_buffer(c, rid)
    assert "B-new" in buf and "A-old" not in buf


def test_clear_clipboard_only_removes_read_entries(tmp_path):
    c = mkchar(tmp_path)
    pipes = ToxicPipes(c.root)
    pipes.clip_remember("金曜は配信")
    read = memory.clipboard_entries(c)
    pipes.clip_remember("土曜は休み")  # 蒸留を待つ間にピン留め
    memory.clear_clipboard(c, read)
    left = memory.clipboard_entries(c)
    assert len(left) == 1 and "土曜は休み" in left[0]


async def test_distill_keeps_turn_and_clip_added_during_generate(kernel, monkeypatch):
    from ttl import distill as distill_mod

    iroha = kernel.registry.get("nanakiba_iroha")
    mock.SCRIPT.append("うん")
    await kernel.post(DM, "こんにちは")
    await kernel.wait(DM)
    pipes = kernel.pipes_for(iroha, DM)
    pipes.clip_remember("金曜は配信")

    async def slow(adapter, spec, text):
        # LLM の返事を待つ間に、次の発言とピン留めが来る
        AutoLogPipe(char_dir=iroha.root, room_id=DM, char_name="いろは").append_turn(
            user_text="待ってる間の発言", reply_text="はーい", turn_id="t-late")
        ToxicPipes(iroha.root, room_id=DM).clip_remember("待ってる間のピン")
        return json.dumps({"diary": "日記", "current_focus": "# 現在のフォーカス\n"}, ensure_ascii=False)

    monkeypatch.setattr(distill_mod, "one_shot", slow)
    assert await distill_mod.distill(kernel, iroha, DM) is not None
    buf = memory.scratchpad_buffer(iroha, DM)
    assert "待ってる間の発言" in buf and "こんにちは" not in buf
    clips = memory.clipboard_entries(iroha)
    assert len(clips) == 1 and "待ってる間のピン" in clips[0]
    distilled = sorted((iroha.sessions_dir / "archive" / "dm").glob("*.md"))
    assert distilled and "待ってる間の発言" not in memory.archive_buffer(distilled[-1])


# ---------------------------------------------------------------- #8 配布 ZIP は許可リスト

def test_export_share_zip_is_allow_list(tmp_path):
    c = mkchar(tmp_path, "c5")
    root = c.root
    (root / ".sync_conflicts.json").write_text(json.dumps([{"ours": "SECRET DIARY"}]), encoding="utf-8")
    (root / ".sync_backups" / "20260101" / "focus_cache").mkdir(parents=True)
    (root / ".sync_backups" / "20260101" / "focus_cache" / "landmine.md").write_text("bk", encoding="utf-8")
    (root / "focus_cache" / "state.tmp").write_text('{"active_target_person":"realname"}', encoding="utf-8")
    (root / "focus_cache" / "landmine.md").write_text("- learned SECRET", encoding="utf-8")
    (root / "focus_cache" / "associative_routes.json").write_text(
        json.dumps({"routes": [{"file": "long_term_memory/people/realname/diary_log.md"}]}), encoding="utf-8")
    (root / "focus_cache" / "distillation_rule.md").write_text("rule", encoding="utf-8")
    (root / "00_AGENT" / "00_PERSONA_x.md").write_text("persona", encoding="utf-8")
    (root / "00_AGENT" / ".hidden.md").write_text("x", encoding="utf-8")
    (root / "10_SOURCE" / "draft.tmp").write_text("x", encoding="utf-8")
    (root / "ARCHITECTURE_MAP.md").write_text("map", encoding="utf-8")
    (root / "icon.png").write_bytes(b"\x89PNG")
    (root / "notes_private.md").write_text("x", encoding="utf-8")
    _, data = bundles.export_character(root)
    z = zipfile.ZipFile(io.BytesIO(data))
    names = set(z.namelist())
    assert {"c5/character.json", "c5/ARCHITECTURE_MAP.md", "c5/icon.png", "c5/00_AGENT/00_PERSONA_x.md",
            "c5/focus_cache/distillation_rule.md", "c5/focus_cache/state.json",
            "c5/focus_cache/current_focus.md"} <= names
    assert not any("/." in n.replace("c5/long_term_memory/.keep", "") for n in names)
    assert not any(n.endswith(".tmp") for n in names)
    assert "c5/notes_private.md" not in names
    assert "SECRET" not in z.read("c5/focus_cache/landmine.md").decode("utf-8")
    assert json.loads(z.read("c5/focus_cache/associative_routes.json"))["routes"] == []


# ---------------------------------------------------------------- #15 run_cmd 控えの打ち切り

def test_truncated_snapshot_does_not_record_untouched_files(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    for n in ("b.txt", "c.txt", "d.txt", "e.txt"):
        (ws / n).write_text(n, encoding="utf-8")
    store = changes.ChangeStore(tmp_path / "chg")
    orig = changes.snapshot
    monkeypatch.setattr(changes, "snapshot", lambda w, **k: orig(w, max_files=3))
    tc = store.turn("r", "turn1", "c1", ws)
    before = tc.before_cmd()
    shown = sorted(before.files)
    (ws / shown[0]).write_text("changed", encoding="utf-8")  # 両方に載るファイルの変更は控える
    (ws / shown[1]).unlink()  # 消したので、後の見比べでは別のファイルが繰り上がる
    tc.after_cmd(before)
    rec = store.load("turn1")
    assert rec["partial"] and rec["truncated"]
    assert all(f.get("before") is not None for f in rec["files"].values())  # 「新規作成」は控えない
    res = store.revert("turn1")
    assert all((ws / n).exists() for n in ("c.txt", "d.txt", "e.txt") if n != shown[1])
    assert (ws / shown[0]).read_text(encoding="utf-8") == shown[0]
    assert res["done"] == [shown[0]]


def test_revert_refuses_unproven_create_in_legacy_partial_record(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "keep.txt").write_text("old", encoding="utf-8")
    store = changes.ChangeStore(tmp_path / "chg")
    h = store.put_blob(b"old")
    store.save({"turn_id": "t", "room_id": "r", "speaker": "c", "ts": 0, "workspace": str(ws), "partial": True,
                "files": {"keep.txt": {"how": ["run_cmd"], "before": None, "after": h}}, "reverted_at": None})
    res = store.revert("t")
    assert (ws / "keep.txt").exists() and res["refused"] == ["keep.txt"]


# ---------------------------------------------------------------- #16 antigravity は本番 corpus を上書きしない

def _ag():
    spec = importlib.util.spec_from_file_location("antigravity_to_ttl", ROOT / "tools" / "antigravity_to_ttl.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_antigravity_keeps_live_corpus(tmp_path):
    ag = _ag()
    corpus = tmp_path / "corpus"
    (corpus / "aneki").mkdir(parents=True)
    live = corpus / "aneki" / "2026-11.jsonl"
    live.write_text('{"type":"turn","turn_id":"live1"}\n{"type":"turn","turn_id":"agy0"}\n', encoding="utf-8")

    def turn(tid):
        return {"month": "2026-11", "turn_id": tid, "ts": "", "local_hm": "x", "user": "u", "speech": "s",
                "provisional_inner": "", "raw_thinking": "", "had_tools": False}

    out = ag.write_stage1_outputs([turn("agy0"), turn("agy1")], char_dir=tmp_path / "aneki", corpus_dir=corpus,
                                  character_id="aneki", character_name="n")
    assert live.read_text(encoding="utf-8").count("turn_id") == 2 and "live1" in live.read_text(encoding="utf-8")
    side = corpus / "aneki" / "antigravity_2026-11.jsonl"
    assert out["corpus_files"] == [str(side)]
    ids = [json.loads(ln)["turn_id"] for ln in side.read_text(encoding="utf-8").splitlines()]
    assert ids == ["agy1"]  # 本番に前の版で入っていた turn_id は重ねない


# ---------------------------------------------------------------- #17 配布リポは使う時にも弾く

def test_distribution_repo_rejected_at_use_time(tmp_path):
    ud = tmp_path / "ud"
    ud.mkdir()
    (ud / "memory_sync.json").write_text(json.dumps(
        {"characters": {"c11": {"provider": "github", "repo": "someone/Tusk_ToxicLove"}}}), encoding="utf-8")
    assert memtargets.get_target(ud, "character", "c11") is None
    c = mkchar(tmp_path, "c11")
    calls = []

    def fake(endpoint, method="GET", body=None):
        calls.append((method, endpoint))
        return {"private": True}

    with pytest.raises(errors.TTLError) as e:
        memtargets.sync_character(ud, c.root, api=fake, runtime=tmp_path / "rt")
    assert e.value.code == "F223" and "distribution_repo" in e.value.reason
    assert calls == []
    with pytest.raises(errors.TTLError):
        memtargets.sync_character(ud, c.root, api=fake, runtime=tmp_path / "rt",
                                  target={"provider": "github", "repo": "x/tusk_toxiclove"})


# ---------------------------------------------------------------- #18 合流で片方を落とさない

def test_diary_same_heading_different_body_keeps_both():
    a = "# d\n\n## 2026-11-01 10:00（dm）\n\nA側の本文\n"
    b = "# d\n\n## 2026-11-01 10:00（dm）\n\nB側の別の本文\n"
    m, _ = memmerge.merge_markdown_diary(a, b)
    assert "A側" in m and "B側" in m
    m2, st = memmerge.merge_markdown_diary(m, b)  # 2回目は増えない
    assert m2 == m and st["added_sections"] == 0
    # 同じ書き出しで後ろに追記された版は、前の版を含むので置き換え（重ねない）
    longer = a.rstrip("\n") + "\n追記した行\n"
    m3, _ = memmerge.merge_markdown_diary(a, longer)
    assert m3.count("A側の本文") == 1 and "追記した行" in m3


def test_tools_merge_engine_matches_core():
    import merge_engine

    a = "## h\n\nA\n"
    b = "## h\n\nB\n"
    assert merge_engine.merge_markdown_diary(a, b)[0] == memmerge.merge_markdown_diary(a, b)[0]
    assert merge_engine.merge_text("x\nL\n", "x\nR\n") == memmerge.merge_text("x\nL\n", "x\nR\n")


def test_union_text_keeps_repeated_lines():
    o = "## 1日\n- はい\n## 2日\n- 散歩\n"
    t = "## 1日\n- はい\n## 2日\n- 散歩\n## 3日\n- はい\n- 散歩\n"
    u = memgit.union_text("", o, t)
    assert u == t


def test_broken_json_merge_keeps_local():
    out = memgit.merge_bytes("focus_cache/state.json", b'{"a":1}', b'{"a":2}', b'{"a":3,}')
    assert json.loads(out) == {"a": 2}
    out2 = memgit.merge_bytes("focus_cache/state.json", b'{"a":1}', b'{broken', b'{"a":3}')
    assert json.loads(out2) == {"a": 3}  # 手元が壊れていて向こうが読めれば向こう


def test_text_merge_keeps_local_only_lines_and_no_tie_bias(tmp_path):
    merged, decided = memtargets.merge_file("focus_cache/landmine.md", "- A\n- B-local-only\n",
                                            "- A\n- C-remote-only-longer\n")
    assert decided and "B-local-only" in merged and "C-remote-only-longer" in merged
    import gdrive_sync

    class Fake:
        def __init__(self, text):
            self.text = text

        def get_meta(self, fid):
            return {"mimeType": "text/plain", "name": "n"}

        def read_text(self, fid, mime):
            return self.text

        def write_text(self, fid, mime, text):
            self.text = text

    c = mkchar(tmp_path, "g1")
    (c.root / "long_term_memory" / "note.md").write_text("AAAA\n", encoding="utf-8")
    drv = Fake("BBBB\n")
    gdrive_sync.sync_gdrive_character(char_id="g1", char_root=c.root, client=drv, cfg={
        "mappings": [{"file_id": "f", "local_path": "long_term_memory/note.md"}]})
    assert (c.root / "long_term_memory" / "note.md").read_text(encoding="utf-8") == "AAAA\nBBBB\n"
    assert drv.text == "AAAA\nBBBB\n"


# ---------------------------------------------------------------- #19 旧 session_scratchpad.md

def test_migrate_layout_archives_old_scratchpad_as_pending(tmp_path):
    c = mkchar(tmp_path, "c9")
    (c.root / "focus_cache" / "sessions" / "dm.md").write_text("new", encoding="utf-8")
    (c.root / "focus_cache" / "session_scratchpad.md").write_text(
        f"{memory.BUFFER_MARK}\n- undistilled old\n", encoding="utf-8")
    characters.migrate_layout(c)
    assert not (c.root / "focus_cache" / "session_scratchpad.md").exists()
    pending = memory.pending_archives(c, "dm:c9")
    assert len(pending) == 1 and "undistilled old" in memory.archive_buffer(pending[0])


def test_migrate_layout_drops_empty_old_scratchpad(tmp_path):
    c = mkchar(tmp_path, "c10")
    (c.root / "focus_cache" / "sessions" / "dm.md").write_text("new", encoding="utf-8")
    (c.root / "focus_cache" / "session_scratchpad.md").write_text(f"{memory.BUFFER_MARK}\n", encoding="utf-8")
    characters.migrate_layout(c)
    assert not (c.root / "focus_cache" / "session_scratchpad.md").exists()
    assert memory.pending_archives(c, "dm:c10") == []


# ---------------------------------------------------------------- 低

def test_read_memory_bad_line_numbers_do_not_raise(tmp_path):
    c = mkchar(tmp_path)
    (c.root / "long_term_memory" / "x.md").write_text("1\n2\n", encoding="utf-8")
    r = ToxicPipes(c.root).read_memory("long_term_memory/x.md", start_line="a", end_line=None)
    assert r["ok"] and r["start_line"] == 1 and "1: 1" in r["content"]


def test_group_cannot_read_dm_session_or_target_person(tmp_path):
    c = mkchar(tmp_path, "c8")
    (c.root / "focus_cache" / "state.json").write_text(json.dumps({"active_target_person": "hiro"}), encoding="utf-8")
    (c.root / "long_term_memory" / "people" / "hiro").mkdir(parents=True)
    (c.root / "long_term_memory" / "people" / "hiro" / "diary_log.md").write_text("private\n", encoding="utf-8")
    (c.root / "long_term_memory" / "people" / "others").mkdir(parents=True)
    (c.root / "long_term_memory" / "people" / "others" / "note.md").write_text("ok\n", encoding="utf-8")
    sess = c.root / "focus_cache" / "sessions"
    (sess / "dm.md").write_text("dm secret\n", encoding="utf-8")
    (sess / "room_lab.md").write_text("lab\n", encoding="utf-8")
    group = ToxicPipes(c.root, room_id="lab", denied_scopes={"PRIVATE_CORE"})
    assert not group.read_memory("focus_cache/sessions/dm.md")["ok"]
    assert not group.read_memory("long_term_memory/people/hiro/diary_log.md")["ok"]
    assert group.read_memory("focus_cache/sessions/room_lab.md")["ok"]
    assert group.read_memory("long_term_memory/people/others/note.md")["ok"]
    dm = ToxicPipes(c.root, room_id="dm:c8", denied_scopes={"PRIVATE_CORE"})  # 解禁前の個チャは自分の部屋
    assert dm.read_memory("focus_cache/sessions/dm.md")["ok"]
    assert ToxicPipes(c.root, room_id="lab").read_memory("focus_cache/sessions/dm.md")["ok"]


def test_confirm_nickname_adds_private_core_route(tmp_path):
    c = mkchar(tmp_path, "c12")
    (c.root / "focus_cache" / "associative_routes.json").write_text(
        json.dumps({"schema_version": 1, "routes": []}), encoding="utf-8")
    memory.propose_nickname(c, "ひろ")
    memory.confirm_nickname(c, True)
    routes = json.loads((c.root / "focus_cache" / "associative_routes.json").read_text(encoding="utf-8"))["routes"]
    files = {r["file"]: r["scope"] for r in routes}
    assert files["long_term_memory/people/ひろ/diary_log.md"] == "PRIVATE_CORE"
    assert files["long_term_memory/people/ひろ/profile.md"] == "PRIVATE_CORE"


def test_event_state_target_person_and_diary_path_stay_inside(tmp_path):
    c = mkchar(tmp_path, "c6")
    st = memory.merge_event_state(c, {"active_target_person": "C:"})
    assert st["active_target_person"] == "C"
    for bad in ("C:", "..", "a/../../b", 'x<>:"|?*y', "CON"):
        p = memory.diary_path(c, bad).resolve()
        assert c.root.resolve() in p.parents


def test_broken_local_character_json_is_handled(tmp_path):
    ud = tmp_path / "ud"
    ud.mkdir()
    c = mkchar(tmp_path, "c13")
    drive = tmp_path / "Drive"
    (drive / "c13").mkdir(parents=True)
    (drive / "c13" / "character.json").write_text(json.dumps({"character_id": "c13", "display_name": "x"}),
                                                  encoding="utf-8")
    (c.root / "character.json").write_text("{broken", encoding="utf-8")
    memtargets.set_persona_sync_config(ud, "c13", {"mode": "pull", "provider": "drive", "path": str(drive)})
    with pytest.raises(errors.TTLError) as e:
        memtargets.sync_persona(ud, c.root, runtime=tmp_path / "rt")
    assert e.value.code == "F222" and "invalid_local_json" in e.value.reason


def test_gdrive_sync_rejects_escaping_local_path_and_non_dict_state(tmp_path, monkeypatch):
    import gdrive_sync

    class Fake:
        def get_meta(self, fid):
            return {"mimeType": "application/json", "name": "n"}

        def read_text(self, fid, mime):
            return "[1, 2]"

        def write_text(self, fid, mime, text):
            raise AssertionError("書かない")

    c = mkchar(tmp_path, "g2")
    res = gdrive_sync.sync_gdrive_character(char_id="g2", char_root=c.root, client=Fake(), cfg={"mappings": [
        {"file_id": "a", "local_path": "../outside.md"},
        {"file_id": "b", "local_path": str(tmp_path / "abs.md")},
        {"file_id": "c", "local_path": "focus_cache/state.json", "kind": "state_json"},
    ]})
    acts = [a["action"] for a in res["actions"]]
    assert acts == ["skip_unsafe_local_path", "skip_unsafe_local_path", "skip_invalid_json"]
    assert not (tmp_path / "outside.md").exists()
    monkeypatch.delenv("TTL_GDRIVE_TOKEN", raising=False)
    monkeypatch.setenv("TTL_HOME", str(tmp_path / "home"))
    assert gdrive_sync.resolve_token_path({}) == tmp_path / "home" / "google" / "token.json"
