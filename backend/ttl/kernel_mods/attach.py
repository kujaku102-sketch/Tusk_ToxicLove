"""カーネルのモジュール：発言の添付（画像・声・ファイル・選択範囲・コンソール・検索結果）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .. import errors
from ..characters import Character
from ..rooms import Room

if TYPE_CHECKING:
    from ..kernel import Turn


class AttachOps:
    """添付を読んでモデルに渡す形にする。self は Kernel。"""

    def _attachment_images(self, room: Room, attachments: list[dict[str, Any]]) -> list[tuple[str, bytes]]:
        """kind: image の添付を読む（ワークスペースの path か、画面から来た data）。読めないものは捨てる。"""
        import base64

        from ..tools import IMAGE_TYPES, MAX_IMAGE_BYTES, ToolError, safe_path

        out: list[tuple[str, bytes]] = []
        for a in attachments:
            if a.get("kind") != "image":
                continue
            try:
                if a.get("data"):
                    raw = str(a["data"])
                    mime = str(a.get("mime") or "")
                    if raw.startswith("data:"):
                        head, raw = raw.split(",", 1)
                        mime = mime or head[5:].split(";", 1)[0]
                    data = base64.b64decode(raw)
                else:
                    p = safe_path(self.workspace_for(room), str(a.get("path", "")))
                    mime = IMAGE_TYPES.get(p.suffix.lower(), "")
                    data = p.read_bytes()
            except (ToolError, OSError, ValueError) as exc:
                errors.minor("M040", "router", "attachment", str(a.get("path") or a.get("name") or "-"), repr(exc))
                continue
            if mime not in IMAGE_TYPES.values() or not data or len(data) > MAX_IMAGE_BYTES:
                errors.minor("M040", "router", "attachment", str(a.get("name") or a.get("path") or "-"),
                             f"image_rejected mime={mime} size={len(data)}")
                continue
            out.append((mime, data))
        return out

    def _attachment_audio(self, attachments: list[dict[str, Any]]) -> list[tuple[str, bytes]]:
        """kind: audio の添付（画面が録った声、data URL）を読む。文字起こしはしない。"""
        from .. import voice

        out: list[tuple[str, bytes]] = []
        for a in attachments:
            if a.get("kind") != "audio":
                continue
            raw = str(a.get("data") or "")
            mime = str(a.get("mime") or "")
            if raw.startswith("data:"):
                mime = mime or raw[5:].split(",", 1)[0].split(";", 1)[0]
            try:
                data = voice.decode(raw)
            except voice.VoiceError as exc:
                errors.minor("M730", "router", "attachment", "audio", str(exc))
                continue
            mime = voice.plain_mime(mime)
            if not mime.startswith("audio/"):
                errors.minor("M730", "router", "attachment", "audio", f"audio_rejected mime={mime}")
                continue
            out.append((mime, data))
        return out

    async def _heard_for(self, turn: Turn, char: Character, fresh: bool, kind: str = "chat") -> tuple[list[tuple[str, bytes]], str]:
        """このキャラに渡す声と、プロンプトに添える一言。
        声を聞けるアダプタ（Gemini など）には録った声をそのまま渡す。聞けないアダプタ（Claude）にだけ、1回文字にして渡す。"""
        if not turn.audio or not fresh:
            return [], ""
        if getattr(self.adapters.get(char.adapter_for(kind)), "hears_audio", False):
            return list(turn.audio), "🎤 ユーザーの声が付いてる。聞いて、その中身に返事して。"
        if turn.heard_text is None:
            from .. import voice

            texts = []
            for mime, data in turn.audio:
                try:
                    texts.append(await voice.transcribe_bytes(data, mime, self.settings.get("voice.model")))
                except voice.VoiceError:
                    pass
            turn.heard_text = " ".join(t for t in texts if t)
        if turn.heard_text:
            return [], f"🎤 ユーザーの声（文字にしたもの）：{turn.heard_text}"
        return [], "🎤 ユーザーの声が届いたけど、聞き取れなかった。"


def _one_line(v: Any) -> str:
    return " ".join(str(v if v is not None else "").split()).replace("]", ")")[:160]


def _fence(body: str) -> str:
    """囲みの ``` を、中身に出てくる一番長い ` の並びより長くする（出力に ``` が入っていても閉じない）。"""
    import re as _re

    longest = max((len(m) for m in _re.findall(r"`+", body)), default=0)
    return "`" * max(3, longest + 1)


def _format_attachment(a: dict[str, Any]) -> str:
    """添付をプロンプト用の文字にする。選択範囲メンション（docs/spec/07）・ファイル・画像。"""
    kind = a.get("kind")
    if kind == "file":
        note = "（ワークスペースの外なので read_artifact では読めない）" if a.get("outside_workspace") \
            else "（中身は read_artifact で読める）"
        return f"\n\n[📎 {a.get('path', '?')}]{note}"
    if kind == "image":
        return f"\n\n[🖼 {a.get('path') or a.get('name') or '画像'}]"
    if kind == "audio":
        sec = int(float(a.get("seconds") or 0))
        return f"\n\n[🎤 {sec // 60}:{sec % 60:02d}]"
    if kind == "console":
        body = str(a.get("text") or "")[-6000:]
        fence = _fence(body)
        return (f"\n\n[💻 $ {_one_line(a.get('command'))} · {_one_line(a.get('exit_code'))}]"
                f"（cwd={_one_line(a.get('cwd') or '.')}）\n{fence}text\n{body}\n{fence}")
    if kind == "grep":
        hits = [h for h in (a.get("hits") or []) if isinstance(h, dict)][:60]
        body = "\n".join(f"{h.get('path', '?')}:{h.get('line', '?')}: {str(h.get('text') or '')[:200]}" for h in hits)
        fence = _fence(body)
        more = "+" if a.get("truncated") else ""
        return (f"\n\n[🔍 {_one_line(a.get('query'))} · {len(hits)}{more}]（中身は read_artifact で読める）"
                f"\n{fence}text\n{body}\n{fence}")
    if kind != "selection":
        return ""
    path = a.get("path", "?")
    s, e = a.get("start_line"), a.get("end_line")
    loc = f":L{s}-L{e}" if s else ""
    note = "（ワークスペースの外なので read_artifact では読めない）" if a.get("outside_workspace") else ""
    lang = a.get("language", "")
    return f"\n\n[📌 {path}{loc}]{note}\n```{lang}\n{a.get('text', '')}\n```"
