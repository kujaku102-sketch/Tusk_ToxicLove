"""TTL WebhookAdapter 用のローカル CLI 受信ブリッジ（Antigravity CLI `agy` 等）。

TTL コアの 127.0.0.1 閉域を守ったまま、以下の4口を提供して CLI エージェントを
TTL の「非APIペルソナ枠」として接続する：
* POST /v1/turn              : 発信口（HMAC検証・重複排除・即 202 Accepted + job_id 返却）
* GET  /v1/jobs/{job_id}     : 確認口（queued / running / completed / failed / cancelled）
* POST /v1/jobs/{job_id}/cancel : 中断口（子プロセスを終了）
* GET  /v1/health            : 疎通口

`agy` バックエンドは `--output-format json` を使い、`conversation_id` をルーム×キャラごとに
保持して `--conversation <id>` で文脈を引き継ぎつつ、`usage.total_tokens` も TTL へ返す。

起動例：
    python -m tools.bridges.ttl_cli_webhook_bridge --port 9101 --backend agy --model gemini-3.8-flash-low --secret-env TTL_WEBHOOK_SECRET_AGY

agy は既定で --sandbox を付けて動かす（TTL の run_cmd の承認を通らないため）。外す時だけ --no-sandbox。

署名（--secret-env）なしでは起動しない（わざと外す時だけ --no-auth）。Origin ヘッダー付き（ブラウザから）の
リクエストは署名があっても 403 で断る。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from ttl.adapters.webhook import verify_signature  # noqa: E402


@dataclass
class JobState:
    job_id: str
    request_id: str
    status: str = "queued"
    progress: str = "queued"
    reply_text: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    conversation_id: str = ""
    error: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    proc: Optional[subprocess.Popen] = None


def _resolve_agy_exe() -> str:
    """agy の実体（.exe）。Windows の .cmd / .bat は引数が cmd.exe を通り、発言の & や " で別のコマンドが
    走りうるので使わない。"""
    found = shutil.which("agy.exe") if os.name == "nt" else None
    found = found or shutil.which("agy")
    if found and Path(found).suffix.lower() in (".cmd", ".bat"):
        raise FileNotFoundError(f"agy が {Path(found).name}（バッチ）しか見つからない。agy.exe のある場所を PATH に入れて")
    if found:
        return found
    win_default = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
    if win_default.is_file():
        return str(win_default)
    raise FileNotFoundError("agy CLI not found in PATH or %LOCALAPPDATA%\\agy\\bin\\agy.exe")


def build_prompt_from_turn(turn: dict[str, Any], *, continuing: bool = False) -> str:
    """TTL の Webhook ペイロードを CLI 向けの短い1プロンプトへ組み立てる。"""
    msg = str((turn.get("message") or {}).get("text") or "").strip()
    if continuing:
        return msg
    ctx = turn.get("context") or {}
    history = ctx.get("recent_history") or []
    parts: list[str] = []
    sys_prompt = str(ctx.get("system_prompt") or "").strip()
    if sys_prompt:
        parts.append(f"[システム指示]\n{sys_prompt[:2000]}")
    if history:
        lines = [f"- {m.get('speaker', '?')}: {m.get('text', '')}" for m in history[-6:]]
        parts.append("[直近の会話]\n" + "\n".join(lines))
    parts.append(f"[現在の発言]\n{msg}")
    return "\n\n".join(parts)


def make_agy_command(
    prompt: str,
    *,
    timeout_sec: int = 120,
    sandbox: bool = True,
    model: str = "",
    effort: str = "low",
    conversation_id: str = "",
) -> list[str]:
    exe = _resolve_agy_exe()
    cmd = [
        exe,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--disable-slash-commands",
        "--print-timeout",
        f"{max(15, int(timeout_sec))}s",
    ]
    if sandbox:
        cmd.append("--sandbox")
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["--effort", effort])
    if conversation_id:
        cmd.extend(["--conversation", conversation_id])
    return cmd


def parse_cli_output(stdout: str) -> tuple[str, dict[str, int], str]:
    """`agy --output-format json` の出力を (reply_text, usage, conversation_id) へ分解。生テキストにも対応。"""
    raw = (stdout or "").strip()
    if not raw:
        return "", {}, ""
    for line in reversed(raw.splitlines()):
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and ("response" in obj or "reply_text" in obj):
            reply = str(obj.get("response") if "response" in obj else obj.get("reply_text") or "").strip()
            usage_raw = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
            total = int(usage_raw.get("total_tokens") or usage_raw.get("tokens") or 0)
            usage = {"tokens": total} if total > 0 else {}
            cid = str(obj.get("conversation_id") or "")
            return reply, usage, cid
    return raw, {}, ""


def _kill_proc(proc: Optional[subprocess.Popen]) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            proc.terminate()
    except OSError:
        pass


CommandBuilder = Callable[[dict[str, Any], str], list[str]]


class BridgeRuntime:
    def __init__(
        self,
        *,
        backend_name: str,
        command_builder: CommandBuilder,
        secret: str = "",
        cwd: Optional[Path] = None,
        timeout_sec: int = 120,
    ):
        self.backend_name = backend_name
        self.command_builder = command_builder
        self.secret = secret
        self.cwd = str((cwd or Path.cwd()).resolve())
        self.timeout_sec = max(15, int(timeout_sec))
        self._lock = threading.Lock()
        self._jobs: dict[str, JobState] = {}
        self._by_req_id: dict[str, str] = {}
        self._conversations: dict[tuple[str, str], str] = {}  # (room_id, character_id) -> conversation_id
        self._seen_sigs: dict[str, float] = {}  # 使い回し止め：受けた署名 → 受けた時刻

    def fresh_signature(self, signature: str, *, window_sec: float = 120.0) -> bool:
        """同じ署名の POST は1回だけ通す（署名の有効時間の中で同じ中身を送り直されても agy を2回動かさない）。"""
        if not signature:
            return True
        now = time.time()
        with self._lock:
            for k in [k for k, t in self._seen_sigs.items() if now - t > window_sec]:
                self._seen_sigs.pop(k, None)
            if signature in self._seen_sigs:
                return False
            self._seen_sigs[signature] = now
            return True

    def _evict(self, keep_sec: float = 3600.0) -> None:
        """終わって1時間たったジョブを忘れる（溜まり続けないように）。_lock を持って呼ぶ。"""
        now = time.time()
        for jid in [j for j, job in self._jobs.items()
                    if job.status in ("completed", "failed", "cancelled") and now - job.created_at > keep_sec]:
            job = self._jobs.pop(jid)
            if self._by_req_id.get(job.request_id) == jid:
                self._by_req_id.pop(job.request_id, None)

    def submit(self, request_id: str, turn: dict[str, Any]) -> JobState:
        with self._lock:
            self._evict()
            existing_id = self._by_req_id.get(request_id)
            if existing_id and existing_id in self._jobs:
                return self._jobs[existing_id]
            job_id = f"job_{uuid.uuid4().hex[:12]}"
            job = JobState(job_id=job_id, request_id=request_id)
            self._jobs[job_id] = job
            if request_id:
                self._by_req_id[request_id] = job_id

        t = threading.Thread(target=self._run_job, args=(job, turn), daemon=True)
        t.start()
        return job

    def _run_job(self, job: JobState, turn: dict[str, Any]) -> None:
        conv_key = (str(turn.get("room_id") or ""), str(turn.get("character_id") or ""))
        try:
            with self._lock:
                prev_conv = self._conversations.get(conv_key, "")
                if job.status == "cancelled":
                    return
                job.status = "running"
                job.progress = f"running:{self.backend_name}"
            cmd = self.command_builder(turn, prev_conv)
            proc = subprocess.Popen(
                cmd,
                cwd=self.cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                # 出力は utf-8 で読む。Python 製の CLI も utf-8 で書くように（Windows の既定は cp932 / cp1252）
                env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            with self._lock:
                job.proc = proc
                if job.status == "cancelled":
                    _kill_proc(proc)
                    return
            try:
                stdout, stderr = proc.communicate(timeout=self.timeout_sec)
            except subprocess.TimeoutExpired:
                _kill_proc(proc)
                proc.communicate()
                with self._lock:
                    if job.status != "cancelled":
                        job.status = "failed"
                        job.error = f"cli_timeout:{self.timeout_sec}s"
                return
            with self._lock:
                if job.status == "cancelled":
                    return
                if proc.returncode != 0:
                    job.status = "failed"
                    job.error = (stderr or stdout or f"exit={proc.returncode}").strip()[:400]
                else:
                    reply, usage, cid = parse_cli_output(stdout)
                    job.status = "completed"
                    job.progress = "completed"
                    job.reply_text = reply
                    job.usage = usage
                    job.conversation_id = cid
                    if cid and any(conv_key):
                        self._conversations[conv_key] = cid
        except Exception as exc:
            with self._lock:
                if job.status != "cancelled":
                    job.status = "failed"
                    job.error = repr(exc)[:400]

    def get(self, job_id: str) -> Optional[JobState]:
        with self._lock:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> Optional[JobState]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.status in ("queued", "running"):
                job.status = "cancelled"
                job.progress = "cancelled"
                _kill_proc(job.proc)
            return job


def build_bridge_server(runtime: BridgeRuntime, *, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _from_browser(self) -> bool:
            # ブラウザは別のサイトから送る時に必ず Origin を付ける。TTL 本体（urllib）は付けないので、付いていたら断る
            return bool(self.headers.get("Origin"))

        def _auth_ok(self, raw_body: bytes) -> bool:
            if not runtime.secret:
                return True
            ts = self.headers.get("X-TTL-Timestamp", "")
            sig = self.headers.get("X-TTL-Signature", "")
            return verify_signature(runtime.secret, ts, raw_body, sig)

        def do_GET(self) -> None:
            if self._from_browser():
                self._send(403, {"ok": False, "error": "origin_denied"})
                return
            if not self._auth_ok(b""):
                self._send(401, {"ok": False, "error": "invalid_signature"})
                return
            if self.path == "/v1/health":
                self._send(200, {"ok": True, "backend": runtime.backend_name})
                return
            if self.path.startswith("/v1/jobs/"):
                job_id = self.path.split("/v1/jobs/", 1)[1].strip("/")
                job = runtime.get(job_id)
                if job is None:
                    self._send(404, {"error": "job_not_found"})
                    return
                self._send(
                    200,
                    {
                        "job_id": job.job_id,
                        "status": job.status,
                        "progress": job.progress,
                        "reply_text": job.reply_text,
                        "usage": job.usage,
                        "error": job.error,
                    },
                )
                return
            self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self._from_browser():
                self._send(403, {"ok": False, "error": "origin_denied"})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            if length < 0:
                self._send(400, {"ok": False, "error": "invalid_content_length"})
                return
            raw = self.rfile.read(length) if length > 0 else b""
            if not self._auth_ok(raw):
                self._send(401, {"ok": False, "error": "invalid_signature"})
                return
            try:
                data = json.loads(raw.decode("utf-8")) if raw else {}
            except json.JSONDecodeError:
                self._send(400, {"error": "invalid_json"})
                return
            if self.path.startswith("/v1/jobs/") and self.path.endswith("/cancel"):
                job_id = self.path[len("/v1/jobs/") : -len("/cancel")].strip("/")
                job = runtime.cancel(job_id)
                if job is None:
                    self._send(404, {"error": "job_not_found"})
                    return
                self._send(200, {"job_id": job.job_id, "status": job.status})
                return
            if self.path == "/v1/turn":
                if runtime.secret and not runtime.fresh_signature(self.headers.get("X-TTL-Signature", "")):
                    self._send(409, {"ok": False, "error": "replayed_request"})
                    return
                req_id = self.headers.get("X-TTL-Request-Id") or str(data.get("request_id") or "")
                job = runtime.submit(req_id, data)
                self._send(202, {"job_id": job.job_id, "status": job.status})
                return
            self._send(404, {"error": "not_found"})

    return ThreadingHTTPServer((host, port), Handler)


def build_agy_runtime(
    *,
    secret: str = "",
    model: str = "",
    effort: str = "low",
    sandbox: bool = True,
    cwd: Optional[Path] = None,
    timeout_sec: int = 120,
) -> BridgeRuntime:
    def _build_cmd(turn: dict[str, Any], prev_conv: str) -> list[str]:
        prompt = build_prompt_from_turn(turn, continuing=bool(prev_conv))
        return make_agy_command(
            prompt,
            timeout_sec=timeout_sec,
            sandbox=sandbox,
            model=model,
            effort=effort,
            conversation_id=prev_conv,
        )

    return BridgeRuntime(
        backend_name="agy",
        command_builder=_build_cmd,
        secret=secret,
        cwd=cwd,
        timeout_sec=timeout_sec,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="TTL local CLI webhook bridge")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9101)
    parser.add_argument("--backend", choices=["agy"], default="agy")
    parser.add_argument("--model", default="")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--secret-env", default="")
    parser.add_argument("--no-auth", action="store_true",
                        help="署名なしで立てる（危ない。手元だけで試す時に、わざと外す時だけ）")
    parser.add_argument("--timeout-sec", type=int, default=120)
    parser.add_argument("--sandbox", action="store_true", help="（既定で ON。互換のために残してある）")
    parser.add_argument("--no-sandbox", action="store_true",
                        help="agy の sandbox を外す（危ない。agy が TTL の承認を通らずにコマンドを動かせる）")
    parser.add_argument("--cwd", default="")
    args = parser.parse_args(argv)

    secret = os.environ.get(args.secret_env, "").strip() if args.secret_env else ""
    if args.secret_env and not secret:
        print(f"ERROR: env {args.secret_env} is not set", file=sys.stderr)
        return 2
    if not secret and not args.no_auth:
        print("ERROR: --secret-env を付けて立てる（署名なしだと、ほかのプログラムからも agy を動かせてしまう）。"
              "わざと外す時だけ --no-auth", file=sys.stderr)
        return 2

    rt = build_agy_runtime(
        secret=secret,
        model=args.model,
        effort=args.effort,
        sandbox=not args.no_sandbox,
        cwd=Path(args.cwd) if args.cwd else None,
        timeout_sec=args.timeout_sec,
    )
    httpd = build_bridge_server(rt, host=args.host, port=args.port)
    print(f"ttl-cli-bridge ({args.backend}): http://{args.host}:{httpd.server_port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
