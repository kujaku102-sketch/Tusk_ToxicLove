"""Pipe 3: MemoryReaderPipe — キャラクター記憶層の完全 Read-Only スライス読み取りパイプ."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .errors import ERR_PATH_OUT_OF_SCOPE, PipeResult, WARN_MEMORY_NOT_FOUND

DEFAULT_ALLOWED_DIRS = (
    "long_term_memory",
    "20_INTERPRETATION",
    "10_SOURCE",
    "focus_cache/sessions",
)

DEFAULT_ALLOWED_FILES = (
    "focus_cache/clipboard.md",
    "focus_cache/current_focus.md",
)


_WIN_INVALID = '<>:"|?*'
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_person_dirname(name: str) -> str:
    """people/<呼び名>/ のフォルダ名にしてよい形にする。空なら ""。

    / と \\ は前の版と同じく "_" に、Windows で使えない文字（: * ? " < > |）と制御文字は落とす。
    ドライブ指定（"C:"）や ".." でキャラフォルダの外を指さないように、前後の空白と "." も落とす。
    """
    s = str(name or "").replace("/", "_").replace("\\", "_")
    s = "".join(ch for ch in s if ch not in _WIN_INVALID and ord(ch) >= 0x20)
    s = s.strip(" .　")
    if s.split(".", 1)[0].upper() in _WIN_RESERVED:
        s = "_" + s
    return s


@dataclass
class MemoryReaderPipe:
    """記憶層を見る・持つツール（完全 Read-Only）.

    書き込み・削除・リネーム機能は一切持たない。
    ホワイトリスト外のパスやパストラバーサルは F042 で即時拒否する。
    """

    char_dir: Path
    max_lines: int = 80
    max_chars: int = 2500
    allowed_dirs: tuple[str, ...] = field(default_factory=lambda: DEFAULT_ALLOWED_DIRS)
    allowed_files: tuple[str, ...] = field(default_factory=lambda: DEFAULT_ALLOWED_FILES)
    denied_files: set[str] = field(default_factory=set)  # キャラフォルダ基準。グループで隠すファイルなど
    denied_dirs: set[str] = field(default_factory=set)  # キャラフォルダ基準。この下は丸ごと読めない（グループの個チャ記憶）
    denied_except: set[str] = field(default_factory=set)  # denied_dirs の中でも読んでよいファイル（そのルーム自身の手元メモ）

    def __post_init__(self) -> None:
        self.char_dir = Path(self.char_dir).resolve()
        self._resolved_dirs = tuple((self.char_dir / d).resolve() for d in self.allowed_dirs)
        self._resolved_files = tuple((self.char_dir / f).resolve() for f in self.allowed_files)

    def _resolve_and_validate(self, rel_path: str) -> tuple[Path | None, PipeResult | None]:
        raw = rel_path.strip().replace("\\", "/")
        if not raw or raw.startswith("/") or ":" in raw.split("/")[0]:
            return None, PipeResult(
                ok=False,
                code=ERR_PATH_OUT_OF_SCOPE,
                message=f"絶対パスまたは不正なパスは許可されていません: {rel_path!r}",
            )

        candidate = (self.char_dir / raw).resolve()
        if not candidate.is_relative_to(self.char_dir):
            return None, PipeResult(
                ok=False,
                code=ERR_PATH_OUT_OF_SCOPE,
                message=f"キャラ記憶フォルダ外へのアクセスは禁止されています: {rel_path!r}",
            )

        excepted = any(candidate == (self.char_dir / f).resolve() for f in self.denied_except)
        if any(candidate == (self.char_dir / f).resolve() for f in self.denied_files) or (
            not excepted and any(candidate.is_relative_to((self.char_dir / d).resolve()) for d in self.denied_dirs)
        ):
            return None, PipeResult(
                ok=False,
                code=ERR_PATH_OUT_OF_SCOPE,
                message=f"この場所では読めない記憶です: {rel_path!r}",
            )

        in_allowed_dir = any(candidate.is_relative_to(d) for d in self._resolved_dirs)
        is_allowed_file = candidate in self._resolved_files
        if not (in_allowed_dir or is_allowed_file):
            return None, PipeResult(
                ok=False,
                code=ERR_PATH_OUT_OF_SCOPE,
                message=f"許可された記憶レイヤー外のファイルにはアクセスできません: {rel_path!r}",
            )

        return candidate, None

    def read_memory(
        self,
        path: str,
        start_line: int = 1,
        end_line: int = 40,
    ) -> PipeResult:
        """キャラクターの記憶ファイルから指定範囲の行を読み取る（読み取り専用）."""
        resolved, err = self._resolve_and_validate(path)
        if err is not None or resolved is None:
            return err or PipeResult(ok=False, code=ERR_PATH_OUT_OF_SCOPE, message="アクセス拒否")

        if not resolved.exists() or not resolved.is_file():
            return PipeResult(
                ok=False,
                code=WARN_MEMORY_NOT_FOUND,
                message=f"指定された記憶ファイルが見つかりません: {path}",
            )

        try:
            start = max(1, int(start_line))
        except (TypeError, ValueError):
            start = 1  # モデルが "a" などを渡しても落ちずに先頭から
        try:
            requested_end = max(start, int(end_line))
        except (TypeError, ValueError):
            requested_end = start + self.max_lines - 1
        clamped_end = min(requested_end, start + self.max_lines - 1)

        all_lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
        total_lines = len(all_lines)
        if total_lines == 0:
            return PipeResult(
                ok=True,
                data={
                    "path": str(resolved.relative_to(self.char_dir)).replace("\\", "/"),
                    "start_line": 1,
                    "end_line": 0,
                    "total_lines": 0,
                    "content": "",
                    "truncated": False,
                    "has_more": False,
                },
            )

        if start > total_lines:
            start = max(1, total_lines - self.max_lines + 1)
        actual_end = min(clamped_end, total_lines)

        sliced = all_lines[start - 1 : actual_end]
        rendered_lines: list[str] = []
        used_chars = 0
        char_truncated = False
        last_included_line = start - 1

        for offset, line in enumerate(sliced):
            line_no = start + offset
            formatted = f"{line_no}: {line}"
            if used_chars + len(formatted) + 1 > self.max_chars and rendered_lines:
                char_truncated = True
                break
            rendered_lines.append(formatted)
            used_chars += len(formatted) + 1
            last_included_line = line_no

        has_more = last_included_line < total_lines
        data: dict[str, object] = {
            "path": str(resolved.relative_to(self.char_dir)).replace("\\", "/"),
            "start_line": start,
            "end_line": last_included_line,
            "total_lines": total_lines,
            "content": "\n".join(rendered_lines),
            "truncated": char_truncated or (actual_end < requested_end),
            "has_more": has_more,
        }
        if has_more:
            data["next_start_line"] = last_included_line + 1

        return PipeResult(ok=True, data=data)
