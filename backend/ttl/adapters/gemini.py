"""gemini アダプタ（google-genai 公式 SDK・ステートレス generate_content_stream 呼び出し / docs/spec/11）。

API キーは環境変数 GEMINI_API_KEY（無ければ GOOGLE_API_KEY）だけ [A8]。

`client.chats` を廃止し、TTL カーネル側の SessionStore + ContextAssembler が組み立てた
4 層コンテキスト（Layer A: 静的ペルソナキャッシュ / Layer B: 毎ターン最新スナップショット /
Layer C: 自動掃除済みの短期履歴 / Layer D: 今回ターン）を毎ターン透過的に渡す。
同一ターン内のツール往復中だけ、プロバイダ固有の生パーツ（function_call / thought_signature 等）を
一時保持し、次のターンで丸ごと新鮮に組み直す。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from .. import errors, usage_log
from . import Delta, SessionSpec, ToolCall, ToolResult, ToolSpec

DEFAULT_CONTEXT_LIMIT = 1_000_000
RETRIES = 3
CACHE_TTL_SEC = 3600
CACHE_UNSUPPORTED_TTL_SEC = 7 * 86400

# (model, 中身のハッシュ, ツール名) -> (cachedContents の名前, 期限)。セッションをまたいで使い回す
_CACHES: dict[tuple[str, str, tuple], tuple[str, float]] = {}
_CACHE_FAILED: set[tuple[str, str, tuple]] = set()


def _load_unsupported_models(path: Optional[Path]) -> dict[str, float]:
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        models = data.get("models") if isinstance(data, dict) else {}
        if not isinstance(models, dict):
            return {}
        now = time.time()
        return {str(k): float(v) for k, v in models.items() if isinstance(v, (int, float)) and float(v) > now}
    except (OSError, ValueError, TypeError):
        return {}


def _is_cache_unsupported(model: str, path: Optional[Path]) -> bool:
    if path is None or not model:
        return False
    return model in _load_unsupported_models(path)


def _mark_cache_unsupported(model: str, path: Optional[Path], ttl_sec: int = CACHE_UNSUPPORTED_TTL_SEC) -> None:
    if path is None or not model:
        return
    try:
        models = _load_unsupported_models(path)
        models[model] = time.time() + max(60, int(ttl_sec))
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"models": models}, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _is_model_cache_unsupported_error(exc: BaseException) -> bool:
    """404 / 未サポート系のキャッシュ作成失敗か（ネットワーク一時障害と区別して永続学習する）。"""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    msg = f"{type(exc).__name__} {exc}".lower()
    if code in (404, 400) and any(k in msg for k in ("not found", "not_found", "not supported", "unsupported", "cached")):
        return True
    return "404" in msg and ("not_found" in msg or "not found" in msg)


def _api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise errors.TTLError("F600", "adapter.gemini", "auth", "GEMINI_API_KEY_not_set")
    return key


def _tools_config(tools: list[ToolSpec]):
    from google.genai import types

    if not tools:
        return None
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
                for t in tools
            ]
        )
    ]


def _append_content(contents: list[Any], role: str, parts: list[Any]) -> None:
    """同じ role が連続する時は parts を結合して Gemini の交互ロール制約を守る。"""
    from google.genai import types

    if not parts:
        return
    if contents and getattr(contents[-1], "role", None) == role:
        existing = list(contents[-1].parts or [])
        contents[-1] = types.Content(role=role, parts=existing + list(parts))
    else:
        contents.append(types.Content(role=role, parts=list(parts)))


def _is_network_error(exc: BaseException) -> bool:
    """ネットの一時的な切れか（httpx / httpx2 の通信系・OS の接続エラー）。待てば直るかもしれないものだけ。

    google-genai 3.6 以降は httpx2 を使うことがある。httpx2 の例外は httpx の例外の子ではないので両方見る。
    """
    import importlib

    for mod_name in ("httpx", "httpx2"):
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        transport = getattr(mod, "TransportError", None)
        if isinstance(transport, type) and isinstance(exc, transport):
            return True
    return isinstance(exc, (ConnectionError, TimeoutError))

_THINKING_LEVELS: dict[str, str] = {
    "minimal": "MINIMAL",
    "low": "LOW",
    "medium": "MEDIUM",
    "mid": "MEDIUM",
    "high": "HIGH",
    "max": "HIGH",
}


def _is_thinking_unsupported_error(exc: BaseException) -> bool:
    """thinking_config / thinking_level が非対応モデルで 400 を返したか。"""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code != 400:
        return False
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(k in msg for k in ("thinking", "thought"))


class GeminiSession:
    def __init__(self, client: Any, spec: SessionSpec):
        self.client = client
        self.spec = spec
        self._tokens = 0
        self._limit = int(spec.options.get("context_limit") or DEFAULT_CONTEXT_LIMIT)
        self._cancelled = False
        self._thinking_disabled = False
        self._cache_key: Optional[tuple] = None
        self._cache_name: Optional[str] = None
        disabled = {str(m).strip() for m in (spec.options.get("cache_disabled_models") or []) if str(m).strip()}
        raw_caps = spec.options.get("cache_caps_path")
        self._cache_caps_path: Optional[Path] = Path(str(raw_caps)) if raw_caps else None
        self._use_cache = (
            bool(spec.options.get("context_cache", True))
            and bool(spec.cache_prefix)
            and spec.model not in disabled
        )
        # 同一ターン内のツール往復用バッファ（毎ターンの send() で新規構築）
        self._turn_contents: list[Any] = []
        self._turn_assembled: Optional[Any] = None
        # このターン（send から続くツールの往復）でキャッシュを使わないか。ターンの頭で決めて、往復の途中で変えない
        self._turn_cache_off = False
        # assembled 未指定（単体直接呼び出し）時のステートレス履歴
        self._fallback_contents: list[Any] = []
        self._preamble_sent = False

    # ---------------------------------------------------------------- 文脈キャッシュ

    def _static_prefix(self, assembled: Optional[Any]) -> str:
        if assembled is not None and getattr(assembled, "layer_a_static", ""):
            return str(assembled.layer_a_static)
        return self.spec.cache_prefix or ""

    def _rest(self) -> str:
        """assembled 未指定時のキャッシュ外前提テキスト。"""
        if self.spec.cache_prefix and self.spec.system_context.startswith(self.spec.cache_prefix):
            return self.spec.system_context[len(self.spec.cache_prefix):].lstrip("-\n ")
        return ""

    async def _cached_name(self, tools: list[ToolSpec], static_text: str) -> Optional[str]:
        from google.genai import types

        if not self._use_cache or not static_text:
            return None
        who = self.spec.cache_key or "-"
        if _is_cache_unsupported(self.spec.model, self._cache_caps_path):
            self._use_cache = False
            usage_log.record("skip", who=who, model=self.spec.model, reason="キャッシュ非対応モデル")
            return None
        sig = tuple(t.name for t in tools)
        digest = hashlib.sha256(static_text.encode("utf-8")).hexdigest()[:16]
        key = (self.spec.model, digest, sig)
        if key in _CACHE_FAILED:
            usage_log.record("skip", who=who, model=self.spec.model, reason="前に作れなかった")
            return None
        hit = _CACHES.get(key)
        if hit and hit[1] > time.time() + 60:
            self._cache_key = key
            usage_log.record("reuse", who=who, model=self.spec.model, name=hit[0], left_sec=int(hit[1] - time.time()))
            return hit[0]
        ttl = int(self.spec.options.get("cache_ttl_sec") or CACHE_TTL_SEC)
        started = time.monotonic()
        try:
            cache = await self.client.aio.caches.create(
                model=self.spec.model,
                config=types.CreateCachedContentConfig(
                    display_name=f"ttl:{self.spec.cache_key}"[:120],
                    system_instruction=static_text,
                    tools=_tools_config(tools),
                    ttl=f"{ttl}s",
                ),
            )
        except Exception as exc:
            _CACHE_FAILED.add(key)
            self._use_cache = False
            if _is_model_cache_unsupported_error(exc):
                _mark_cache_unsupported(self.spec.model, self._cache_caps_path)
            errors.minor("M602", "adapter.gemini", "cache", self.spec.model, repr(exc)[:300])
            usage_log.record("fail", who=who, model=self.spec.model, reason=repr(exc)[:300])
            return None
        meta = getattr(cache, "usage_metadata", None)
        usage_log.record("create", who=who, model=self.spec.model, name=cache.name, ttl_sec=ttl,
                         tokens=getattr(meta, "total_token_count", None),
                         ms=int((time.monotonic() - started) * 1000))
        _CACHES[key] = (cache.name, time.time() + ttl)
        self._cache_key = key
        return cache.name

    def _drop_cache(self, reason: str = "") -> None:
        if self._cache_key:
            usage_log.record("drop", who=self.spec.cache_key or "-", model=self.spec.model,
                             name=_CACHES.get(self._cache_key, ("",))[0] or None, reason=reason or None)
            _CACHES.pop(self._cache_key, None)
            _CACHE_FAILED.add(self._cache_key)
        self._use_cache = False
        self._cache_key = None
        self._cache_name = None

    # ---------------------------------------------------------------- 4層 contents 組み立て

    def _build_assembled_contents(
        self,
        assembled: Any,
        *,
        include_layer_b_in_contents: bool,
        images: Optional[list[tuple[str, bytes]]] = None,
    ) -> list[Any]:
        from google.genai import types

        contents: list[Any] = []
        # Layer C: 自動掃除済み短期履歴
        for msg in getattr(assembled, "layer_c_history", ()) or ():
            role = "model" if msg.role == "assistant" else "user"
            txt = (msg.text or "").strip()
            if txt:
                _append_content(contents, role, [types.Part(text=txt)])

        # Layer B（キャッシュ使用時は最新スナップショットを直前へ注入） + Layer D（今回ターン）
        cur_text = str(getattr(assembled, "layer_d_current", "") or "")
        if include_layer_b_in_contents:
            snap = str(getattr(assembled, "layer_b_snapshot", "") or "").strip()
            if snap:
                cur_text = f"【いまの最新状態・スナップショット】\n{snap}\n\n---\n\n{cur_text}" if cur_text else snap

        cur_parts: list[Any] = []
        if cur_text:
            cur_parts.append(types.Part(text=cur_text))
        for mime, data in images or []:
            cur_parts.append(types.Part.from_bytes(data=data, mime_type=mime))
        if not cur_parts:
            cur_parts.append(types.Part(text=" "))
        _append_content(contents, "user", cur_parts)
        return contents

    def _thinking_config(self) -> Optional[Any]:
        """spec.options（effort / thinking_level / thinking_budget / include_thoughts）から ThinkingConfig を組む。"""
        from google.genai import types

        if self._thinking_disabled:
            return None
        opts = self.spec.options or {}
        raw_budget = opts.get("thinking_budget")
        raw_level = opts.get("thinking_level")
        if raw_level is None:
            raw_level = opts.get("effort")
        include_thoughts = bool(opts.get("include_thoughts", False))

        kwargs: dict[str, Any] = {}
        if raw_budget is not None and not isinstance(raw_budget, bool):
            try:
                kwargs["thinking_budget"] = int(raw_budget)
            except (TypeError, ValueError):
                pass
        elif raw_level is not None:
            norm = str(raw_level).strip().lower()
            if norm in ("off", "none", "0", "false"):
                kwargs["thinking_budget"] = 0
            elif norm in _THINKING_LEVELS:
                kwargs["thinking_level"] = _THINKING_LEVELS[norm]

        if include_thoughts and kwargs.get("thinking_budget") != 0:
            kwargs["include_thoughts"] = True
        if not kwargs:
            return None
        return types.ThinkingConfig(**kwargs)

    def _generation_kwargs(self) -> dict[str, Any]:
        """temperature / top_p / top_k / max_output_tokens / thinking_config を GenerateContentConfig へ渡す。"""
        opts = self.spec.options or {}
        out: dict[str, Any] = {}
        for key, cast in (
            ("temperature", float),
            ("top_p", float),
            ("top_k", int),
            ("max_output_tokens", int),
        ):
            val = opts.get(key)
            if val is not None and not isinstance(val, bool):
                try:
                    out[key] = cast(val)
                except (TypeError, ValueError):
                    pass
        if opts.get("response_mime_type"):
            out["response_mime_type"] = str(opts["response_mime_type"])
        tcfg = self._thinking_config()
        if tcfg is not None:
            out["thinking_config"] = tcfg
        return out

    async def _build_config(
        self,
        tools: list[ToolSpec],
        *,
        assembled: Optional[Any],
        force_tool: Optional[str] = None,
    ) -> tuple[Any, bool]:
        """(GenerateContentConfig, using_cache) を返す。"""
        from google.genai import types

        afc = types.AutomaticFunctionCallingConfig(disable=True)
        gen_kwargs = self._generation_kwargs()
        static_text = self._static_prefix(assembled)
        forced = bool(force_tool and any(t.name == force_tool for t in tools))

        # force_tool は cached_content と併用できないため、キャッシュ無しで送る。
        # ツールの往復（2往復目から）も同じターンのうちはキャッシュ無しのまま。途中で cached_content に切り替えると、
        # 1往復目に system_instruction に入れた Layer B（状態・ルール）が contents に無いまま消える
        if forced:
            self._turn_cache_off = True
        cache_name = None if (forced or self._turn_cache_off) else await self._cached_name(tools, static_text)
        self._cache_name = cache_name or None
        if cache_name:
            return types.GenerateContentConfig(
                cached_content=cache_name,
                automatic_function_calling=afc,
                **gen_kwargs,
            ), True

        if assembled is not None:
            # Explicit Cache 非使用時（Flash-lite 等の非対応モデル・閾値未満・context_cache=False・force_tool 時）も、
            # system_instruction は静的な Layer A のみに固定して Gemini の自動 Implicit Cache を効かせる。
            # 動的な Layer B は常に _build_assembled_contents 側（最新 user 直前）へ注入する。
            sys_inst = str(getattr(assembled, "layer_a_static", "") or "") or None
        else:
            sys_inst = self.spec.system_context

        cfg = types.GenerateContentConfig(
            system_instruction=sys_inst,
            tools=_tools_config(tools),
            automatic_function_calling=afc,
            **gen_kwargs,
        )
        if forced and force_tool:
            cfg = cfg.model_copy(
                update={
                    "tool_config": types.ToolConfig(
                        function_calling_config=types.FunctionCallingConfig(
                            mode="ANY",
                            allowed_function_names=[force_tool],
                        )
                    )
                }
            )
        return cfg, False

    async def _stream_contents(
        self,
        tools: list[ToolSpec],
        *,
        assembled: Optional[Any],
        force_tool: Optional[str] = None,
        rebuild_from_assembled: Optional[tuple[Any, Optional[list[tuple[str, bytes]]]]] = None,
    ) -> AsyncIterator[Delta]:
        from google.genai import errors as gerr
        from google.genai import types

        self._cancelled = False
        attempt = 0
        while True:
            config, using_cache = await self._build_config(tools, assembled=assembled, force_tool=force_tool)
            if rebuild_from_assembled is not None and not using_cache:
                self._turn_cache_off = True  # 1往復目がキャッシュ無し（Layer B は system 側）なら、このターンはずっと無し
            if rebuild_from_assembled is not None:
                asm, imgs = rebuild_from_assembled
                self._turn_contents = self._build_assembled_contents(
                    asm, include_layer_b_in_contents=True, images=imgs
                )
            elif using_cache and assembled is None and not self._preamble_sent and self._turn_contents:
                rest = self._rest()
                if rest:
                    first_parts = list(self._turn_contents[0].parts or [])
                    if first_parts and getattr(first_parts[0], "text", None):
                        first_parts[0] = types.Part(text=f"【このセッションの前提】\n{rest}\n\n---\n\n{first_parts[0].text}")
                        self._turn_contents[0] = types.Content(role=self._turn_contents[0].role, parts=first_parts)
                self._preamble_sent = True

            produced = False
            last_usage = None
            try:
                calls: list[ToolCall] = []
                model_parts: list[Any] = []
                pending_thoughts: list[str] = []
                stream = await self.client.aio.models.generate_content_stream(
                    model=self.spec.model,
                    contents=self._turn_contents,
                    config=config,
                )
                async for chunk in stream:
                    if self._cancelled:
                        return
                    usage = getattr(chunk, "usage_metadata", None)
                    if usage is not None and usage.total_token_count:
                        self._tokens = int(usage.total_token_count)
                        last_usage = usage
                    for cand in chunk.candidates or []:
                        content = cand.content
                        for part in (content.parts if content and content.parts else []):
                            model_parts.append(part)
                            if getattr(part, "thought", False):
                                if part.text:
                                    if produced:
                                        yield Delta("thought", text=part.text)
                                    else:
                                        pending_thoughts.append(part.text)
                                continue
                            if part.function_call is not None:
                                fc = part.function_call
                                calls.append(
                                    ToolCall(call_id=fc.id or fc.name, name=fc.name, args=dict(fc.args or {}))
                                )
                            elif part.text:
                                if not produced and pending_thoughts:
                                    for th in pending_thoughts:
                                        yield Delta("thought", text=th)
                                    pending_thoughts.clear()
                                produced = True
                                yield Delta("text", text=part.text)
                if pending_thoughts:
                    for th in pending_thoughts:
                        yield Delta("thought", text=th)
                    pending_thoughts.clear()
                if model_parts:
                    _append_content(self._turn_contents, "model", model_parts)
                for c in calls:
                    yield Delta("tool_call", tool_call=c)
                self._log_usage(last_usage, forced=bool(force_tool and not using_cache))
                yield Delta("usage", tokens=self._tokens)
                yield Delta("done", reason="tool_use" if calls else "end")
                return
            except gerr.APIError as exc:
                code = getattr(exc, "code", 0) or 0
                if not produced and not self._thinking_disabled and _is_thinking_unsupported_error(exc):
                    errors.minor("M602", "adapter.gemini", "thinking", self.spec.model, "unsupported_fallback")
                    self._thinking_disabled = True
                    continue
                if self._cache_key and not produced and code in (400, 403, 404) and "cach" in str(exc).lower():
                    errors.minor("M602", "adapter.gemini", "cache", self.spec.model, f"http_{code}_drop")
                    self._drop_cache(f"http_{code}")
                    continue
                if code in (401, 403):
                    raise errors.TTLError("F600", "adapter.gemini", "send", f"http_{code}") from exc
                if code == 404:
                    raise errors.TTLError("F602", "adapter.gemini", "send", f"model={self.spec.model}") from exc
                retryable = code == 429 or code >= 500
                if retryable and not produced and attempt < RETRIES:
                    attempt += 1
                    errors.minor("M600" if code == 429 else "M021", "adapter.gemini", "send",
                                 self.spec.model, f"http_{code}_retry_{attempt}")
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise errors.TTLError("F603", "adapter.gemini", "send", f"http_{code}") from exc
            except errors.TTLError:
                raise
            except Exception as exc:
                # SDK は接続切れ（httpx の ConnectError / ReadTimeout など）を APIError に包まずに投げる
                if not produced and attempt < RETRIES and _is_network_error(exc):
                    attempt += 1
                    errors.minor("M021", "adapter.gemini", "send", self.spec.model,
                                 f"{type(exc).__name__}_retry_{attempt}")
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise errors.TTLError("F603", "adapter.gemini", "send",
                                      f"{type(exc).__name__}:{str(exc)[:120]}") from exc

    def _log_usage(self, usage: Any, forced: bool) -> None:
        """応答1回分のトークン数。cached は明示（cachedContents）でも暗黙キャッシュでも付く。"""
        if usage is None:
            return
        thoughts = getattr(usage, "thoughts_token_count", None) or 0
        cand_out = getattr(usage, "candidates_token_count", None) or 0
        usage_log.record(
            "usage", who=self.spec.cache_key or "-", model=self.spec.model,
            cache=None if forced else self._cache_name,
            forced=True if forced else None,
            prompt=getattr(usage, "prompt_token_count", None) or 0,
            cached=getattr(usage, "cached_content_token_count", None) or 0,
            thoughts=thoughts or None,
            output=cand_out + thoughts,
            total=getattr(usage, "total_token_count", None) or 0,
        )

    async def send(
        self,
        text: str,
        tools: list[ToolSpec],
        force_tool: Optional[str] = None,
        images: Optional[list[tuple[str, bytes]]] = None,
        assembled: Optional[Any] = None,
    ) -> AsyncIterator[Delta]:
        from google.genai import types

        self._turn_assembled = assembled
        self._turn_cache_off = False  # 新しいターン。キャッシュを使うかはこのターンの1往復目で決める
        if assembled is not None:
            async for d in self._stream_contents(
                tools,
                assembled=assembled,
                force_tool=force_tool,
                rebuild_from_assembled=(assembled, images),
            ):
                yield d
            return

        # assembled 未指定の単体呼び出し用ステートレス経路
        parts: list[Any] = [types.Part(text=text)]
        for mime, data in images or []:
            parts.append(types.Part.from_bytes(data=data, mime_type=mime))
        _append_content(self._fallback_contents, "user", parts)
        self._turn_contents = self._fallback_contents
        async for d in self._stream_contents(tools, assembled=None, force_tool=force_tool):
            yield d

    async def send_tool_results(self, results: list[ToolResult], tools: list[ToolSpec]) -> AsyncIterator[Delta]:
        from google.genai import types

        parts = [
            types.Part.from_function_response(
                name=r.name, response={"error": r.content} if r.is_error else {"result": r.content}
            )
            for r in results
        ]
        parts += [types.Part.from_bytes(data=data, mime_type=mime) for r in results for mime, data in r.images]
        _append_content(self._turn_contents, "user", parts)
        async for d in self._stream_contents(tools, assembled=self._turn_assembled, force_tool=None):
            yield d

    def count_tokens(self) -> int:
        return self._tokens

    def context_limit(self) -> int:
        return self._limit

    async def cancel(self) -> None:
        self._cancelled = True

    async def close(self) -> None:
        self._turn_contents = []
        self._fallback_contents = []
        self._turn_assembled = None
        self._turn_cache_off = False


class GeminiAdapter:
    adapter_id = "gemini"
    hears_audio = True  # 声（🎤）をそのまま聞ける。images に audio/* も混ぜて渡す

    def __init__(self):
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=_api_key())
        return self._client

    def open_session(self, spec: SessionSpec) -> GeminiSession:
        if not spec.model:
            raise errors.TTLError("F602", "adapter.gemini", "open", "model_id_empty")
        return GeminiSession(self._get_client(), spec)


def create_adapter() -> GeminiAdapter:
    return GeminiAdapter()
