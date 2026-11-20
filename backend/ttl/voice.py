"""🎤 音声入力（ARCHITECTURE §3.1 の音声入力バー）。

画面が録った声（webm / ogg / wav など）は、文字にせず添付（kind: audio）として room.post に乗せ、
声を聞けるモデル（Gemini）にそのまま渡す。ここにあるのは、その読み込みと、
声を聞けないアダプタ（Claude）に渡す時だけ使う文字起こし（Gemini に聞かせて文字だけ返す）。
キーは GEMINI_API_KEY だけ [A8]。失敗は M330。
"""

from __future__ import annotations

import base64
import os
from typing import Any

from . import errors

MAX_AUDIO_BYTES = 15_000_000
DEFAULT_MODEL = "gemini-3.5-flash-lite"
PROMPT = ("この音声を日本語の文字に起こして、起こした文字だけを返して。"
          "句読点は自然に付ける。聞き取れない時は何も返さない。説明や前置きは書かない。")


class VoiceError(Exception):
    pass


def decode(data: str) -> bytes:
    """data: URL か素の base64 を受け取る。"""
    if data.startswith("data:"):
        data = data.split(",", 1)[-1]
    try:
        raw = base64.b64decode(data, validate=False)
    except (ValueError, TypeError) as exc:
        raise VoiceError(f"base64 を読めない: {exc}") from exc
    if not raw:
        raise VoiceError("音声が空")
    if len(raw) > MAX_AUDIO_BYTES:
        raise VoiceError(f"音声が大きすぎる（{len(raw) // 1_000_000} MB）")
    return raw


def plain_mime(mime: str) -> str:
    # ブラウザの "audio/webm;codecs=opus" は Gemini が読めない形があるので素の型にそろえる
    return (mime or "audio/webm").split(";", 1)[0].strip() or "audio/webm"


async def transcribe(data: str, mime: str, model: str | None = None, client: Any = None) -> str:
    return await transcribe_bytes(decode(data), mime, model, client)


async def transcribe_bytes(raw: bytes, mime: str, model: str | None = None, client: Any = None) -> str:
    if client is None:
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            errors.minor("M330", "voice", "transcribe", "-", "GEMINI_API_KEY_not_set")
            raise VoiceError("GEMINI_API_KEY が無い")
        from google import genai

        client = genai.Client(api_key=key)
    from google.genai import types

    try:
        res = await client.aio.models.generate_content(
            model=model or DEFAULT_MODEL,
            contents=[types.Part.from_bytes(data=raw, mime_type=plain_mime(mime)), PROMPT],
        )
    except Exception as exc:  # SDK の例外の形はいろいろなので、まとめて M330
        errors.minor("M330", "voice", "transcribe", model or DEFAULT_MODEL, repr(exc)[:300])
        raise VoiceError(f"文字起こしに失敗: {exc}") from exc
    return (getattr(res, "text", None) or "").strip()
