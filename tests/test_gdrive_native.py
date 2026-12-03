"""Google Drive ネイティブ記憶同期（gdrive_native.py）と M632 抑制のテスト。"""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path

from ttl import errors, gdrive_native, memtargets


class _FakeDriveClient:
    def __init__(self, docs: dict[str, str], mimes: dict[str, str] | None = None):
        self.docs = dict(docs)
        self.mimes = dict(mimes or {})
        self.writes: list[tuple[str, str, str]] = []

    def get_meta(self, fid: str):
        return {"id": fid, "name": f"{fid}.md", "mimeType": self.mimes.get(fid, gdrive_native.GDOC_MIME)}

    def read_text(self, fid: str, mime: str) -> str:
        return self.docs[fid]

    def write_text(self, fid: str, mime: str, text: str) -> None:
        self.writes.append((fid, mime, text))
        self.docs[fid] = text


def test_gdrive_native_diary_union_and_pull_only(tmp_path: Path):
    user_data = tmp_path / "user"
    char_root = user_data / "characters" / "hiro_personal"
    (char_root / "long_term_memory" / "people" / "プロデューサー").mkdir(parents=True)
    main_diary = char_root / "long_term_memory" / "diary_log.md"
    main_diary.write_text("# 日記\n\n## 2026-11-23\n\nローカルの記録。\n", encoding="utf-8")
    extra_diary = char_root / "long_term_memory" / "people" / "プロデューサー" / "diary_log.md"
    extra_diary.write_text("## 2026-11-28\n\nTTL蒸留で増えた記憶。\n", encoding="utf-8")

    drv = _FakeDriveClient({
        "fid_diary": "# 日記\n\n## 2026-11-24\n\nDrive側の記録。\n",
        "fid_ro": "# 参照専用\n\n最新版。\n",
    })
    target = {
        "provider": "gdrive",
        "mappings": [
            {
                "file_id": "fid_diary",
                "local_path": "long_term_memory/diary_log.md",
                "extra_local_sources": ["long_term_memory/people/プロデューサー/diary_log.md"],
                "kind": "diary_union",
            },
            {
                "file_id": "fid_ro",
                "local_path": "long_term_memory/ref.md",
                "kind": "pull_only",
            },
        ],
    }

    res = memtargets.sync_character(user_data, char_root, target=target, gdrive_client=drv)
    assert res["result"] == "merged"
    assert "long_term_memory/diary_log.md" in res["pulled"]
    assert "long_term_memory/ref.md" in res["pulled"]
    assert res["pushed"] == ["long_term_memory/diary_log.md"]
    merged = main_diary.read_text(encoding="utf-8")
    assert "ローカルの記録。" in merged and "Drive側の記録。" in merged and "TTL蒸留で増えた記憶。" in merged
    assert list((char_root / ".sync_backups").rglob("diary_log.md"))

    # 2回目は差分ゼロで up_to_date
    res2 = memtargets.sync_character(user_data, char_root, target=target, gdrive_client=drv)
    assert res2["result"] == "up_to_date" and not res2["pulled"] and not res2["pushed"]


def test_gdrive_rest_client_refreshes_on_401(tmp_path: Path):
    tok = tmp_path / "token.json"
    tok.write_text(json.dumps({
        "token": "stale_tok",
        "refresh_token": "ref_123",
        "client_id": "cid",
        "client_secret": "csec",
        "token_uri": "https://oauth2.googleapis.com/token",
        "expiry": "2099-01-01T00:00:00Z",
    }), encoding="utf-8")

    calls: list[tuple[str, str]] = []

    def fake_opener(req, timeout):
        url = req.full_url
        auth = req.headers.get("Authorization", "")
        calls.append((req.get_method(), url))
        if "oauth2.googleapis.com" in url:
            return json.dumps({"access_token": "fresh_tok", "expires_in": 3600}).encode("utf-8")
        if auth == "Bearer stale_tok":
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
        return json.dumps({"id": "f1", "name": "n", "mimeType": "text/plain"}).encode("utf-8")

    cli = gdrive_native.GDriveRestClient(tok, opener=fake_opener)
    meta = cli.get_meta("f1")
    assert meta["id"] == "f1"
    assert any("oauth2.googleapis.com" in u for _, u in calls)
    saved = json.loads(tok.read_text(encoding="utf-8"))
    assert saved["token"] == "fresh_tok"


def test_external_gdrive_fallback_logs_m232_only_once(tmp_path: Path):
    log = tmp_path / "issues.log"
    errors.configure(log)
    memtargets._EXTERNAL_NOTED.clear()
    user_data = tmp_path / "user"
    char_root = user_data / "characters" / "hiro_missing_tok"
    char_root.mkdir(parents=True)
    target = {
        "provider": "gdrive",
        "token_path": str(tmp_path / "does_not_exist.json"),
        "mappings": [{"file_id": "x", "local_path": "long_term_memory/diary_log.md"}],
    }
    try:
        r1 = memtargets.sync_character(user_data, char_root, target=target)
        r2 = memtargets.sync_character(user_data, char_root, target=target)
        assert r1["result"] == "external" and r2["result"] == "external"
        lines = [ln for ln in log.read_text(encoding="utf-8").splitlines() if "code=M632" in ln]
        assert len(lines) == 1
    finally:
        errors.configure(None)


def test_gdrive_native_plain_text_keeps_both_sides(tmp_path: Path):
    """日記以外の文字ファイルは長い方を採らず、手元にしか無い行も向こうにしか無い行も残す（監査 2026-12-04 #18）。"""
    user_data = tmp_path / "user"
    char_root = user_data / "characters" / "hiro_personal"
    lm = char_root / "focus_cache" / "landmine.md"
    lm.parent.mkdir(parents=True)
    lm.write_text("# 地雷\n- 手元だけの行\n", encoding="utf-8")
    drv = _FakeDriveClient({"fid_lm": "# 地雷\n- 向こうだけのとても長い行ですよ\n"})
    target = {"provider": "gdrive", "mappings": [{"file_id": "fid_lm", "local_path": "focus_cache/landmine.md"}]}

    memtargets.sync_character(user_data, char_root, target=target, gdrive_client=drv)
    local = lm.read_text(encoding="utf-8")
    assert "手元だけの行" in local and "向こうだけのとても長い行ですよ" in local
    assert "手元だけの行" in drv.docs["fid_lm"] and "向こうだけのとても長い行ですよ" in drv.docs["fid_lm"]
