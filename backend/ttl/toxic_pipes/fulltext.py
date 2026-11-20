"""しおりの全文検索（ToxicPipes Phase 2）— 標準ライブラリの sqlite3 の FTS5 をメモリ上で使う.

日本語は分かち書きしないので、かな・漢字の続きは 2 文字ずつ（bigram）に切ってから入れる。
検索語も同じように切って「フレーズ」で引くので、語の部分一致になる（「音声」でも「音声テスト」でも当たる）。
FTS5 の trigram は 3 文字未満の語が引けないので使わない。

ファイルは見出しごと、長い節は window 行ごとの塊に切って入れ、当たった塊の行番号をそのまましおりにする。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
import threading

from .errors import WARN_FULLTEXT_UNAVAILABLE

# 全文検索に入れる場所（read_memory で読める場所のうち、毎回プロンプトに乗るもの・生ログ・クリップボードを除く）
DEFAULT_INDEX_DIRS = ("long_term_memory", "20_INTERPRETATION", "10_SOURCE")

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
# かな・カナ・漢字の続き（ー・々 も含める）
_CJK_RUN = re.compile(r"[぀-ゟ゠-ヿㇰ-ㇿ㐀-䶿一-鿿豈-﫿ｦ-ﾟ々〆ー]+")
_HIRA = re.compile(r"^[぀-ゟー]+$")
# 検索語の取り出し：ひらがなを区切りにした「漢字・カタカナ・英数字」の続き
_TERM_RUN = re.compile(r"[A-Za-z0-9゠-ヿㇰ-ㇿ㐀-䶿一-鿿豈-﫿ｦ-ﾟ々〆ー][A-Za-z0-9_.\-゠-ヿㇰ-ㇿ㐀-䶿一-鿿豈-﫿ｦ-ﾟ々〆ー]*")
_KANJI = re.compile(r"[㐀-䶿一-鿿豈-﫿々〆]+")
_KATA = re.compile(r"[゠-ヿㇰ-ㇿーｦ-ﾟ]+")
_ASCII = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*[A-Za-z0-9]")

# どこにでも出てきて、しおりの手がかりにならない語
STOP_TERMS = frozenset({
    "今日", "昨日", "明日", "今回", "前回", "最近", "自分", "本当", "感じ", "大丈夫", "時間", "一緒",
    "全部", "結構", "普通", "多分", "絶対", "以上", "以下", "部分", "場合", "方法", "問題", "確認",
    "the", "and", "for", "you", "this", "that", "what", "how",
})


def ngramize(text: str) -> str:
    """かな・漢字の続きを 2 文字ずつの語に切り、英数字はそのまま残す（FTS5 unicode61 にそのまま渡せる形）."""

    def _split(m: re.Match[str]) -> str:
        run = m.group(0)
        if len(run) == 1:
            return f" {run} "
        return " " + " ".join(run[i : i + 2] for i in range(len(run) - 1)) + " "

    return _CJK_RUN.sub(_split, text.lower())


def extract_terms(text: str) -> list[str]:
    """発言から検索語を取り出す。漢字＋カナが混ざった続きは、文字種ごとの部分も語にする（音声テスト → 音声・テスト）."""
    terms: list[str] = []

    def add(raw: str) -> None:
        raw = raw.strip("-._")
        t = raw.lower()
        if len(t) < 2 or t in STOP_TERMS or t in terms or _HIRA.match(t):
            return
        if t.isascii() and len(t) < 3 and not raw.isupper():
            # 英字 2 文字は大文字の略語（OP / ED など）だけ拾う
            return
        terms.append(t)

    for m in _TERM_RUN.finditer(text):
        run = m.group(0)
        add(run)
        for part_re in (_KANJI, _KATA, _ASCII):
            for p in part_re.finditer(run):
                if p.group(0) != run:
                    add(p.group(0))
    return terms[:16]


def _phrase(term: str) -> str:
    tokens = ngramize(term).split()
    tokens = [re.sub(r"[^\w぀-ヿ㐀-䶿一-鿿々〆ー]", " ", t).strip() for t in tokens]
    joined = " ".join(t for t in " ".join(tokens).split() if t)
    return '"' + joined.replace('"', "") + '"' if joined else ""


def memory_files(char_dir: Path, index_dirs: tuple[str, ...] = DEFAULT_INDEX_DIRS) -> dict[str, Path]:
    """検索に入れる記憶 Markdown（キャラフォルダ基準の相対パス → 実パス）。全文検索と意味検索で同じものを使う."""
    found: dict[str, Path] = {}
    for d in index_dirs:
        base = (char_dir / d).resolve()
        if not base.is_dir() or not base.is_relative_to(char_dir):
            continue
        for p in base.rglob("*.md"):
            rp = p.resolve()
            if rp.is_file() and rp.is_relative_to(char_dir):
                found[rp.relative_to(char_dir).as_posix()] = rp
    return found


def chunk_lines(lines: list[str], window_lines: int) -> list[tuple[int, int, str, str]]:
    """見出しごと、長い節は window_lines 行ごとの塊（開始行, 終了行, 見出し, 本文）に切る."""
    total = len(lines)
    if total == 0:
        return []
    heads = [(i, m.group(2)) for i, line in enumerate(lines, start=1) if (m := _HEADING_RE.match(line))]
    if not heads or heads[0][0] != 1:
        heads.insert(0, (1, ""))
    out: list[tuple[int, int, str, str]] = []
    for n, (start, title) in enumerate(heads):
        end = heads[n + 1][0] - 1 if n + 1 < len(heads) else total
        s = start
        while s <= end:
            e = min(end, s + window_lines - 1)
            body = "\n".join(lines[s - 1 : e])
            if body.strip():
                out.append((s, e, title, body))
            s = e + 1
    return out


@dataclass(frozen=True)
class FullTextHit:
    path: str
    heading: str
    start_line: int
    end_line: int
    matched_terms: tuple[str, ...]
    rank: float


class FullTextIndex:
    """キャラの記憶 Markdown を見出し・行塊ごとに入れたメモリ上の FTS5 索引.

    ファイルの更新（mtime・サイズ）を検索のたびに見て、変わったファイルだけ入れ直す。
    FTS5 が使えない sqlite3 なら available=False で何もしない（しおりは Phase 1 だけで動く）。
    """

    def __init__(self, char_dir: Path, *, index_dirs: tuple[str, ...] = DEFAULT_INDEX_DIRS,
                 window_lines: int = 40) -> None:
        self.char_dir = Path(char_dir).resolve()
        self.index_dirs = index_dirs
        self.window_lines = max(5, int(window_lines))
        self.available = True
        self.last_error_code: str | None = None
        self._stamps: dict[str, tuple[float, int]] = {}
        self._lock = threading.Lock()
        try:
            self._db = sqlite3.connect(":memory:", check_same_thread=False)
            self._db.execute(
                "CREATE VIRTUAL TABLE chunks USING fts5("
                "path UNINDEXED, start_line UNINDEXED, end_line UNINDEXED, heading_raw UNINDEXED, "
                "body_raw UNINDEXED, heading, body, tokenize='unicode61 remove_diacritics 2')"
            )
        except sqlite3.Error:
            self.available = False
            self.last_error_code = WARN_FULLTEXT_UNAVAILABLE

    # --- 索引の更新 ---

    def _files(self) -> dict[str, Path]:
        return memory_files(self.char_dir, self.index_dirs)

    def refresh(self) -> None:
        if not self.available:
            return
        with self._lock:
            files = self._files()
            for rel in [r for r in self._stamps if r not in files]:
                self._db.execute("DELETE FROM chunks WHERE path = ?", (rel,))
                del self._stamps[rel]
            for rel, p in files.items():
                try:
                    st = p.stat()
                except OSError:
                    continue
                stamp = (st.st_mtime, st.st_size)
                if self._stamps.get(rel) == stamp:
                    continue
                self._db.execute("DELETE FROM chunks WHERE path = ?", (rel,))
                try:
                    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                rows = [(rel, s, e, h, b, ngramize(h), ngramize(b)) for s, e, h, b in self._chunk(lines)]
                self._db.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
                self._stamps[rel] = stamp

    def _chunk(self, lines: list[str]) -> list[tuple[int, int, str, str]]:
        return chunk_lines(lines, self.window_lines)

    # --- 検索 ---

    def search(self, text: str, *, exclude_paths: set[str] | None = None, limit: int = 3) -> list[FullTextHit]:
        """発言に部分一致する塊を BM25 順に返す（1 ファイル 1 件まで）."""
        if not self.available or limit <= 0:
            return []
        terms = extract_terms(text)
        phrases = [(t, _phrase(t)) for t in terms]
        phrases = [(t, ph) for t, ph in phrases if ph]
        if not phrases:
            return []
        self.refresh()
        query = " OR ".join(ph for _, ph in phrases)
        exclude = exclude_paths or set()
        with self._lock:
            try:
                rows = self._db.execute(
                    "SELECT path, start_line, end_line, heading_raw, body_raw, bm25(chunks, 3.0, 1.0) AS r "
                    "FROM chunks WHERE chunks MATCH ? ORDER BY r LIMIT 200",
                    (query,),
                ).fetchall()
            except sqlite3.Error:
                return []
        hits: list[FullTextHit] = []
        seen: set[str] = set()
        for path, s, e, heading, body, rank in rows:
            if path in seen or path in exclude:
                continue
            hay = f"{heading}\n{body}".lower()
            matched = tuple(t for t, _ in phrases if t in hay)
            if not matched:
                continue
            seen.add(path)
            hits.append(FullTextHit(path=path, heading=heading, start_line=int(s), end_line=int(e),
                                    matched_terms=matched, rank=float(rank)))
            if len(hits) >= limit:
                break
        return hits

    def close(self) -> None:
        if self.available:
            self._db.close()
