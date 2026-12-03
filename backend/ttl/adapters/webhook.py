"""webhook アダプタ（非APIペルソナ経路：別エージェント / Muse 連携）。

TTL の 127.0.0.1 閉域・OriginGuard を壊さず、キャラ枠（ProviderAdapter）から
外部エージェントや Muse へ「発信の口（POST）」＋「確認する口（GET）」のペアで接続する。

* 同期応答（200 OK）：そのまま reply_text / text を受け取って流す。
* 非同期ジョブ（202 Accepted + job_id）：status_url へ確認 GET をポーリングして回収する。
* 中断（cancel）：cancel_url があればベストエフォートで中断 POST を送る。
* 疎通確認（health_check）：health_url へ確認 GET を送る。
* 署名：options.secret_env に環境変数名を指定すると HMAC-SHA256 を付与する（生キーは設定に書かない）。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, AsyncIterator, Optional

from .. import errors, secret_guard
from . import Delta, SessionSpec, ToolCall, ToolResult, ToolSpec

DEFAULT_CONTEXT_LIMIT = 200_000
DEFAULT_POLL_INTERVAL_MS = 500
DEFAULT_MAX_POLL_INTERVAL_MS = 2000
DEFAULT_TIMEOUT_SEC = 180.0
DEFAULT_HTTP_TIMEOUT_SEC = 30.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_MAX_HOPS = 2
DEFAULT_RECENT_HISTORY = 20
DEFAULT_SUMMARY_CHARS = 4000
SCHEMA_VERSION = 1
_RETRYABLE_STATUS = {429, 503}


def validate_url(url: str, *, field_name: str = "endpoint") -> str:
    """http(s) 以外の危険なスキームや空 URL を弾く。"""
    raw = (url or "").strip()
    if not raw:
        raise errors.TTLError("F603", "adapter.webhook", "config", f"{field_name}_missing")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise errors.TTLError("F603", "adapter.webhook", "config", f"invalid_{field_name}:{parsed.scheme or 'none'}")
    return raw


def sign_request(secret: str, timestamp: str, raw_body: bytes) -> str:
    """TTL Webhook 共通署名（sha256=HMAC(secret, timestamp + '.' + body)）。"""
    msg = timestamp.encode("ascii") + b"." + raw_body
    digest = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(
    secret: str,
    timestamp: str,
    raw_body: bytes,
    signature: str,
    *,
    now: Optional[float] = None,
    max_skew_sec: int = 60,
) -> bool:
    """外部エージェント・ローカルブリッジ側でも使い回せる署名検証ヘルパー。"""
    if not secret or not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    cur = time.time() if now is None else now
    if abs(cur - ts) > max_skew_sec:
        return False
    expected = sign_request(secret, timestamp, raw_body)
    # 非 ASCII の署名で compare_digest が TypeError にならないよう bytes で比べる
    return hmac.compare_digest(expected.encode("utf-8"), signature.strip().encode("utf-8", "surrogatepass"))


def _safe_detail(text: str) -> str:
    redacted, n = secret_guard.redact(text or "")
    if n:
        errors.minor("M704", "adapter.webhook", "redact", "detail", f"redacted:{n}")
    return redacted[:240]


def _resolve_secret(options: dict[str, Any]) -> Optional[str]:
    env_name = str(options.get("secret_env") or "").strip()
    if not env_name:
        if options.get("require_secret"):
            raise errors.TTLError("F600", "adapter.webhook", "auth", "secret_env_not_configured")
        return None
    val = os.environ.get(env_name, "").strip()
    if not val:
        raise errors.TTLError("F600", "adapter.webhook", "auth", f"{env_name}_not_set")
    return val


def _format_job_url(template: str, job_id: str, *, field_name: str) -> str:
    safe_id = urllib.parse.quote(job_id, safe="-_.")
    if "{job_id}" in template:
        url = template.replace("{job_id}", safe_id)
    else:
        url = template.rstrip("/") + "/" + safe_id
    return validate_url(url, field_name=field_name)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """リダイレクトに付いていかない。署名ヘッダ（X-TTL-Signature など）や extra_headers を別の宛先へ送らないため。
    3xx はそのまま HTTPError として返り、呼び出し側で失敗として扱う。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http_json_sync(
    method: str,
    url: str,
    *,
    payload: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT_SEC,
) -> tuple[int, dict[str, Any], str]:
    raw_body = b""
    req_headers = {"Accept": "application/json", **(headers or {})}
    if payload is not None:
        raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    req = urllib.request.Request(url, data=raw_body if method != "GET" else None, headers=req_headers, method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            status = int(resp.status)
            body_text = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        body_text = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise errors.TTLError("F603", "adapter.webhook", "network", _safe_detail(repr(exc))) from exc

    if not body_text.strip():
        return status, {}, body_text
    try:
        parsed = json.loads(body_text)
        if not isinstance(parsed, dict):
            parsed = {"reply_text": str(parsed)}
    except json.JSONDecodeError:
        parsed = {"raw_text": body_text}
    return status, parsed, body_text


def _tool_defs(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {"name": t.name, "description": t.description, "parameters": t.parameters}
        for t in tools
    ]


class WebhookSession:
    """1ルーム×1キャラ分の Webhook セッション（発信 POST + 確認 GET + 中断 POST）。"""

    def __init__(self, spec: SessionSpec):
        self.spec = spec
        opts = dict(spec.options or {})
        self.endpoint = validate_url(str(opts.get("endpoint") or ""), field_name="endpoint")
        raw_status = str(opts.get("status_url") or "").strip()
        self.status_url = validate_url(raw_status, field_name="status_url") if raw_status else ""
        raw_cancel = str(opts.get("cancel_url") or "").strip()
        self.cancel_url = validate_url(raw_cancel, field_name="cancel_url") if raw_cancel else ""
        raw_health = str(opts.get("health_url") or "").strip()
        self.health_url = validate_url(raw_health, field_name="health_url") if raw_health else ""

        self.mode = str(opts.get("mode") or "auto").lower()
        if self.mode not in ("auto", "sync", "async"):
            self.mode = "auto"
        self.poll_interval_sec = max(0.05, float(opts.get("poll_interval_ms") or DEFAULT_POLL_INTERVAL_MS) / 1000.0)
        self.max_poll_interval_sec = max(
            self.poll_interval_sec,
            float(opts.get("max_poll_interval_ms") or DEFAULT_MAX_POLL_INTERVAL_MS) / 1000.0,
        )
        self.timeout_sec = max(1.0, float(opts.get("timeout_sec") or DEFAULT_TIMEOUT_SEC))
        self.http_timeout_sec = max(1.0, min(self.timeout_sec, float(opts.get("http_timeout_sec") or DEFAULT_HTTP_TIMEOUT_SEC)))
        self.max_retries = max(0, int(opts.get("max_retries", DEFAULT_MAX_RETRIES)))
        self.max_hops = max(1, int(opts.get("max_hops") or DEFAULT_MAX_HOPS))
        self.forward_tools = bool(opts.get("forward_tools", False))
        self.forward_attachments = bool(opts.get("forward_attachments", True))
        self.context_mode = str(opts.get("context_mode") or "summary_and_recent").lower()
        self.extra_headers: dict[str, str] = {
            str(k): str(v) for k, v in (opts.get("headers") or {}).items()
        }
        self.room_id = str(opts.get("_room_id") or "")
        self.character_id = str(opts.get("_character_id") or "")
        self._limit = int(opts.get("context_limit") or DEFAULT_CONTEXT_LIMIT)
        self._secret = _resolve_secret(opts)

        self._history: list[dict[str, str]] = [
            {"speaker": str(m.get("speaker") or ""), "text": str(m.get("text") or "")}
            for m in (spec.history or [])
        ][-DEFAULT_RECENT_HISTORY:]
        self._tokens = len(spec.system_context) // 2
        self._cancelled = False
        self._active_job_id: Optional[str] = None

    def _signed_headers(self, request_id: str, raw_body: bytes) -> dict[str, str]:
        ts = str(int(time.time()))
        headers = {
            **self.extra_headers,
            "X-TTL-Request-Id": request_id,
            "X-TTL-Timestamp": ts,
        }
        if self._secret:
            headers["X-TTL-Signature"] = sign_request(self._secret, ts, raw_body)
        return headers

    async def _request(
        self,
        method: str,
        url: str,
        *,
        request_id: str,
        payload: Optional[dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> tuple[int, dict[str, Any], str]:
        raw_body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        backoff = 0.25
        for attempt in range(self.max_retries + 1):
            headers = self._signed_headers(request_id, raw_body)
            status, data, text = await asyncio.to_thread(
                _http_json_sync,
                method,
                url,
                payload=payload,
                headers=headers,
                timeout=timeout or self.http_timeout_sec,
            )
            if status in (401, 403):
                raise errors.TTLError("F600", "adapter.webhook", "auth", f"http_{status}:{_safe_detail(text)}")
            if status in _RETRYABLE_STATUS and attempt < self.max_retries:
                errors.minor("M600", "adapter.webhook", "retry", f"http_{status}", f"attempt={attempt + 1}")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 4.0)
                continue
            return status, data, text
        raise errors.TTLError("F603", "adapter.webhook", "retry_exhausted", "retryable_http_failed")

    def _build_context(self) -> dict[str, Any]:
        ctx: dict[str, Any] = {"recent_history": list(self._history[-DEFAULT_RECENT_HISTORY:])}
        if self.context_mode == "full":
            ctx["system_prompt"] = self.spec.system_context
        elif self.context_mode == "summary_and_recent":
            ctx["system_prompt"] = self.spec.system_context[:DEFAULT_SUMMARY_CHARS]
        # recent_only は system_prompt を送らない（接続先エージェント固有の人格と衝突させない）
        return ctx

    def _encode_attachments(self, images: Optional[list[tuple[str, bytes]]]) -> list[dict[str, Any]]:
        if not images:
            return []
        out: list[dict[str, Any]] = []
        for mime, blob in images:
            item: dict[str, Any] = {"mime": mime, "bytes": len(blob)}
            if self.forward_attachments:
                item["data_b64"] = base64.b64encode(blob).decode("ascii")
            out.append(item)
        return out

    async def _poll_job(self, job_id: str, request_id: str, deadline: float) -> dict[str, Any]:
        if not self.status_url:
            raise errors.TTLError("F603", "adapter.webhook", "config", "status_url_required_for_async_job")
        poll_url = _format_job_url(self.status_url, job_id, field_name="status_url")
        interval = self.poll_interval_sec
        self._active_job_id = job_id
        try:
            while True:
                if self._cancelled:
                    await self._send_cancel(job_id)
                    return {"job_id": job_id, "status": "cancelled"}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    await self._send_cancel(job_id)
                    raise errors.TTLError("F603", "adapter.webhook", "timeout", f"job_timeout:{job_id}")
                await asyncio.sleep(min(interval, max(0.05, remaining)))
                if self._cancelled:
                    await self._send_cancel(job_id)
                    return {"job_id": job_id, "status": "cancelled"}
                status, data, raw = await self._request(
                    "GET",
                    poll_url,
                    request_id=request_id,
                    timeout=min(self.http_timeout_sec, max(1.0, deadline - time.monotonic())),
                )
                if status >= 400:
                    raise errors.TTLError("F603", "adapter.webhook", "poll_http", f"http_{status}:{_safe_detail(raw)}")
                job_status = str(data.get("status") or "").lower()
                if job_status in ("completed", "done", "succeeded"):
                    return data
                if job_status == "cancelled":
                    errors.minor("M681", "adapter.webhook", "cancelled", self.room_id or "-", job_id)
                    return data
                if job_status in ("failed", "error"):
                    err = _safe_detail(str(data.get("error") or raw))
                    raise errors.TTLError("F603", "adapter.webhook", "job_failed", f"{job_id}:{err}")
                interval = min(interval * 1.5, self.max_poll_interval_sec)
        finally:
            if self._active_job_id == job_id:
                self._active_job_id = None

    async def _send_cancel(self, job_id: str) -> None:
        if not self.cancel_url or not job_id:
            return
        try:
            url = _format_job_url(self.cancel_url, job_id, field_name="cancel_url")
            await self._request(
                "POST",
                url,
                request_id=f"cancel-{uuid.uuid4().hex[:12]}",
                payload={"job_id": job_id, "reason": "user_cancelled"},
                timeout=5.0,
            )
        except Exception:
            # 中断通知の失敗でカーネルのキャンセル自体は止めない
            pass

    async def _dispatch_turn(
        self,
        *,
        sender_role: str,
        text: str,
        tools: list[ToolSpec],
        force_tool: Optional[str] = None,
        images: Optional[list[tuple[str, bytes]]] = None,
        tool_results: Optional[list[ToolResult]] = None,
    ) -> AsyncIterator[Delta]:
        self._cancelled = False
        hop_count = int(self.spec.options.get("_hop_count") or 1)
        if hop_count > self.max_hops:
            errors.minor("M680", "adapter.webhook", "hop_limit", self.character_id or "-", f"hop={hop_count}")
            yield Delta("done", reason="hop_limit")
            return

        request_id = f"req_{uuid.uuid4().hex[:16]}"
        turn_id = str(self.spec.options.get("_turn_id") or f"turn_{uuid.uuid4().hex[:12]}")
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "request_id": request_id,
            "turn_id": turn_id,
            "room_id": self.room_id,
            "character_id": self.character_id,
            "model": self.spec.model,
            "model_kind": self.spec.model_kind,
            "hop_count": hop_count,
            "sender": {"role": sender_role, "id": sender_role},
            "message": {
                "text": text,
                "attachments": self._encode_attachments(images),
            },
            "context": self._build_context(),
        }
        if self.forward_tools and tools:
            payload["tools"] = _tool_defs(tools)
            if force_tool:
                payload["force_tool"] = force_tool
        if tool_results is not None:
            payload["tool_results"] = [
                {
                    "call_id": r.call_id,
                    "name": r.name,
                    "content": r.content,
                    "is_error": r.is_error,
                }
                for r in tool_results
            ]

        deadline = time.monotonic() + self.timeout_sec
        status, data, raw = await self._request(
            "POST",
            self.endpoint,
            request_id=request_id,
            payload=payload,
            timeout=self.http_timeout_sec,
        )
        if status >= 400:
            raise errors.TTLError("F603", "adapter.webhook", "http_error", f"http_{status}:{_safe_detail(raw)}")

        job_status = str(data.get("status") or "").lower()
        job_id = str(data.get("job_id") or "").strip()
        is_async = status == 202 or job_status in ("queued", "running") or (self.mode == "async" and bool(job_id))
        if is_async:
            if self.mode == "sync":
                raise errors.TTLError("F603", "adapter.webhook", "mode_mismatch", "received_async_in_sync_mode")
            if not job_id:
                raise errors.TTLError("F603", "adapter.webhook", "protocol", "async_response_missing_job_id")
            data = await self._poll_job(job_id, request_id, deadline)
            if str(data.get("status") or "").lower() == "cancelled":
                yield Delta("done", reason="cancelled")
                return
        elif job_status in ("failed", "error"):
            err = _safe_detail(str(data.get("error") or raw))
            raise errors.TTLError("F603", "adapter.webhook", "remote_failed", err)

        reply = data.get("reply_text")
        if reply is None:
            reply = data.get("text")
        if reply is None and "raw_text" in data:
            reply = data["raw_text"]
        reply_text = str(reply or "")

        if text:
            self._history.append({"speaker": sender_role, "text": text})
        if reply_text:
            self._history.append({"speaker": self.character_id or "assistant", "text": reply_text})
        self._history = self._history[-DEFAULT_RECENT_HISTORY:]

        for i in range(0, len(reply_text), 24):
            if self._cancelled:
                return
            yield Delta("text", text=reply_text[i : i + 24])

        raw_calls = data.get("tool_calls") or []
        emitted_calls = False
        if self.forward_tools and isinstance(raw_calls, list):
            for idx, tc in enumerate(raw_calls):
                if not isinstance(tc, dict) or not tc.get("name"):
                    continue
                emitted_calls = True
                call_id = str(tc.get("call_id") or tc.get("id") or f"wh-{idx + 1}")
                args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                yield Delta("tool_call", tool_call=ToolCall(call_id, str(tc["name"]), args))

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tokens = int(usage.get("tokens") or usage.get("total_tokens") or 0)
        if tokens > 0:
            self._tokens = tokens
        else:
            self._tokens += (len(text) + len(reply_text)) // 2
        yield Delta("usage", tokens=self._tokens)
        yield Delta("done", reason="tool_use" if emitted_calls else "end")

    async def send(
        self,
        text: str,
        tools: list[ToolSpec],
        force_tool: Optional[str] = None,
        images: Optional[list[tuple[str, bytes]]] = None,
        assembled: Optional[Any] = None,
    ) -> AsyncIterator[Delta]:
        async for d in self._dispatch_turn(
            sender_role="user",
            text=text,
            tools=tools,
            force_tool=force_tool,
            images=images,
        ):
            yield d

    async def send_tool_results(self, results: list[ToolResult], tools: list[ToolSpec]) -> AsyncIterator[Delta]:
        summary = "\n".join(f"[{r.name}] {r.content}" for r in results)
        async for d in self._dispatch_turn(
            sender_role="tool",
            text=summary,
            tools=tools,
            tool_results=results,
        ):
            yield d

    async def health_check(self) -> dict[str, Any]:
        """確認用の疎通チェック（health_url へ GET）。"""
        if not self.health_url:
            raise errors.TTLError("F603", "adapter.webhook", "config", "health_url_missing")
        status, data, raw = await self._request(
            "GET",
            self.health_url,
            request_id=f"health-{uuid.uuid4().hex[:12]}",
            timeout=min(10.0, self.http_timeout_sec),
        )
        return {"ok": 200 <= status < 300, "status": status, "body": data or raw}

    def count_tokens(self) -> int:
        return self._tokens

    def context_limit(self) -> int:
        return self._limit

    async def cancel(self) -> None:
        self._cancelled = True
        if self._active_job_id:
            await self._send_cancel(self._active_job_id)

    async def close(self) -> None:
        self._cancelled = True


class WebhookAdapter:
    adapter_id = "webhook"
    hears_audio = False

    def open_session(self, spec: SessionSpec) -> WebhookSession:
        return WebhookSession(spec)

    async def health_check(self, options: dict[str, Any]) -> dict[str, Any]:
        spec = SessionSpec(model="health", system_context="", options=dict(options))
        session = self.open_session(spec)
        try:
            return await session.health_check()
        finally:
            await session.close()


def create_adapter() -> WebhookAdapter:
    return WebhookAdapter()
