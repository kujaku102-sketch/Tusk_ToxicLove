"""TTL 外部エージェントブリッジ（v0.1: agy CLI 非同期ワーカー）。

TTL の WebSocket (/ws) から user.message を購読し、文豪の明示トリガー
（@agy <依頼> / @agy --new <依頼> / @agy --reply <依頼>）だけを拾って
agy CLI を非同期実行し、結果を /api/ext/event (type=agent_message) で
元のグループへ返す。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

_TRIGGER_RE = re.compile(r"^\s*@(?P<agent>agy)\b(?P<rest>.*)$", re.DOTALL | re.IGNORECASE)
_ALLOWED_MODES = ("plan", "accept-edits", "auto")


@dataclass(frozen=True)
class AgentRequest:
    agent: str
    prompt: str
    reset_session: bool = False
    trigger_reply: bool = False


def parse_trigger(text: str) -> Optional[AgentRequest]:
    """明示トリガー（@agy ...）を解析する。該当しなければ None。"""
    m = _TRIGGER_RE.match(text or "")
    if not m:
        return None
    agent = m.group("agent").lower()
    rest = m.group("rest").strip()
    reset = False
    reply = False
    while rest.startswith("--"):
        parts = rest.split(None, 1)
        flag = parts[0].lower()
        tail = parts[1].strip() if len(parts) > 1 else ""
        if flag == "--new":
            reset = True
            rest = tail
        elif flag == "--reply":
            reply = True
            rest = tail
        else:
            break
    if not rest:
        return None
    return AgentRequest(agent=agent, prompt=rest, reset_session=reset, trigger_reply=reply)


def parse_agy_json(stdout: str) -> tuple[Optional[str], str, str]:
    """agy -p --output-format json の stdout から (conversation_id, status, response) を取り出す。"""
    raw = (stdout or "").strip()
    if not raw:
        return None, "EMPTY", ""
    # 末尾から JSON オブジェクト行を探す（ログが混ざるケースに備える）
    candidates = [raw] + [line.strip() for line in reversed(raw.splitlines()) if line.strip().startswith("{")]
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            cid = obj.get("conversation_id")
            status = str(obj.get("status") or "UNKNOWN")
            resp = str(obj.get("response") or "").strip()
            return (str(cid) if cid else None), status, resp
    return None, "PARSE_ERROR", raw


def build_agy_cmd(
    prompt: str,
    *,
    conversation_id: Optional[str] = None,
    mode: str = "plan",
    sandbox: bool = True,
    timeout_sec: int = 180,
    agy_bin: str = "agy",
) -> list[str]:
    safe_mode = mode if mode in _ALLOWED_MODES else "plan"
    cmd = [
        agy_bin,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--mode",
        safe_mode,
        "--print-timeout",
        f"{max(10, int(timeout_sec))}s",
    ]
    if sandbox:
        cmd.append("--sandbox")
    if conversation_id:
        cmd.extend(["--conversation", conversation_id])
    return cmd


def trim_reply(text: str, max_chars: int = 2000) -> str:
    s = (text or "").strip()
    if len(s) <= max_chars:
        return s
    head = s[: max(0, max_chars - 32)].rstrip()
    return f"{head}\n…（長いため省略: 全{len(s)}文字）"


class SessionStore:
    """room_id ごとの conversation_id を JSON で永続化する。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._data: dict[str, dict[str, str]] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                self._data = {str(k): dict(v) for k, v in obj.items() if isinstance(v, dict)}
        except (OSError, json.JSONDecodeError):
            self._data = {}

    def get(self, room_id: str, agent: str) -> Optional[str]:
        return self._data.get(room_id, {}).get(agent)

    def set(self, room_id: str, agent: str, conversation_id: str) -> None:
        self._data.setdefault(room_id, {})[agent] = conversation_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def clear(self, room_id: str, agent: str) -> None:
        if room_id in self._data and agent in self._data[room_id]:
            del self._data[room_id][agent]
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)


RunnerFn = Callable[[list[str], Optional[Path], int], Awaitable[tuple[int, str, str]]]
PostFn = Callable[[dict[str, Any]], Awaitable[bool]]


async def default_runner(cmd: list[str], cwd: Optional[Path], timeout_sec: int) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd) if cwd else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec + 15)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", "timeout"
    return int(proc.returncode or 0), out_b.decode("utf-8", errors="replace"), err_b.decode("utf-8", errors="replace")


