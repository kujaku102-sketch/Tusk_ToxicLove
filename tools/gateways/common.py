"""TTL 外部サービス用ゲートウェイの共通基盤（ポリシー検証・パス保護・監査ログ）。

TTL コア本体には資格情報を持たせず、この外側ラッパー層で
「許可リポジトリ / 許可フォルダID / 破壊的操作の物理排除 / JSONL監査ログ」を強制する。
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

DENIED_SEGMENTS = {".git", ".env", "secrets", "credentials", "truststore", "__pycache__"}
DENIED_NAMES = {"token.json", "credentials.json", "developer.key.json", "id_rsa", "id_ed25519"}
DENIED_SUFFIXES = {".pem", ".pfx", ".p12", ".key"}
_TOKEN_RE = re.compile(r"(gh[pousr]_[A-Za-z0-9_]{10,}|ya29\.[A-Za-z0-9._-]{15,}|AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9_-]{16,})")


class GatewayPolicyError(Exception):
    """ポリシー違反・禁止操作・パス境界違反。"""


def redact_text(text: str) -> str:
    return _TOKEN_RE.sub("[REDACTED]", text or "")


def is_secret_path(path: Path) -> bool:
    parts = [p.lower() for p in path.parts]
    for part in parts:
        if part in DENIED_SEGMENTS:
            return True
        if part.startswith(".env.") and not part.endswith((".example", ".sample", ".template")):
            return True
    if parts:
        name = parts[-1]
        if name in DENIED_NAMES or Path(name).suffix in DENIED_SUFFIXES:
            return True
    return False


def safe_subpath(root: Path, rel: str) -> Path:
    """root の外へ出るパスと秘密ファイルへのアクセスを拒否する。"""
    if not rel or not str(rel).strip():
        raise GatewayPolicyError("path_empty")
    base = root.resolve()
    cand = Path(rel)
    if cand.is_absolute():
        raise GatewayPolicyError(f"absolute_path_denied:{rel}")
    target = (base / cand).resolve()
    if target != base and base not in target.parents:
        raise GatewayPolicyError(f"path_escape_denied:{rel}")
    if is_secret_path(target.relative_to(base)):
        raise GatewayPolicyError(f"secret_path_denied:{rel}")
    return target


DEFAULT_POLICY = Path.home() / ".ttl_gateway" / "policy.json"


def policy_path() -> Path:
    """ポリシーの置き場。呼ぶ側（AI の run_cmd）が引数で選べないよう、環境変数か決まった場所だけを見る。"""
    raw = os.environ.get("TTL_GATEWAY_POLICY", "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_POLICY


def load_policy(path: Optional[str | Path] = None, *, cwd: Optional[Path] = None) -> dict[str, Any]:
    """ポリシーを読む。path は Python から直接呼ぶ時（テストなど）だけ。CLI からは渡せない。

    今いるフォルダ（＝ run_cmd のワークスペース）の中にあるポリシーは、AI が書き換えられるので断る。
    """
    p = Path(path) if path else policy_path()
    if not p.is_file():
        raise GatewayPolicyError(f"policy_not_found:{p} (置き場は {DEFAULT_POLICY} か TTL_GATEWAY_POLICY)")
    here = (cwd or Path.cwd()).resolve()
    rp = p.resolve()
    if rp == here or here in rp.parents:
        raise GatewayPolicyError("policy_inside_workspace_denied (ワークスペースの外に置く)")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise GatewayPolicyError("policy_must_be_json_object")
    return data


def append_audit(
    audit_path: Optional[str | Path],
    *,
    gateway: str,
    action: str,
    target: str,
    ok: bool,
    detail: str = "",
) -> None:
    if not audit_path:
        return
    p = Path(audit_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "gateway": gateway,
        "action": action,
        "target": target,
        "ok": ok,
        "detail": redact_text(detail)[:300],
    }
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
