"""設計1（GitHub / Google Drive 隔離ゲートウェイ）と設計2（ワークスペース多段境界）のテスト。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

# tools/gateways は TTL コアの外側ラッパー層（sys.path にリポルートを足してテスト）
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.gateways.common import GatewayPolicyError
from tools.gateways.ttl_gdrive_gw import execute_gdrive_action
from tools.gateways.ttl_gh_gw import execute_github_action
from ttl.adapters import ToolCall
from ttl.tools import ToolContext, Toolbox


# ---------------------------------------------------------------- 設計1: GitHub Gateway


def test_github_gateway_allowlist_and_audit(tmp_path):
    audit_log = tmp_path / "audit.jsonl"
    policy = {
        "audit_log": str(audit_log),
        "github": {
            "allowed_repos": ["kujaku102-sketch/Tusk_ToxicLove"],
            "allow_write": False,
            "protected_branches": ["main", "master"],
        },
    }
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str]) -> tuple[int, str, str]:
        calls.append(cmd)
        return 0, json.dumps([{"number": 28, "title": "PR #28", "state": "MERGED"}]), ""

    res = execute_github_action(policy, "pr-list", repo="kujaku102-sketch/Tusk_ToxicLove", runner=fake_runner)
    assert res["ok"] is True and res["data"][0]["number"] == 28
    assert calls[0][:4] == ["gh", "pr", "list", "--repo"]

    # 許可外リポジトリは拒否され、監査ログにも残る
    with pytest.raises(GatewayPolicyError, match="repo_not_allowed"):
        execute_github_action(policy, "pr-list", repo="other/secret-repo", runner=fake_runner)

    # write 無効時は作成系を拒否
    with pytest.raises(GatewayPolicyError, match="github_write_disabled_by_policy"):
        execute_github_action(policy, "issue-create", repo="kujaku102-sketch/Tusk_ToxicLove", title="test", runner=fake_runner)

    rows = [json.loads(line) for line in audit_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 3 and rows[0]["ok"] is True and rows[1]["ok"] is False and rows[2]["ok"] is False


def test_github_gateway_write_guards_and_token_redaction(tmp_path):
    audit_log = tmp_path / "audit.jsonl"
    policy = {
        "audit_log": str(audit_log),
        "github": {
            "allowed_repos": ["kujaku102-sketch/Tusk_ToxicLove"],
            "allow_write": True,
            "protected_branches": ["main", "master"],
        },
    }

    def runner_ok(cmd: list[str]) -> tuple[int, str, str]:
        return 0, "https://github.com/kujaku102-sketch/Tusk_ToxicLove/pull/99", ""

    # 保護ブランチを head にした PR 作成は拒否
    with pytest.raises(GatewayPolicyError, match="protected_head_branch_denied"):
        execute_github_action(
            policy, "pr-create", repo="kujaku102-sketch/Tusk_ToxicLove",
            base="main", head="main", title="bad", runner=runner_ok,
        )

    # 通常ブランチなら通る
    ok = execute_github_action(
        policy, "pr-create", repo="kujaku102-sketch/Tusk_ToxicLove",
        base="main", head="feat/webhook", title="add webhook", runner=runner_ok,
    )
    assert ok["ok"] is True

    # 出力にトークンらしき文字列が混ざっても伏せ字にする
    def runner_leaky(cmd: list[str]) -> tuple[int, str, str]:
        return 1, "", "auth failed with ghp_1234567890abcdefghij"

    fail = execute_github_action(policy, "repo-info", repo="kujaku102-sketch/Tusk_ToxicLove", runner=runner_leaky)
    assert fail["ok"] is False
    assert "ghp_" not in fail["error"] and "[REDACTED]" in fail["error"]


# ---------------------------------------------------------------- 設計1: Google Drive Gateway


class _FakeDrive:
    def __init__(self):
        self.uploaded: list[tuple[str, str]] = []

    def list_files(self, folder_id: str, *, query: str = "", limit: int = 30) -> list[dict[str, Any]]:
        files = [
            {"id": "file_ok_12345", "name": "★ルールブック.md", "parents": [folder_id]},
            {"id": "file_note_6789", "name": "memo.txt", "parents": [folder_id]},
        ]
        return [f for f in files if not query or query in f["name"]]

    def get_file_meta(self, file_id: str) -> dict[str, Any]:
        if file_id == "file_ok_12345":
            return {"id": file_id, "name": "★ルールブック.md", "parents": ["folder_allowed_123"]}
        return {"id": file_id, "name": "secret.txt", "parents": ["folder_other_999"]}

    def download_bytes(self, file_id: str) -> bytes:
        return b"rulebook-body"

    def upload_file(self, folder_id: str, src_path: Path, name: str) -> dict[str, Any]:
        self.uploaded.append((folder_id, name))
        return {"id": "up_1", "name": name}


def test_gdrive_gateway_folder_isolation_and_safe_paths(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    audit_log = tmp_path / "gd_audit.jsonl"
    policy = {
        "audit_log": str(audit_log),
        "gdrive": {
            "allowed_folder_ids": ["folder_allowed_123"],
            "allow_upload": False,
            "inbox_dir": "inbox",
        },
    }
    drv = _FakeDrive()

    listed = execute_gdrive_action(policy, "list", folder_id="folder_allowed_123", workspace_root=ws, client=drv)
    assert listed["ok"] is True and len(listed["files"]) == 2

    searched = execute_gdrive_action(policy, "search", folder_id="folder_allowed_123", query="★", workspace_root=ws, client=drv)
    assert len(searched["files"]) == 1

    # 許可フォルダ内のファイルは ws/inbox/ に安全保存される
    dl = execute_gdrive_action(
        policy, "download", folder_id="folder_allowed_123", file_id="file_ok_12345",
        dest="rulebook.md", workspace_root=ws, client=drv,
    )
    assert dl["ok"] is True and dl["saved"] == "inbox/rulebook.md"
    assert (ws / "inbox" / "rulebook.md").read_bytes() == b"rulebook-body"

    # 許可外フォルダ ID は拒否
    with pytest.raises(GatewayPolicyError, match="folder_not_allowed"):
        execute_gdrive_action(policy, "list", folder_id="folder_other_999", workspace_root=ws, client=drv)

    # 親が許可フォルダ外の file_id は download 拒否
    with pytest.raises(GatewayPolicyError, match="file_outside_allowed_folder"):
        execute_gdrive_action(
            policy, "download", folder_id="folder_allowed_123", file_id="file_foreign_999",
            workspace_root=ws, client=drv,
        )

    # パストラバーサルと秘密ファイル名への保存は拒否
    with pytest.raises(GatewayPolicyError, match="path_escape_denied"):
        execute_gdrive_action(
            policy, "download", folder_id="folder_allowed_123", file_id="file_ok_12345",
            dest="../escape.txt", workspace_root=ws, client=drv,
        )
    with pytest.raises(GatewayPolicyError, match="secret_path_denied"):
        execute_gdrive_action(
            policy, "download", folder_id="folder_allowed_123", file_id="file_ok_12345",
            dest="token.json", workspace_root=ws, client=drv,
        )

    # allow_upload=False は拒否
    (ws / "out.md").write_text("hello", encoding="utf-8")
    with pytest.raises(GatewayPolicyError, match="gdrive_upload_disabled_by_policy"):
        execute_gdrive_action(policy, "upload", folder_id="folder_allowed_123", src="out.md", workspace_root=ws, client=drv)

    # allow_upload=True でも秘密ファイルはアップロード拒否
    policy["gdrive"]["allow_upload"] = True
    (ws / ".env").write_text("SECRET=123", encoding="utf-8")
    with pytest.raises(GatewayPolicyError, match="secret_path_denied"):
        execute_gdrive_action(policy, "upload", folder_id="folder_allowed_123", src=".env", workspace_root=ws, client=drv)

    up = execute_gdrive_action(policy, "upload", folder_id="folder_allowed_123", src="out.md", workspace_root=ws, client=drv)
    assert up["ok"] is True and drv.uploaded == [("folder_allowed_123", "out.md")]


# ---------------------------------------------------------------- 設計2: Workspace Multi-Zone Boundary


async def test_workspace_zones_isolated_per_room_and_secret_paths_denied(kernel, tmp_path):
    ws_b = tmp_path / "zone2_project_b"
    ws_b.mkdir()
    (ws_b / "spec.md").write_text("zone2-only", encoding="utf-8")
    (ws_b / "token.json").write_text('{"access_token":"ya29.secret"}', encoding="utf-8")

    # Zone 2 を名前付き登録して専用部屋にだけ紐づける
    roots = kernel.add_workspace("project_b", str(ws_b))
    assert "project_b" in roots
    room_b = kernel.rooms.create_group("work_b", "作業B", ["nanakiba_iroha"], purpose="work", model="work")
    await kernel.update_room(room_b.room_id, {"workspace": "project_b"})

    char = kernel.registry.get("nanakiba_iroha")
    assert char is not None

    # 既定部屋（Zone 1）からは Zone 2 の絶対パスを触れない（F042）
    tb_default = Toolbox(ToolContext(character=char, room_id="dm:nanakiba_iroha", workspace=kernel.workspace_for(kernel.rooms.get("dm:nanakiba_iroha"))))
    r_escape = await tb_default.run(ToolCall("c1", "read_artifact", {"path": str(ws_b / "spec.md")}))
    assert r_escape.is_error and "F042" in r_escape.content

    # 作業部屋 B（Zone 2）からは spec.md を読めるが token.json は F700 で拒否される
    tb_b = Toolbox(ToolContext(character=char, room_id=room_b.room_id, workspace=kernel.workspace_for(kernel.rooms.get(room_b.room_id))))
    r_ok = await tb_b.run(ToolCall("c2", "read_artifact", {"path": "spec.md"}))
    assert not r_ok.is_error and "zone2-only" in r_ok.content

    r_secret = await tb_b.run(ToolCall("c3", "read_artifact", {"path": "token.json"}))
    assert r_secret.is_error and "F700" in r_secret.content


def test_gdrive_gateway_credentials_dir_has_no_pc_specific_default(monkeypatch, tmp_path):
    """資格情報フォルダの既定に PC 固有の絶対パスを使わない（監査 2026-12-04）。"""
    from tools.gateways import ttl_gdrive_gw as gw

    monkeypatch.delenv("TTL_GDRIVE_CREDENTIALS_DIR", raising=False)
    assert gw.credentials_dir({}) == gw.Path.home() / ".ttl_gateway" / "google"
    monkeypatch.setenv("TTL_GDRIVE_CREDENTIALS_DIR", str(tmp_path))
    assert gw.credentials_dir({}) == tmp_path
    assert gw.credentials_dir({"credentials_dir": str(tmp_path / "x")}) == tmp_path / "x"
