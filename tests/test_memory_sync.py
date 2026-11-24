"""tools/memory_sync（GitHub / Google Drive 非破壊記憶同期）の単体テスト。"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

import pytest

SYNC_DIR = Path(__file__).resolve().parents[1] / "tools" / "memory_sync"
if str(SYNC_DIR) not in sys.path:
    sys.path.insert(0, str(SYNC_DIR))

import gdrive_sync
import github_sync
import merge_engine


def test_merge_markdown_diary_unions_without_deleting_or_duplicating():
    remote = "# 日記\n\n## 2026-11-23\n\nドライブ側の記録A。\n\n## 2026-11-24\n\nドライブ側の記録B。\n"
    local = "# 日記\n\n## 2026-11-23\n\nドライブ側の記録A。\n"
    ttl_extra = "# 広の日記\n\n## 2026-11-24 00:30（dm:hiro_personal）\n\nTTLで話した1/2の記憶。\n"

    merged, stats = merge_engine.merge_markdown_diary(remote, local, extra_incoming_texts=[ttl_extra])
    assert "ドライブ側の記録A。" in merged
    assert "ドライブ側の記録B。" in merged
    assert "TTLで話した1/2の記憶。" in merged
    assert merged.count("## 2026-11-23") == 1
    assert stats["added_sections"] == 1

    # Re-merging is idempotent (0 new additions)
    merged2, stats2 = merge_engine.merge_markdown_diary(merged, local, extra_incoming_texts=[ttl_extra])
    assert stats2["added_sections"] == 0
    assert merged2 == merged


def test_merge_state_json_preserves_newer_values_and_cumulative_flags():
    local = {
        "affection": 0.72,
        "private_mode_unlocked": True,
        "events_cleared": ["intro_tuskbatch"],
        "last_updated_iso": "2026-11-24T01:00:00+09:00",
        "last_chat_time": 1000,
    }
    remote = {
        "affection": 0.80,
        "private_mode_unlocked": False,
        "events_cleared": ["name_unlock"],
        "last_updated_iso": "2026-11-24T02:00:00+09:00",
        "last_chat_time": 2000,
    }
    merged, changed = merge_engine.merge_state_json(local, remote)
    assert changed is True
    assert merged["affection"] == 0.80
    assert merged["private_mode_unlocked"] is True
    assert set(merged["events_cleared"]) == {"intro_tuskbatch", "name_unlock"}
    assert merged["last_chat_time"] == 2000


def test_github_sync_rejects_public_and_distribution_repos(tmp_path: Path):
    with pytest.raises(ValueError, match="distribution"):
        github_sync.sync_github_character(
            char_id="nanakiba_tasko",
            char_root=tmp_path,
            cfg={"repo": "owner/Tusk_ToxicLove"},
            gh_api=lambda ep, **kw: {"private": True},
        )
    with pytest.raises(ValueError, match="public"):
        github_sync.sync_github_character(
            char_id="nanakiba_tasko",
            char_root=tmp_path,
            cfg={"repo": "owner/PublicRepo"},
            gh_api=lambda ep, **kw: {"private": False},
        )


def test_github_sync_scopes_memory_only_and_merges_diary(tmp_path: Path):
    (tmp_path / "long_term_memory" / "people" / "せんせー").mkdir(parents=True)
    (tmp_path / "focus_cache" / "sessions").mkdir(parents=True)
    (tmp_path / "focus_cache" / "sessions" / "dm.md").write_text("端末固有メモ", encoding="utf-8")
    local_diary = tmp_path / "long_term_memory" / "people" / "せんせー" / "diary_log.md"
    local_diary.write_text("# 日記\n\n## 2026-11-24 TTL\n\nTTLでの会話。\n", encoding="utf-8")

    remote_files: dict[str, str] = {
        "long_term_memory/people/せんせー/diary_log.md": "# 日記\n\n## 2026-11-23 GitHub\n\nリポ側の会話。\n",
        "long_term_memory/projects/new_note.md": "新しいノート",
        "scripts/dev_only.py": "print('dev')",
    }
    puts: list[tuple[str, str]] = []

    def fake_gh(ep: str, *, method: str = "GET", body: Any = None) -> dict[str, Any]:
        if ep == "repos/o/Nanakiba-Tasko":
            return {"private": True}
        if "git/trees/" in ep:
            return {
                "tree": [
                    {"type": "blob", "path": p, "sha": github_sync._git_blob_sha(txt.encode("utf-8"))}
                    for p, txt in remote_files.items()
                ]
            }
        if method == "GET" and "/contents/" in ep:
            path = ep.split("/contents/", 1)[1].split("?", 1)[0]
            txt = remote_files[path]
            return {
                "sha": "sha-" + path,
                "content": base64.b64encode(txt.encode("utf-8")).decode("ascii"),
            }
        if method == "PUT" and "/contents/" in ep:
            path = ep.split("/contents/", 1)[1]
            decoded = base64.b64decode(body["content"]).decode("utf-8")
            puts.append((path, decoded))
            remote_files[path] = decoded
            return {"content": {"sha": "new-sha"}}
        raise AssertionError(f"unexpected call: {method} {ep}")

    res = github_sync.sync_github_character(
        char_id="nanakiba_tasko",
        char_root=tmp_path,
        cfg={"repo": "o/Nanakiba-Tasko", "branch": "main"},
        mode="sync",
        dry_run=False,
        gh_api=fake_gh,
    )
    assert res["private"] is True
    # Dev script was NOT pulled, sessions/dm.md was NOT pushed
    assert not (tmp_path / "scripts" / "dev_only.py").exists()
    assert not any("sessions/" in p for p, _ in puts)
    # New memory note pulled
    assert (tmp_path / "long_term_memory" / "projects" / "new_note.md").read_text(encoding="utf-8") == "新しいノート"
    # Diary merged both ways without loss + backup created
    merged_local = local_diary.read_text(encoding="utf-8")
    assert "リポ側の会話。" in merged_local and "TTLでの会話。" in merged_local
    assert any("TTLでの会話。" in txt and "リポ側の会話。" in txt for p, txt in puts if p.endswith("diary_log.md"))
    assert list((tmp_path / ".sync_backups").rglob("diary_log.md"))


def test_gdrive_sync_diary_union_and_dry_run(tmp_path: Path):
    (tmp_path / "long_term_memory" / "people" / "プロデューサー").mkdir(parents=True)
    main_diary = tmp_path / "long_term_memory" / "diary_log.md"
    main_diary.write_text("# 広の日記\n\n## 2026-11-23\n\n昨日の記憶。\n", encoding="utf-8")
    extra_diary = tmp_path / "long_term_memory" / "people" / "プロデューサー" / "diary_log.md"
    extra_diary.write_text("# 広の日記\n\n## 2026-11-24 00:30\n\nTTLでの1/2トーク。\n", encoding="utf-8")

    class FakeDrive:
        def __init__(self):
            self.docs = {
                "doc-diary": "# 広の日記\n\n## 2026-11-23\n\n昨日の記憶。\n\n## 2026-11-24\n\nDrive側の最新記憶。\n",
            }
            self.writes: list[tuple[str, str]] = []

        def get_meta(self, fid: str):
            return {"id": fid, "name": "diary_log.md", "mimeType": gdrive_sync.GDOC_MIME}

        def read_text(self, fid: str, mime: str) -> str:
            return self.docs[fid]

        def write_text(self, fid: str, mime: str, text: str) -> None:
            self.writes.append((fid, text))
            self.docs[fid] = text

    drv = FakeDrive()
    cfg = {
        "folder_id": "HIRO",
        "mappings": [
            {
                "file_id": "doc-diary",
                "local_path": "long_term_memory/diary_log.md",
                "extra_local_sources": ["long_term_memory/people/プロデューサー/diary_log.md"],
                "kind": "diary_union",
            }
        ],
    }

    # Dry-run touches nothing
    res_dry = gdrive_sync.sync_gdrive_character(
        char_id="hiro_personal", char_root=tmp_path, cfg=cfg, mode="sync", dry_run=True, client=drv
    )
    assert not drv.writes
    assert len(res_dry["actions"]) == 2
    assert "Drive側の最新記憶。" not in main_diary.read_text(encoding="utf-8")

    # Live sync merges both ways
    res_live = gdrive_sync.sync_gdrive_character(
        char_id="hiro_personal", char_root=tmp_path, cfg=cfg, mode="sync", dry_run=False, client=drv
    )
    assert len(drv.writes) == 1
    assert "TTLでの1/2トーク。" in drv.docs["doc-diary"]
    assert "Drive側の最新記憶。" in main_diary.read_text(encoding="utf-8")
    assert "TTLでの1/2トーク。" in main_diary.read_text(encoding="utf-8")
    assert len(res_live["actions"]) == 2
