"""tools/bridges/ttl_cli_webhook_bridge.py の単体＋WebhookAdapter 結合テスト。"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from pathlib import Path

from ttl.adapters import SessionSpec
from ttl.adapters.webhook import WebhookAdapter
from ttl.characters import scaffold
from ttl.kernel import Kernel

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.bridges.ttl_cli_webhook_bridge import BridgeRuntime, build_bridge_server, build_prompt_from_turn


async def _collect(it):
    return [d async for d in it]


async def test_cli_bridge_with_webhook_adapter_and_kernel(paths, monkeypatch):
    """TTL Kernel -> WebhookAdapter -> CLI Bridge (async 202 + GET 確認口) -> SurfaceLog 結合テスト。"""
    secret = "bridge-test-secret-xyz"
    monkeypatch.setenv("TTL_WEBHOOK_SECRET_CLI", secret)

    # 外部 CLI の代わりに Python ワンライナー（agy 互換 JSON 出力）をサブプロセス実行して検証
    seen_convs: list[str] = []

    def fake_cli_cmd(turn, prev_conv):
        seen_convs.append(prev_conv)
        prompt = build_prompt_from_turn(turn, continuing=bool(prev_conv))
        code = (
            "import json, sys, time; "
            "time.sleep(0.05); "
            "print(json.dumps({'conversation_id': 'conv-1', 'response': 'CLIブリッジ応答:' + sys.argv[1].splitlines()[-1], 'usage': {'total_tokens': 321}}, ensure_ascii=False))"
        )
        return [sys.executable, "-c", code, prompt]

    rt = BridgeRuntime(backend_name="fake-cli", command_builder=fake_cli_cmd, secret=secret, timeout_sec=15)
    httpd = build_bridge_server(rt, host="127.0.0.1", port=0)
    base = f"http://127.0.0.1:{httpd.server_port}"
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        adapter = WebhookAdapter()
        health = await adapter.health_check({
            "endpoint": f"{base}/v1/turn",
            "health_url": f"{base}/v1/health",
            "secret_env": "TTL_WEBHOOK_SECRET_CLI",
        })
        assert health["ok"] is True and health["body"]["backend"] == "fake-cli"

        char_root = scaffold(paths.characters, "agy_test", "AGY", adapter="webhook")
        meta_path = char_root / "character.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["provider"]["options"] = {
            "endpoint": f"{base}/v1/turn",
            "status_url": f"{base}/v1/jobs/{{job_id}}",
            "cancel_url": f"{base}/v1/jobs/{{job_id}}/cancel",
            "health_url": f"{base}/v1/health",
            "secret_env": "TTL_WEBHOOK_SECRET_CLI",
            "poll_interval_ms": 50,
            "context_mode": "recent_only",
        }
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

        k = Kernel(paths=paths)
        k.settings.set("adapters.enabled", ["mock", "webhook"])
        k.settings.set("characters.enabled", ["agy_test"])
        k.reload()
        try:
            await k.post("dm:agy_test", "こんにちはCLI")
            await k.wait("dm:agy_test")
            await k.post("dm:agy_test", "2ターン目だよ")
            await k.wait("dm:agy_test")
            hist = k.rooms.history("dm:agy_test")
            char_msgs = [m for m in hist if m["speaker"] == "agy_test"]
            assert len(char_msgs) == 2
            assert "CLIブリッジ応答:こんにちはCLI" in char_msgs[0]["text"]
            assert "CLIブリッジ応答:2ターン目だよ" in char_msgs[1]["text"]
            assert seen_convs == ["", "conv-1"]  # 2ターン目は conversation_id を引き継ぐ
        finally:
            await k.stop()
    finally:
        httpd.shutdown()
        httpd.server_close()
        th.join(timeout=3)


async def test_cli_bridge_cancel_kills_subprocess(monkeypatch):
    secret = "bridge-cancel-secret"
    monkeypatch.setenv("TTL_WEBHOOK_SECRET_CLI_CANCEL", secret)

    def slow_cmd(_turn, _prev_conv):
        return [sys.executable, "-c", "import time; time.sleep(10); print('late')"]

    rt = BridgeRuntime(backend_name="slow-cli", command_builder=slow_cmd, secret=secret, timeout_sec=30)
    httpd = build_bridge_server(rt, host="127.0.0.1", port=0)
    base = f"http://127.0.0.1:{httpd.server_port}"
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        sess = WebhookAdapter().open_session(
            SessionSpec(
                model="agy-chat",
                system_context="",
                options={
                    "endpoint": f"{base}/v1/turn",
                    "status_url": f"{base}/v1/jobs/{{job_id}}",
                    "cancel_url": f"{base}/v1/jobs/{{job_id}}/cancel",
                    "secret_env": "TTL_WEBHOOK_SECRET_CLI_CANCEL",
                    "poll_interval_ms": 50,
                    "timeout_sec": 15,
                },
            )
        )
        task = asyncio.create_task(_collect(sess.send("長いタスク", [])))
        await asyncio.sleep(0.2)
        await sess.cancel()
        deltas = await task
        assert deltas[-1].kind == "done" and deltas[-1].reason == "cancelled"
    finally:
        httpd.shutdown()
        httpd.server_close()
        th.join(timeout=3)


def test_cli_bridge_refuses_browser_origin_and_unsigned_start(monkeypatch, capsys):
    """ブラウザ（Origin 付き）からは署名があっても断る。署名なしでは --no-auth を付けないと起動しない。"""
    import urllib.error
    import urllib.request

    from tools.bridges import ttl_cli_webhook_bridge as bridge

    rt = BridgeRuntime(backend_name="fake-cli", command_builder=lambda t, p: [sys.executable, "-c", "print(1)"],
                       secret="", timeout_sec=5)
    httpd = build_bridge_server(rt, host="127.0.0.1", port=0)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{httpd.server_port}"
        for req in (
            urllib.request.Request(f"{base}/v1/turn", data=b'{"message":{"text":"hi"}}', method="POST",
                                   headers={"Origin": "https://evil.example", "Content-Type": "text/plain"}),
            urllib.request.Request(f"{base}/v1/health", headers={"Origin": "null"}),
        ):
            try:
                urllib.request.urlopen(req, timeout=5)
                raise AssertionError("should be refused")
            except urllib.error.HTTPError as exc:
                assert exc.code == 403
        assert not rt._jobs  # ジョブは1件も作られていない
        # Origin 無し（TTL 本体と同じ）なら通る
        with urllib.request.urlopen(f"{base}/v1/health", timeout=5) as res:
            assert res.status == 200
    finally:
        httpd.shutdown()
        httpd.server_close()

    monkeypatch.delenv("TTL_WEBHOOK_SECRET_AGY", raising=False)
    assert bridge.main(["--port", "0"]) == 2
    assert "--no-auth" in capsys.readouterr().err
