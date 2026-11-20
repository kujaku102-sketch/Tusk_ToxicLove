"""Pipe 4: BookmarkHintPipe — 発言直前に記憶ファイルの関連行番号（しおり候補）を提示する."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re

from .errors import WARN_BOOKMARK_INDEX_BROKEN
from .fulltext import FullTextIndex
from .semantic import SemanticIndex

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")


@dataclass(frozen=True)
class BookmarkHint:
    """1件の記憶しおり候補."""

    path: str
    start_line: int
    end_line: int
    matched_keywords: tuple[str, ...]
    label: str = ""
    score: float = 0.0

    def format_line(self, index: int) -> str:
        hits = ", ".join(self.matched_keywords[:4])
        suffix = f" ({self.label})" if self.label else ""
        return f"{index}. {self.path} (L{self.start_line}-L{self.end_line}) — hit: {hits}{suffix}"


@dataclass(frozen=True)
class _SectionSpan:
    heading: str
    start_line: int
    end_line: int
    body_lower: str


@dataclass
class BookmarkHintPipe:
    """記憶層に関連候補を出すパイプ（しおり出し装置 / Pre-turn Python フック）.

    associative_routes.json のキーワード・別名辞書と、対象 Markdown ファイルの
    見出し行番号インデックスをメモリ内で照合し、最大 max_hints 件の超軽量しおりを返す。
    辞書で当たらなかった分は、記憶 Markdown のメモリ上 FTS5 全文検索（Phase 2）で埋め、
    まだ枠が残れば埋め込みの意味検索（Phase 3、semantic を渡した時だけ）で埋める。
    LLM コール・外部 DB は使わない（意味検索の埋め込み API だけは呼ぶ。発言 1 回につき 1 回まで）。
    """

    char_dir: Path
    max_hints: int = 3
    default_window_lines: int = 40
    allowed_scopes: set[str] | None = None
    fulltext: bool = True
    _routes: list[dict] = field(default_factory=list, init=False)
    _section_cache: dict[str, list[_SectionSpan]] = field(default_factory=dict, init=False)
    last_error_code: str | None = field(default=None, init=False)
    _fts: FullTextIndex | None = field(default=None, init=False)
    semantic: SemanticIndex | None = None

    def __post_init__(self) -> None:
        self.char_dir = Path(self.char_dir).resolve()
        self.reload_index()
        if self.fulltext:
            self._fts = FullTextIndex(self.char_dir, window_lines=self.default_window_lines)

    @property
    def fulltext_error_code(self) -> str | None:
        """全文検索が使えない時のコード（M225）。使えていれば None."""
        return self._fts.last_error_code if self._fts is not None else None

    def _find_routes_file(self) -> Path | None:
        candidates = (
            self.char_dir / "focus_cache" / "associative_routes.json",
            self.char_dir / "long_term_memory" / "associative_routes.json",
        )
        for path in candidates:
            if path.exists() and path.is_file():
                return path
        return None

    def reload_index(self) -> bool:
        """associative_routes.json を読み込み、内部キャッシュを更新する."""
        self._routes = []
        self._section_cache = {}
        self.last_error_code = None

        routes_file = self._find_routes_file()
        if routes_file is None:
            return False

        try:
            payload = json.loads(routes_file.read_text(encoding="utf-8"))
            routes = payload.get("routes", [])
            if not isinstance(routes, list):
                raise ValueError("'routes' must be a list")
            self._routes = [r for r in routes if isinstance(r, dict) and r.get("file")]
            return True
        except (OSError, ValueError, json.JSONDecodeError):
            self.last_error_code = WARN_BOOKMARK_INDEX_BROKEN
            self._routes = []
            return False

    def files_in_scopes(self, scopes: set[str]) -> set[str]:
        """指定スコープの route が指すファイル（キャラフォルダ基準）."""
        return {
            str(r["file"]).replace("\\", "/")
            for r in self._routes
            if str(r.get("scope", "PUBLIC_SAFE")) in scopes
        }

    def find_hints(
        self,
        user_text: str,
        *,
        allowed_scopes: set[str] | None = None,
        denied_scopes: set[str] | None = None,
        max_hints: int | None = None,
    ) -> list[BookmarkHint]:
        """ユーザー発言に一致する記憶しおり候補を最大 max_hints 件返す."""
        text = user_text.strip()
        if not text:
            return []

        text_lower = text.lower()
        effective_scopes = allowed_scopes if allowed_scopes is not None else self.allowed_scopes
        limit = max_hints if max_hints is not None else self.max_hints

        scored: list[BookmarkHint] = []
        for route in self._routes:
            scope = str(route.get("scope", "PUBLIC_SAFE"))
            if effective_scopes is not None and scope not in effective_scopes:
                continue
            if denied_scopes and scope in denied_scopes:
                continue

            keywords = route.get("keywords", [])
            if not isinstance(keywords, list):
                continue
            aliases = route.get("aliases", {}) if isinstance(route.get("aliases"), dict) else {}

            # キーワードそのものか、その別名（aliases）が発言に出ていれば当たり
            matched: list[str] = []
            for kw in keywords:
                if not isinstance(kw, str) or not kw:
                    continue
                extra = aliases.get(kw, [])
                names = [kw] + [str(x) for x in extra if x] if isinstance(extra, list) else [kw]
                if any(n.lower() in text_lower for n in names):
                    matched.append(kw)
            if not matched:
                continue

            rel_file = str(route["file"]).replace("\\", "/")
            search_terms: list[str] = list(matched)
            for kw in matched:
                extra = aliases.get(kw, [])
                if isinstance(extra, list):
                    search_terms.extend(str(x) for x in extra if x)

            start_line, end_line = self._locate_best_span(rel_file, search_terms)
            # ヒット数＋文字長の長い具体語を優先
            score = float(len(matched)) + sum(min(len(kw), 10) * 0.05 for kw in matched)
            scored.append(
                BookmarkHint(
                    path=rel_file,
                    start_line=start_line,
                    end_line=end_line,
                    matched_keywords=tuple(matched),
                    label=str(route.get("label", "")),
                    score=score,
                )
            )

        # clipboard.md にキーワードが直接当たる場合もしおり候補に加える
        clip_hint = self._match_clipboard(text_lower)

        # 辞書で当たらなかった記憶ファイルは全文検索（部分一致・BM25）→ 意味検索（埋め込み）の順で拾う
        # routes が壊れている時はどれが PRIVATE か分からないので、どちらもしない（M224 のまま辞書なしで続ける）
        room = limit - len(scored) - (1 if clip_hint is not None else 0)
        if self.last_error_code is None and room > 0 and (self._fts is not None or self.semantic is not None):
            exclude, only, labels = self._scope_filter(effective_scopes, denied_scopes, {h.path for h in scored})
            if self._fts is not None:
                ft = self._fulltext_hints(text, exclude, only, labels, room)
                scored.extend(ft)
                room -= len(ft)
                exclude |= {h.path for h in ft}
            if self.semantic is not None and room > 0:
                scored.extend(self._semantic_hints(text, exclude, only, labels, room))

        if clip_hint is not None:
            scored.append(clip_hint)

        scored.sort(key=lambda h: (-h.score, h.path))
        return scored[:limit]

    def _scope_filter(
        self,
        allowed_scopes: set[str] | None,
        denied_scopes: set[str] | None,
        already: set[str],
    ) -> tuple[set[str], set[str] | None, dict[str, str]]:
        """全文検索・意味検索で出さないファイル、出してよいファイル（None は制限なし）、ラベル.

        スコープの扱いは辞書と同じ（route に載っていないファイルは PUBLIC_SAFE 扱い）。
        """
        scopes_of: dict[str, set[str]] = {}
        labels: dict[str, str] = {}
        for r in self._routes:
            rel = str(r["file"]).replace("\\", "/")
            scopes_of.setdefault(rel, set()).add(str(r.get("scope", "PUBLIC_SAFE")))
            labels.setdefault(rel, str(r.get("label", "")))

        exclude = set(already)
        for rel, scopes in scopes_of.items():
            if denied_scopes and scopes & denied_scopes:
                exclude.add(rel)
            elif allowed_scopes is not None and not scopes & allowed_scopes:
                exclude.add(rel)
        # PUBLIC_SAFE を許していない時は、route に載っていないファイルは出さない
        only = set(scopes_of) if allowed_scopes is not None and "PUBLIC_SAFE" not in allowed_scopes else None
        return exclude, only, labels

    def _fulltext_hints(
        self,
        text: str,
        exclude: set[str],
        only: set[str] | None,
        labels: dict[str, str],
        limit: int,
    ) -> list[BookmarkHint]:
        if only is not None:
            hits = [h for h in self._fts.search(text, exclude_paths=exclude, limit=50) if h.path in only]
        else:
            hits = self._fts.search(text, exclude_paths=exclude, limit=limit)

        out: list[BookmarkHint] = []
        for n, h in enumerate(hits[:limit]):
            # 辞書の当たり（1.05〜）より下、順位は BM25 のまま
            out.append(BookmarkHint(
                path=h.path,
                start_line=h.start_line,
                end_line=h.end_line,
                matched_keywords=h.matched_terms,
                label=labels.get(h.path) or h.heading,
                score=0.9 - n * 0.01,
            ))
        return out

    def _semantic_hints(
        self,
        text: str,
        exclude: set[str],
        only: set[str] | None,
        labels: dict[str, str],
        limit: int,
    ) -> list[BookmarkHint]:
        hits = self.semantic.search(text, exclude_paths=exclude, only_paths=only, limit=limit)
        # 全文検索（0.9〜）より下。hit には近さを出す（字面では当たっていないので）
        return [
            BookmarkHint(
                path=h.path,
                start_line=h.start_line,
                end_line=h.end_line,
                matched_keywords=(f"意味が近い {h.score:.2f}",),
                label=labels.get(h.path) or h.heading,
                score=0.8 - n * 0.01,
            )
            for n, h in enumerate(hits[:limit])
        ]

    def format_hint_block(self, hints: list[BookmarkHint]) -> str:
        """プロンプト注入用の超軽量しおりブロックを組み立てる（0件なら空文字）."""
        if not hints:
            return ""
        lines = ["[記憶のしおり候補（詳細が必要なら read_memory で確認してね）]"]
        for idx, hint in enumerate(hints, start=1):
            lines.append(hint.format_line(idx))
        return "\n".join(lines)

    def inject_into_prompt(
        self,
        user_text: str,
        *,
        allowed_scopes: set[str] | None = None,
        denied_scopes: set[str] | None = None,
        max_hints: int | None = None,
    ) -> str:
        """ヒット時のみユーザー発言の直前にしおりブロックを差し込む（0件なら無変更）."""
        hints = self.find_hints(user_text, allowed_scopes=allowed_scopes, denied_scopes=denied_scopes,
                                max_hints=max_hints)
        block = self.format_hint_block(hints)
        if not block:
            return user_text
        return f"{block}\n\n{user_text}"

    def _locate_best_span(self, rel_file: str, search_terms: list[str]) -> tuple[int, int]:
        sections = self._get_sections(rel_file)
        if not sections:
            return (1, self.default_window_lines)

        lowered_terms = [t.lower() for t in search_terms if t]
        best_section: _SectionSpan | None = None
        best_score = 0

        for sec in sections:
            heading_lower = sec.heading.lower()
            score = 0
            for term in lowered_terms:
                if term in heading_lower:
                    score += 3
                elif term in sec.body_lower:
                    score += 1
            if score > best_score:
                best_score = score
                best_section = sec

        if best_section is None:
            first = sections[0]
            return (1, min(first.end_line, self.default_window_lines))

        end = min(best_section.end_line, best_section.start_line + self.default_window_lines - 1)
        return (best_section.start_line, max(best_section.start_line, end))

    def _get_sections(self, rel_file: str) -> list[_SectionSpan]:
        if rel_file in self._section_cache:
            return self._section_cache[rel_file]

        target = (self.char_dir / rel_file).resolve()
        if not target.is_relative_to(self.char_dir) or not target.exists() or not target.is_file():
            self._section_cache[rel_file] = []
            return []

        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(lines)
        if total == 0:
            self._section_cache[rel_file] = []
            return []

        heading_positions: list[tuple[int, str]] = []
        for idx, line in enumerate(lines, start=1):
            match = _HEADING_RE.match(line)
            if match:
                heading_positions.append((idx, match.group(2)))

        spans: list[_SectionSpan] = []
        if not heading_positions:
            spans.append(_SectionSpan(heading="", start_line=1, end_line=total, body_lower="\n".join(lines).lower()))
        else:
            for pos_idx, (start_line, title) in enumerate(heading_positions):
                end_line = heading_positions[pos_idx + 1][0] - 1 if pos_idx + 1 < len(heading_positions) else total
                body = "\n".join(lines[start_line - 1 : end_line]).lower()
                spans.append(_SectionSpan(heading=title, start_line=start_line, end_line=end_line, body_lower=body))

        self._section_cache[rel_file] = spans
        return spans

    def _match_clipboard(self, text_lower: str) -> BookmarkHint | None:
        clip_path = self.char_dir / "focus_cache" / "clipboard.md"
        if not clip_path.exists() or not clip_path.is_file():
            return None

        lines = clip_path.read_text(encoding="utf-8", errors="replace").splitlines()
        entry_lines = [(idx, line) for idx, line in enumerate(lines, start=1) if line.strip().startswith("- [")]
        if not entry_lines:
            return None

        # クリップ内のトークン（2文字以上）とユーザー発言が重なれば高優先でしおり提示
        hits: list[str] = []
        matched_line_nos: list[int] = []
        for line_no, line in entry_lines:
            # タグ部分 [tag] や本文の単語を素朴にチェック
            tokens = re.findall(r"[A-Za-z0-9_]{3,}|[\u3040-\u30ff\u4e00-\u9fff]{2,}", line)
            for tok in tokens:
                if tok.lower() in text_lower and tok not in hits:
                    hits.append(tok)
                    matched_line_nos.append(line_no)
                    break

        if not hits:
            return None

        start_l = min(matched_line_nos)
        end_l = max(matched_line_nos)
        return BookmarkHint(
            path="focus_cache/clipboard.md",
            start_line=start_l,
            end_line=end_l,
            matched_keywords=tuple(hits[:3]),
            label="クリップボード",
            score=len(hits) + 1.5,
        )
