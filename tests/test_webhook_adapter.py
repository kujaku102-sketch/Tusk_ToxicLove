"""WebhookAdapter（発信 POST + 確認 GET + 中断 POST + 疎通 GET）と Kernel E2E テスト。"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from ttl import errors
from ttl.adapters import SessionSpec, ToolResult, ToolSpec
from ttl.adapters.webhook import WebhookAdapter, sign_request, verify_signature
from ttl.characters import scaffold
from ttl.kernel import Kernel


class _MockWebhookServer:
    """ローカル 127.0.0.1 のテスト用 Webhook 相手（別エージェント / Muse の模擬）。"""

    def __init__(self, secret: str = ""):
        self.secret = secret
        self.received_turns: list[dict[str, Any]] = []
        self.received_headers: list[dict[str, str]] = []
        self.status_polls: list[str] = []
        self.cancelled_jobs: list[str] = []
        self.health_hits = 0
        self.turn_handlers: list[Any] = []
        self.jobs: dict[str, list[dict[str, Any]]] = {}

        parent = self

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

            def _check_auth(self, raw_body: bytes) -> bool:
                if not parent.secret:
                    return True
                ts = self.headers.get("X-TTL-Timestamp", "")
                sig = self.headers.get("X-TTL-Signature", "")
                return verify_signature(parent.secret, ts, raw_body, sig)

            def do_GET(self) -> None:
                if not self._check_auth(b""):
                    self._send(401, {"error": "bad_signature"})
                    return
                if self.path == "/v1/health":
                    parent.health_hits += 1
                    self._send(200, {"ok": True, "service": "mock-muse"})
                    return
                if self.path.startswith("/v1/jobs/"):
                    job_id = self.path.split("/v1/jobs/", 1)[1]
                    parent.status_polls.append(job_id)
                    seq = parent.jobs.get(job_id) or []
                    if not seq:
                        self._send(404, {"error": "unknown_job"})
                        return
                    item = seq.pop(0) if len(seq) > 1 else seq[0]
                    self._send(200, item)
                    return
                self._send(404, {"error": "not_found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                if not self._check_auth(raw):
                    self._send(401, {"error": "bad_signature"})
                    return
                data = json.loads(raw.decode("utf-8")) if raw else {}
                if self.path.startswith("/v1/jobs/") and self.path.endswith("/cancel"):
                    job_id = self.path[len("/v1/jobs/") : -len("/cancel")]
                    parent.cancelled_jobs.append(job_id)
                    self._send(200, {"job_id": job_id, "status": "cancelled"})
                    return
                if self.path == "/v1/turn":
                    parent.received_turns.append(data)
                    parent.received_headers.append({k.lower(): v for k, v in self.headers.items()})
                    if parent.turn_handlers:
                        code, resp = parent.turn_handlers.pop(0)(data)
                        self._send(code, resp)
                        return
                    self._send(200, {"status": "completed", "reply_text": "同期で返したよ。", "usage": {"tokens": 42}})
                    return
                self._send(404, {"error": "not_found"})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=3)


@pytest.fixture
def webhook_server():
    srv = _MockWebhookServer(secret="test-secret-key-12345")
    try:
        yield srv
    finally:
        srv.close()


async def _collect(it):
    return [d async for d in it]


def test_hmac_sign_and_verify():
    body = b'{"hello":"muse"}'
    ts = str(int(time.time()))
    sig = sign_request("my-secret", ts, body)
    assert verify_signature("my-secret", ts, body, sig)
    assert not verify_signature("my-secret", ts, b'{"hello":"tampered"}', sig)
    assert not verify_signature("wrong-secret", ts, body, sig)
    assert not verify_signature("my-secret", str(int(time.time()) - 300), body, sig, max_skew_sec=60)


async def test_webhook_sync_turn_and_hmac_signature(webhook_server, monkeypatch):
    monkeypatch.setenv("TTL_WEBHOOK_SECRET_TEST", webhook_server.secret)
    adapter = WebhookAdapter()
    spec = SessionSpec(
        model="muse-chat",
        system_context="あなたは Muse。",
        history=[{"speaker": "user", "text": "前回メモ"}],
        options={
            "endpoint": f"{webhook_server.base_url}/v1/turn",
            "health_url": f"{webhook_server.base_url}/v1/health",
            "secret_env": "TTL_WEBHOOK_SECRET_TEST",
            "_room_id": "dm:muse",
            "_character_id": "muse",
        },
    )
    sess = adapter.open_session(spec)
    tools = [ToolSpec("read_artifact", "読む", {"type": "object", "properties": {}})]
    deltas = await _collect(sess.send("曲のアイデア出して", tools))
    text = "".join(d.text for d in deltas if d.kind == "text")
    assert text == "同期で返したよ。"
    assert sess.count_tokens() == 42
    assert deltas[-1].kind == "done" and deltas[-1].reason == "end"

    sent = webhook_server.received_turns[0]
    assert sent["schema_version"] == 1
    assert sent["room_id"] == "dm:muse"
    assert sent["character_id"] == "muse"
    assert sent["message"]["text"] == "曲のアイデア出して"
    assert "tools" not in sent  # forward_tools は既定 False
    assert sent["context"]["recent_history"] == [{"speaker": "user", "text": "前回メモ"}]
    assert webhook_server.received_headers[0]["x-ttl-signature"].startswith("sha256=")

    health = await sess.health_check()
    assert health["ok"] is True and webhook_server.health_hits == 1


async def test_webhook_async_job_polling_and_reply(webhook_server, monkeypatch):
    monkeypatch.setenv("TTL_WEBHOOK_SECRET_TEST", webhook_server.secret)
    webhook_server.turn_handlers.append(lambda _d: (202, {"job_id": "job_async_1", "status": "queued"}))
    webhook_server.jobs["job_async_1"] = [
        {"job_id": "job_async_1", "status": "running", "progress": "調査中"},
        {"job_id": "job_async_1", "status": "completed", "reply_text": "非同期ジョブ完了。結果をまとめたよ。", "usage": {"tokens": 88}},
    ]
    adapter = WebhookAdapter()
    sess = adapter.open_session(
        SessionSpec(
            model="agent-work",
            system_context="sys",
            options={
                "endpoint": f"{webhook_server.base_url}/v1/turn",
                "status_url": f"{webhook_server.base_url}/v1/jobs/{{job_id}}",
                "cancel_url": f"{webhook_server.base_url}/v1/jobs/{{job_id}}/cancel",
                "secret_env": "TTL_WEBHOOK_SECRET_TEST",
                "poll_interval_ms": 50,
                "max_poll_interval_ms": 100,
                "timeout_sec": 10,
            },
        )
    )
    deltas = await _collect(sess.send("深掘りして", []))
    text = "".join(d.text for d in deltas if d.kind == "text")
    assert text == "非同期ジョブ完了。結果をまとめたよ。"
    assert webhook_server.status_polls == ["job_async_1", "job_async_1"]
    assert sess.count_tokens() == 88


async def test_webhook_cancel_calls_cancel_endpoint(webhook_server, monkeypatch):
    monkeypatch.setenv("TTL_WEBHOOK_SECRET_TEST", webhook_server.secret)
    webhook_server.turn_handlers.append(lambda _d: (202, {"job_id": "job_slow", "status": "queued"}))
    webhook_server.jobs["job_slow"] = [{"job_id": "job_slow", "status": "running"}]

    adapter = WebhookAdapter()
    sess = adapter.open_session(
        SessionSpec(
            model="agent-work",
            system_context="sys",
            options={
                "endpoint": f"{webhook_server.base_url}/v1/turn",
                "status_url": f"{webhook_server.base_url}/v1/jobs/{{job_id}}",
                "cancel_url": f"{webhook_server.base_url}/v1/jobs/{{job_id}}/cancel",
                "secret_env": "TTL_WEBHOOK_SECRET_TEST",
                "poll_interval_ms": 60,
                "timeout_sec": 10,
            },
        )
    )

    async def run():
        return await _collect(sess.send("時間かかるやつ", []))

    task = asyncio.create_task(run())
    await asyncio.sleep(0.15)
    await sess.cancel()
    deltas = await task
    assert "job_slow" in webhook_server.cancelled_jobs
    assert deltas[-1].kind == "done" and deltas[-1].reason == "cancelled"


async def test_webhook_retry_auth_and_guards(webhook_server, monkeypatch):
    monkeypatch.setenv("TTL_WEBHOOK_SECRET_TEST", webhook_server.secret)
    # 1回目 429 → 2回目 200 で回復
    webhook_server.turn_handlers.extend([
        lambda _d: (429, {"error": "busy"}),
        lambda _d: (200, {"status": "completed", "reply_text": "リトライ成功"}),
    ])
    adapter = WebhookAdapter()
    sess = adapter.open_session(
        SessionSpec(
            model="muse-chat",
            system_context="sys",
            options={
                "endpoint": f"{webhook_server.base_url}/v1/turn",
                "secret_env": "TTL_WEBHOOK_SECRET_TEST",
                "max_retries": 2,
            },
        )
    )
    deltas = await _collect(sess.send("テスト", []))
    assert "".join(d.text for d in deltas if d.kind == "text") == "リトライ成功"

    # 署名シークレット未設定は F600
    monkeypatch.delenv("TTL_WEBHOOK_SECRET_MISSING", raising=False)
    with pytest.raises(errors.TTLError) as exc_info:
        adapter.open_session(
            SessionSpec(
                model="muse-chat",
                system_context="sys",
                options={"endpoint": f"{webhook_server.base_url}/v1/turn", "secret_env": "TTL_WEBHOOK_SECRET_MISSING"},
            )
        )
    assert exc_info.value.code == "F600"

    # 危険スキームは F603
    with pytest.raises(errors.TTLError) as exc_url:
        adapter.open_session(SessionSpec(model="muse-chat", system_context="sys", options={"endpoint": "file:///etc/passwd"}))
    assert exc_url.value.code == "F603"

    # hop_count 超過は発信せず打ち切る（M680）
    before = len(webhook_server.received_turns)
    hop_sess = adapter.open_session(
        SessionSpec(
            model="muse-chat",
            system_context="sys",
            options={
                "endpoint": f"{webhook_server.base_url}/v1/turn",
                "secret_env": "TTL_WEBHOOK_SECRET_TEST",
                "max_hops": 2,
                "_hop_count": 3,
            },
        )
    )
    out = await _collect(hop_sess.send("ループ止め", []))
    assert out[-1].kind == "done" and out[-1].reason == "hop_limit"
    assert len(webhook_server.received_turns) == before


async def test_webhook_tool_forwarding_roundtrip(webhook_server, monkeypatch):
    monkeypatch.setenv("TTL_WEBHOOK_SECRET_TEST", webhook_server.secret)
    webhook_server.turn_handlers.extend([
        lambda _d: (200, {"status": "completed", "reply_text": "確認するね。",
                          "tool_calls": [{"call_id": "wh-1", "name": "remember", "args": {"text": "締切は金曜"}}]}),
        lambda _d: (200, {"status": "completed", "reply_text": "覚えたよ。"}),
    ])
    adapter = WebhookAdapter()
    sess = adapter.open_session(
        SessionSpec(
            model="agent-work",
            system_context="sys",
            options={
                "endpoint": f"{webhook_server.base_url}/v1/turn",
                "secret_env": "TTL_WEBHOOK_SECRET_TEST",
                "forward_tools": True,
            },
        )
    )
    tools = [ToolSpec("remember", "覚える", {"type": "object", "properties": {"text": {"type": "string"}}})]
    first = await _collect(sess.send("金曜覚えて", tools))
    assert any(d.kind == "tool_call" and d.tool_call.name == "remember" for d in first)
    assert first[-1].reason == "tool_use"
    assert "tools" in webhook_server.received_turns[0]

    second = await _collect(sess.send_tool_results([ToolResult("wh-1", "remember", "ok")], tools))
    assert "".join(d.text for d in second if d.kind == "text") == "覚えたよ。"
    assert webhook_server.received_turns[1]["tool_results"][0]["call_id"] == "wh-1"


async def test_kernel_e2e_webhook_persona_to_surface_log(paths, webhook_server, monkeypatch):
    """TTL Kernel 全体で webhook キャラ（非同期 202 + GET 確認口）が表面ログまで完走すること。"""
    monkeypatch.setenv("TTL_WEBHOOK_SECRET_MUSE", webhook_server.secret)
    webhook_server.turn_handlers.append(lambda _d: (202, {"job_id": "muse_e2e_1", "status": "queued"}))
    webhook_server.jobs["muse_e2e_1"] = [
        {"job_id": "muse_e2e_1", "status": "running"},
        {"job_id": "muse_e2e_1", "status": "completed", "reply_text": "了解。Museから返すね。構成案をまとめたよ。"},
    ]

    char_root = scaffold(paths.characters, "muse_e2e", "Muse", adapter="webhook")
    meta_path = char_root / "character.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["provider"]["options"] = {
        "endpoint": f"{webhook_server.base_url}/v1/turn",
        "status_url": f"{webhook_server.base_url}/v1/jobs/{{job_id}}",
        "cancel_url": f"{webhook_server.base_url}/v1/jobs/{{job_id}}/cancel",
        "health_url": f"{webhook_server.base_url}/v1/health",
        "secret_env": "TTL_WEBHOOK_SECRET_MUSE",
        "poll_interval_ms": 50,
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    k = Kernel(paths=paths)
    k.settings.set("adapters.enabled", ["mock", "webhook"])
    k.settings.set("characters.enabled", ["muse_e2e"])
    k.reload()
    try:
        await k.post("dm:muse_e2e", "新しい曲のコンセプト考えて")
        await k.wait("dm:muse_e2e")
        hist = k.rooms.history("dm:muse_e2e")
        char_msgs = [m for m in hist if m["speaker"] == "muse_e2e"]
        assert len(char_msgs) == 1
        assert "Museから返すね" in char_msgs[0]["text"]

        surface_lines = [
            json.loads(line)
            for line in paths.surface_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        speeches = [r for r in surface_lines if r["type"] == "speech" and r["speaker"] == "muse_e2e"]
        assert speeches and "Museから返すね" in "".join(r["text"] for r in speeches)
    finally:
        await k.stop()
