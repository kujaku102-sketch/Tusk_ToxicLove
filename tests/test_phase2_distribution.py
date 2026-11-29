"""Phase 2 配布・マルチプロバイダ・セキュリティの単体テスト。

* OpenAI 互換アダプタ（SSE ストリーム・ツール呼び出し・モデル一覧取得）
* ローカル API トークン認証（OriginGuard + /gui/ メタ注入）
* Windows DPAPI 暗号化キー保存（平文が残らないこと・復号できること）
* キャラ記憶抜き配布 ZIP エクスポート（long_term_memory / sessions / workspace 除外＆state リセット）
"""

from __future__ import annotations

import base64
import io
import json
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from starlette.testclient import TestClient

from ttl import bundles, keys
from ttl.adapters import SessionSpec, ToolSpec
from ttl.adapters import openai_compat as oai
from ttl.server import create_app


# ---------------------------------------------------------------- OpenAI 互換アダプタ

def _start_fake_openai_server():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.endswith("/models"):
                body = json.dumps({"data": [{"id": "llama3.2"}, {"id": "gpt-4o-mini"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            req_body = json.loads(self.rfile.read(ln).decode("utf-8"))
            calls.append(req_body)
            self.send_response(200)
            if len(calls) == 1:
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = [
                    {"choices": [{"delta": {"content": "やっほー"}, "finish_reason": None}]},
                    {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "ping", "arguments": "{\"x\":"}}]}, "finish_reason": None}]},
                    {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "1}"}}]}, "finish_reason": "tool_calls"}]},
                    {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}},
                ]
                for c in chunks:
                    self.wfile.write(f"data: {json.dumps(c, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
            else:
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                body = {
                    "choices": [{"message": {"content": "ツール結果OK！"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 140, "completion_tokens": 10, "total_tokens": 150},
                }
                self.wfile.write(json.dumps(body, ensure_ascii=False).encode("utf-8"))

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, calls


async def test_openai_compat_stream_tools_and_models():
    srv, calls = _start_fake_openai_server()
    base = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    try:
        models = oai.fetch_models({"base_url": base, "api_key_env": ""})
        assert "llama3.2" in models and "gpt-4o-mini" in models

        ad = oai.create_adapter()
        spec = SessionSpec(model="llama3.2", system_context="sys", options={"base_url": base, "api_key_env": ""})
        sess = ad.open_session(spec)
        deltas = [d async for d in sess.send("こんにちは", [ToolSpec("ping", "test", {"type": "object", "properties": {}})])]
        assert any(d.kind == "text" and d.text == "やっほー" for d in deltas)
        tc = next(d.tool_call for d in deltas if d.kind == "tool_call")
        assert tc.name == "ping" and tc.args == {"x": 1}

        from ttl.adapters import ToolResult
        deltas2 = [d async for d in sess.send_tool_results([ToolResult("call_1", "ping", "pong")], [])]
        assert any(d.kind == "text" and "ツール結果OK" in d.text for d in deltas2)
        assert len(calls) == 2
        assert sess.count_tokens() == 150
    finally:
        srv.shutdown()


# ---------------------------------------------------------------- ローカル API トークン認証

def test_local_api_token_guard_http_and_ws(kernel):
    token = "secret-local-token-xyz"
    app = create_app(kernel, auth_token=token)
    with TestClient(app) as client:
        # /api/health は無認証で通る
        assert client.get("/api/health").status_code == 200
        # 保護 API はトークン無し・誤トークンで 401
        assert client.get("/api/rooms").status_code == 401
        assert client.get("/api/rooms", headers={"Authorization": "Bearer wrong"}).status_code == 401
        # 正しいトークン（Bearer / X-TTL-Token / query）で 200
        assert client.get("/api/rooms", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        assert client.get("/api/rooms", headers={"X-TTL-Token": token}).status_code == 200
        assert client.get(f"/api/rooms?token={token}").status_code == 200

        # WebSocket もトークン必須
        with pytest.raises(Exception):
            with client.websocket_connect("/ws"):
                pass
        with client.websocket_connect(f"/ws?token={token}") as ws:
            ws.send_json({"id": 1, "cmd": "room.list"})
            res = ws.receive_json()
            assert res["id"] == 1 and res["ok"] is True


# ---------------------------------------------------------------- Windows DPAPI キー保存

@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI test")
def test_windows_dpapi_key_storage_encrypts_and_roundtrips(tmp_path, monkeypatch):
    monkeypatch.delenv("TTL_KEYS_FILE_BACKEND", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    secret = "sk-test-dpapi-secret-987654321"
    keys.save("OPENAI_API_KEY", secret, tmp_path)
    dp = keys.dpapi_file(tmp_path)
    assert dp.is_file()
    raw_bytes = dp.read_bytes()
    assert b"sk-test-dpapi-secret-987654321" not in raw_bytes  # 平文で書かれていない
    assert keys.stored("OPENAI_API_KEY", tmp_path) == secret
    # 削除
    keys.save("OPENAI_API_KEY", "", tmp_path)
    assert keys._dpapi_read_all(dp).get("OPENAI_API_KEY") is None


# ---------------------------------------------------------------- キャラ記憶抜き配布 ZIP

async def test_character_export_strips_private_memory(kernel):
    char = kernel.registry.get("nanakiba_iroha")
    # ダミーの個人記憶と作業メモを仕込む
    (char.root / "long_term_memory" / "secret_diary.md").write_text("秘密の日記", encoding="utf-8")
    (char.root / "focus_cache" / "session_scratchpad.md").write_text("会話生ログ", encoding="utf-8")
    meta_p = char.root / "character.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    meta["workspace"] = "my_private_ws"
    meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    name, data = bundles.export_character(char.root, include_memory=False)
    assert name == "nanakiba_iroha-share.zip"
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        assert "nanakiba_iroha/character.json" in names
        assert "nanakiba_iroha/focus_cache/state.json" in names
        assert not any("secret_diary.md" in n for n in names)
        assert not any("session_scratchpad.md" in n for n in names)
        exported_meta = json.loads(z.read("nanakiba_iroha/character.json").decode("utf-8"))
        assert "workspace" not in exported_meta
        exported_state = json.loads(z.read("nanakiba_iroha/focus_cache/state.json").decode("utf-8"))
        assert exported_state["private_mode_unlocked"] is False
