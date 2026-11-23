"""TTL 用 GitHub 限定ゲートウェイ（資格情報隔離・許可リポ固定・破壊操作禁止）。

許可アクション：
* repo-info   : リポジトリ概要の読み取り
* pr-list     : PR 一覧の読み取り
* issue-list  : Issue 一覧の読み取り
* issue-create: Issue 作成（policy.github.allow_write=true 必須）
* pr-create   : PR 作成（policy.github.allow_write=true 必須、保護ブランチ起点禁止）

delete / secret / force-push / 任意 gh api は設計上そもそも実装しない。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from .common import GatewayPolicyError, append_audit, load_policy, redact_text

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")
ALLOWED_STATES = {"open", "closed", "all"}

Runner = Callable[[list[str]], tuple[int, str, str]]


def _default_runner(cmd: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    return proc.returncode, proc.stdout, proc.stderr


def _check_repo(repo: str, cfg: dict[str, Any]) -> str:
    if not REPO_RE.fullmatch(repo or ""):
        raise GatewayPolicyError(f"invalid_repo_format:{repo}")
    allowed = {str(r).strip() for r in (cfg.get("allowed_repos") or []) if str(r).strip()}
    if repo not in allowed:
        raise GatewayPolicyError(f"repo_not_allowed:{repo}")
    return repo


def _check_branch(branch: str, *, label: str) -> str:
    if not BRANCH_RE.fullmatch(branch or "") or ".." in branch or branch.startswith("-"):
        raise GatewayPolicyError(f"invalid_{label}_branch:{branch}")
    return branch


def execute_github_action(
    policy: dict[str, Any],
    action: str,
    *,
    repo: str,
    state: str = "open",
    limit: int = 20,
    title: str = "",
    body: str = "",
    base: str = "",
    head: str = "",
    runner: Runner = _default_runner,
) -> dict[str, Any]:
    cfg = dict(policy.get("github") or {})
    audit = policy.get("audit_log")
    try:
        target = _check_repo(repo, cfg)
        lim = max(1, min(100, int(limit)))
        if action == "repo-info":
            cmd = ["gh", "repo", "view", target, "--json", "nameWithOwner,isPrivate,defaultBranchRef,url"]
        elif action == "pr-list":
            if state not in ALLOWED_STATES:
                raise GatewayPolicyError(f"invalid_state:{state}")
            cmd = ["gh", "pr", "list", "--repo", target, "--state", state, "--limit", str(lim),
                   "--json", "number,title,state,headRefName,baseRefName,url"]
        elif action == "issue-list":
            if state not in ALLOWED_STATES:
                raise GatewayPolicyError(f"invalid_state:{state}")
            cmd = ["gh", "issue", "list", "--repo", target, "--state", state, "--limit", str(lim),
                   "--json", "number,title,state,url"]
        elif action == "issue-create":
            if not cfg.get("allow_write"):
                raise GatewayPolicyError("github_write_disabled_by_policy")
            if not title.strip():
                raise GatewayPolicyError("title_required")
            cmd = ["gh", "issue", "create", "--repo", target, "--title", title.strip(), "--body", body]
        elif action == "pr-create":
            if not cfg.get("allow_write"):
                raise GatewayPolicyError("github_write_disabled_by_policy")
            if not title.strip():
                raise GatewayPolicyError("title_required")
            base_b = _check_branch(base, label="base")
            head_b = _check_branch(head, label="head")
            protected = set(cfg.get("protected_branches") or ["main", "master"])
            if head_b in protected:
                raise GatewayPolicyError(f"protected_head_branch_denied:{head_b}")
            cmd = ["gh", "pr", "create", "--repo", target, "--base", base_b, "--head", head_b,
                   "--title", title.strip(), "--body", body]
        else:
            raise GatewayPolicyError(f"action_not_allowed:{action}")

        rc, stdout, stderr = runner(cmd)
        if rc != 0:
            err = redact_text(stderr or stdout).strip()
            append_audit(audit, gateway="github", action=action, target=target, ok=False, detail=err)
            return {"ok": False, "action": action, "repo": target, "error": err}

        out_text = redact_text(stdout).strip()
        try:
            data: Any = json.loads(out_text) if out_text else {}
        except json.JSONDecodeError:
            data = {"text": out_text}
        append_audit(audit, gateway="github", action=action, target=target, ok=True, detail="ok")
        return {"ok": True, "action": action, "repo": target, "data": data}
    except GatewayPolicyError as exc:
        append_audit(audit, gateway="github", action=action, target=repo or "-", ok=False, detail=str(exc))
        raise


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="TTL isolated GitHub gateway")
    parser.add_argument("--policy", help="Path to gateway policy JSON (or set TTL_GATEWAY_POLICY)")
    parser.add_argument("action", choices=["repo-info", "pr-list", "issue-list", "issue-create", "pr-create"])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--state", default="open")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--title", default="")
    parser.add_argument("--body", default="")
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="")
    args = parser.parse_args(argv)
    try:
        policy = load_policy(args.policy)
        res = execute_github_action(
            policy,
            args.action,
            repo=args.repo,
            state=args.state,
            limit=args.limit,
            title=args.title,
            body=args.body,
            base=args.base,
            head=args.head,
        )
    except GatewayPolicyError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
