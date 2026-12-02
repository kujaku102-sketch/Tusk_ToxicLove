"""機能モジュール：Web 検索／取得・画像生成・音声文字起こし。"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Callable, Optional

from .. import errors
from ..adapters import ToolSpec
from ..tools import IMAGE_TYPES, MAX_OUTPUT_CHARS, ToolError, _rel, _truncate

WEB_SPECS: list[ToolSpec] = [
    ToolSpec(
        "web_search",
        "ウェブを検索して最新の情報や分からないことを調べる。出典の URL つきで短いまとめを返す。",
        {"type": "object", "properties": {"query": {"type": "string", "description": "検索したいこと"}},
         "required": ["query"]},
    ),
    ToolSpec(
        "web_fetch",
        "指定した URL（http / https）のページを読んでテキストにする。URL の中身を確かめたい時に使う。",
        {"type": "object", "properties": {"url": {"type": "string", "description": "http:// か https:// の URL"}},
         "required": ["url"]},
    ),
]

IMAGE_SPEC = ToolSpec(
    "generate_image",
    "絵や図を描いてワークスペースに保存し、右の画面に開いて見せる。元の画像（source）を渡すと編集もできる。",
    {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "描きたい絵の説明（構図・雰囲気・色など）"},
            "path": {"type": "string", "description": "保存先の相対パス（省略すると images/日時.png）"},
            "aspect_ratio": {"type": "string", "description": "縦横比（例: 1:1, 16:9, 3:4。省略可）"},
            "source": {"type": "string", "description": "編集元の画像の相対パス（描き直す時だけ）"},
        },
        "required": ["prompt"],
    },
)


async def _t_web_search(tb: Any, query: str) -> str:
    from .. import web

    if not tb.ctx.web_enabled:
        raise ToolError("ウェブは設定で切ってある")
    try:
        return _truncate(
            await web.search(query, backend=tb.ctx.web_search_backend, model=tb.ctx.web_search_model),
            MAX_OUTPUT_CHARS,
        )
    except web.WebError as exc:
        raise ToolError(str(exc))


async def _t_web_fetch(tb: Any, url: str) -> str:
    from .. import web

    if not tb.ctx.web_enabled:
        raise ToolError("ウェブは設定で切ってある")
    try:
        return await asyncio.to_thread(web.fetch, url, max_chars=tb.ctx.web_fetch_max_chars)
    except web.WebError as exc:
        raise ToolError(str(exc))


async def _t_generate_image(
    tb: Any, prompt: str, path: str | None = None, aspect_ratio: str | None = None, source: str | None = None
):
    if not tb.ctx.image_enabled:
        raise ToolError("画像生成は設定で切ってある")
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        errors.minor("M302", "tools", "generate_image", tb.ctx.image_model, "no_gemini_key")
        raise ToolError("画像生成には GEMINI_API_KEY が要る（ttl setup で入れられる）")
    from google import genai
    from google.genai import types

    out = tb._p(path or f"images/{time.strftime('%Y%m%d-%H%M%S')}.png")
    if out.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        out = out.with_suffix(".png")
    contents: list[Any] = [prompt]
    if source:
        sp = tb._p(source)
        mime = IMAGE_TYPES.get(sp.suffix.lower())
        if not sp.is_file() or not mime:
            raise ToolError(f"元にする画像が読めない: {source}")
        contents.append(types.Part.from_bytes(data=sp.read_bytes(), mime_type=mime))
    cfg: dict[str, Any] = {"response_modalities": ["IMAGE", "TEXT"]}
    if aspect_ratio:
        cfg["image_config"] = types.ImageConfig(aspect_ratio=aspect_ratio)
    try:
        client = genai.Client(api_key=key)
        resp = await client.aio.models.generate_content(
            model=tb.ctx.image_model, contents=contents, config=types.GenerateContentConfig(**cfg)
        )
    except Exception as exc:
        errors.minor("M302", "tools", "generate_image", tb.ctx.image_model, repr(exc)[:200])
        raise ToolError(f"描けなかった（{tb.ctx.image_model}）: {type(exc).__name__}")
    data, mime, note = None, "image/png", []
    for cand in resp.candidates or []:
        for part in (cand.content.parts if cand.content and cand.content.parts else []):
            inline = getattr(part, "inline_data", None)
            if inline is not None and inline.data and data is None:
                data, mime = inline.data, inline.mime_type or "image/png"
            elif getattr(part, "text", None):
                note.append(part.text.strip())
    if not data:
        errors.minor("M302", "tools", "generate_image", tb.ctx.image_model, "no_image_in_response")
        raise ToolError("画像が返ってこなかった" + (f"：{' '.join(note)[:200]}" if note else ""))
    ext = {"image/jpeg": ".jpg", "image/webp": ".webp"}.get(mime, ".png")
    if out.suffix.lower() != ext and not path:
        out = out.with_suffix(ext)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    rel = _rel(tb.ctx.workspace, out)
    if tb.ctx.open_artifact:
        r = tb.ctx.open_artifact({"path": rel})
        if asyncio.iscoroutine(r):
            await r
    return f"描いて保存した: {rel}（{len(data) // 1000} KB、右の画面に開いた）", [(mime, data)]


class MediaWebModule:
    module_id = "media_web"

    def commands(self) -> dict[str, Callable[..., Any]]:
        async def transcribe(k, a):
            from .. import voice

            try:
                text = await voice.transcribe(a["data"], a.get("mime", "audio/webm"), k.settings.get("voice.model"))
            except voice.VoiceError as exc:
                raise ValueError(f"M330 {exc}") from None
            return {"text": text}

        return {"voice.transcribe": transcribe}

    def tool_specs(self, tb: Any) -> list[ToolSpec]:
        out: list[ToolSpec] = []
        if tb.ctx.web_enabled:
            out.extend(WEB_SPECS)
        if tb.ctx.image_enabled:
            out.append(IMAGE_SPEC)
        return out

    def tool_handler(self, tb: Any, name: str) -> Optional[Callable[..., Any]]:
        if name == "web_search":
            return lambda **kw: _t_web_search(tb, **kw)
        if name == "web_fetch":
            return lambda **kw: _t_web_fetch(tb, **kw)
        if name == "generate_image":
            return lambda **kw: _t_generate_image(tb, **kw)
        return None


def create_module() -> MediaWebModule:
    return MediaWebModule()