class AgentBridge:
    """TTL の user.message を受けて外部 CLI を非同期実行し、結果をグループへ返す。"""

    def __init__(
        self,
        *,
        sessions: SessionStore,
        post_event: PostFn,
        runner: RunnerFn = default_runner,
        mode: str = "plan",
        sandbox: bool = True,
        timeout_sec: int = 180,
        max_reply_chars: int = 2000,
        agy_bin: str = "agy",
    ) -> None:
        self.sessions = sessions
        self.post_event = post_event
        self.runner = runner
        self.mode = mode
        self.sandbox = sandbox
        self.timeout_sec = timeout_sec
        self.max_reply_chars = max_reply_chars
        self.agy_bin = agy_bin
        self.in_flight: set[str] = set()
        self.tasks: set[asyncio.Task[Any]] = set()

    def handle_ws_event(self, event: str, data: dict[str, Any]) -> Optional[asyncio.Task[Any]]:
        """WS イベントを処理する。対象でなければ None。"""
        if event != "user.message":
            return None
        msg = data.get("message") or {}
        # 安全境界: 文豪の通常ユーザー発言のみ許可（キャラ発言・外部投稿からの連鎖を遮断）
        if msg.get("speaker") != "user" or msg.get("kind") != "user":
            return None
        req = parse_trigger(str(msg.get("text") or ""))
        if req is None:
            return None
        room_id = str(data.get("room_id") or "")
        if not room_id:
            return None
        if room_id in self.in_flight:
            task = asyncio.create_task(self._post_busy(room_id, req.agent))
            self._track(task)
            return task
        self.in_flight.add(room_id)
        task = asyncio.create_task(self._execute(room_id, req))
        self._track(task)
        return task

    def _track(self, task: asyncio.Task[Any]) -> None:
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _post_busy(self, room_id: str, agent: str) -> None:
        await self.post_event({
            "extension_id": "agent_bridge",
            "type": "agent_message",
            "room_id": room_id,
            "agent": agent,
            "name": f"@{agent}",
            "text": "前の依頼を実行中。終わってからもう一度投げて。",
            "status": "BUSY",
        })

    async def _execute(self, room_id: str, req: AgentRequest) -> None:
        try:
            if req.reset_session:
                self.sessions.clear(room_id, req.agent)
            prev_cid = self.sessions.get(room_id, req.agent)
            cmd = build_agy_cmd(
                req.prompt,
                conversation_id=prev_cid,
                mode=self.mode,
                sandbox=self.sandbox,
                timeout_sec=self.timeout_sec,
                agy_bin=self.agy_bin,
            )
            code, stdout, stderr = await self.runner(cmd, None, self.timeout_sec)
            cid, status, resp = parse_agy_json(stdout)
            if cid:
                self.sessions.set(room_id, req.agent, cid)
            if not resp:
                err_tail = (stderr or "").strip().splitlines()[-1] if stderr and stderr.strip() else f"exit={code}"
                resp = f"（応答なし / status={status}: {err_tail}）"
            await self.post_event({
                "extension_id": "agent_bridge",
                "type": "agent_message",
                "room_id": room_id,
                "agent": req.agent,
                "name": f"@{req.agent}",
                "text": trim_reply(resp, self.max_reply_chars),
                "conversation_id": cid or prev_cid or "",
                "status": status,
                "trigger_reply": req.trigger_reply,
            })
        finally:
            self.in_flight.discard(room_id)


def _runtime_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Tusk_ToxicLove" / "runtime"
    return Path.home() / ".config" / "Tusk_ToxicLove" / "runtime"


def _read_ttl_conn(runtime_dir: Path) -> tuple[int, str]:
    port = int((runtime_dir / "core.port").read_text(encoding="utf-8").strip())
    token = (runtime_dir / "core.token").read_text(encoding="utf-8").strip()
    return port, token


def _post_http_sync(port: int, token: str, payload: dict[str, Any]) -> bool:
    url = f"http://127.0.0.1:{port}/api/ext/event"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "X-TTL-Token": token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300
    except urllib.error.URLError:
        return False


async def run_daemon(runtime_dir: Optional[Path] = None) -> None:
    import websockets  # TTL 環境に同梱済み

    rdir = runtime_dir or _runtime_dir()
    sessions = SessionStore(rdir / "agent_bridge_sessions.json")

    async def post_event(payload: dict[str, Any]) -> bool:
        port, token = _read_ttl_conn(rdir)
        return await asyncio.to_thread(_post_http_sync, port, token, payload)

    bridge = AgentBridge(sessions=sessions, post_event=post_event)

    while True:
        try:
            port, token = _read_ttl_conn(rdir)
            ws_url = f"ws://127.0.0.1:{port}/ws?token={token}"
            async with websockets.connect(ws_url) as ws:
                print(f"[agent_bridge] connected to TTL ws://127.0.0.1:{port}/ws", flush=True)
                async for raw in ws:
                    try:
                        pkt = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    ev = pkt.get("event") or pkt.get("type") or ""
                    data = pkt.get("data") if isinstance(pkt.get("data"), dict) else pkt
                    bridge.handle_ws_event(str(ev), data)
        except Exception as exc:
            print(f"[agent_bridge] reconnecting after error: {exc}", file=sys.stderr, flush=True)
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(run_daemon())
