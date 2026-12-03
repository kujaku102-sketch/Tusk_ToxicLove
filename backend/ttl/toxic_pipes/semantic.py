"""しおりの意味検索（ToxicPipes Phase 3）— 埋め込み（Embedding）で「言い方は違うけど同じ話」の記憶を拾う.

辞書（routes）と全文検索（FTS5）は字面が重ならないと当たらない（「甘いもの好き？」→「好きな食べ物」は引けない）。
その残りの枠だけを、記憶 Markdown の塊と発言の埋め込みの近さで埋める。

* 記憶の塊は全文検索と同じ切り方（見出しごと、長い節は 40 行ごと）。
* 塊の埋め込みは中身のハッシュごとに runtime/embeddings/<キャラ>/<モデル>.json に置いておき、
  変わった塊だけ作り直す（蒸留・remember の後も、増えた分しか API を叩かない）。
* 作り直しは裏のスレッドで回す。まだできていない間は意味検索をとばして、辞書と全文検索だけで返す。
* 発言 1 回につき埋め込み 1 回（短い発言・枠が埋まっている時は呼ばない）。失敗しても会話は止めない（M631）。

埋め込みの出どころ：
* gemini — gemini-embedding-001（GEMINI_API_KEY）。記憶の中身を Google に送る。
* local  — fastembed（ONNX、`pip install fastembed`）の多言語モデル。手元だけで動く。初回にモデルを落とす。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
from array import array
import threading
from typing import Any, Callable, Protocol

from .errors import WARN_SEMANTIC_FAILED, WARN_SEMANTIC_UNAVAILABLE
from .fulltext import DEFAULT_INDEX_DIRS, chunk_lines, memory_files

DEFAULT_MODELS = {
    "gemini": "gemini-embedding-001",
    "local": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
}
# これより近い塊だけしおりにする（cos 類似度）。モデルごとに目盛りが違う。
# gemini-embedding-001（768 次元）は いろはの記憶で測って 0.68（当たり 0.68〜0.75、雑談・あいさつは 0.59〜0.67）
DEFAULT_MIN_SCORE = {
    "gemini-embedding-001": 0.68,
    # 未確認（家PCで測る）。MiniLM 系は全体に低めに出る
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2": 0.5,
}
FALLBACK_MIN_SCORE = 0.6
# 1 塊で埋め込みに渡す文字数（gemini-embedding-001 の入力上限 2048 トークンに収まるように）
MAX_CHUNK_CHARS = 2000

_NON_SPACE = re.compile(r"\S")


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str], *, query: bool) -> list[list[float]]:
        """texts を埋め込む。query=True は発言（検索する側）、False は記憶の塊（検索される側）."""
        ...


class GeminiEmbedder:
    """gemini-embedding-001 で埋め込む（google-genai SDK）."""

    BATCH = 100

    def __init__(self, model: str | None = None, *, dim: int = 768, timeout_sec: float = 3.0,
                 api_key: str | None = None) -> None:
        self.model = model or DEFAULT_MODELS["gemini"]
        self.name = f"{self.model}@{dim}"
        self.dim = dim
        self.timeout_ms = int(max(0.5, float(timeout_sec)) * 1000)
        self._api_key = api_key
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google import genai

            key = self._api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
            self._client = genai.Client(api_key=key)
        return self._client

    def embed(self, texts: list[str], *, query: bool) -> list[list[float]]:
        from google.genai import types

        client = self._get_client()
        out: list[list[float]] = []
        for i in range(0, len(texts), self.BATCH):
            cfg = types.EmbedContentConfig(
                task_type="RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT",
                output_dimensionality=self.dim,
                # 発言の時だけ短く切る（記憶の作り直しは裏のスレッドなので待ってよい）
                http_options=types.HttpOptions(timeout=self.timeout_ms if query else 60_000),
            )
            res = client.models.embed_content(model=self.model, contents=texts[i : i + self.BATCH], config=cfg)
            out.extend(list(e.values or []) for e in (res.embeddings or []))
        if len(out) != len(texts):
            raise RuntimeError(f"embeddings {len(out)} != texts {len(texts)}")
        return out


class LocalEmbedder:
    """fastembed（ONNX Runtime）で手元だけで埋め込む。初回にモデル（MiniLM で約 0.2GB）を落とす."""

    def __init__(self, model: str | None = None, *, cache_dir: str | None = None) -> None:
        self.model = model or DEFAULT_MODELS["local"]
        self.name = self.model
        self._cache_dir = cache_dir
        self._impl = None
        self._lock = threading.Lock()

    def _get(self):
        with self._lock:
            if self._impl is None:
                from fastembed import TextEmbedding

                kw: dict[str, Any] = {"model_name": self.model}
                if self._cache_dir:
                    kw["cache_dir"] = self._cache_dir
                self._impl = TextEmbedding(**kw)
            return self._impl

    def embed(self, texts: list[str], *, query: bool) -> list[list[float]]:
        impl = self._get()
        prefix = ("query: " if query else "passage: ") if "e5" in self.model.lower() else ""
        return [list(map(float, v)) for v in impl.embed([prefix + t for t in texts])]


def fastembed_installed() -> bool:
    import importlib.util

    return importlib.util.find_spec("fastembed") is not None


def make_embedder(cfg: dict | None, *, cache_dir: Path | None = None) -> tuple[Embedder | None, str | None, str]:
    """settings の memory.semantic から埋め込みを作る。戻り値は（埋め込み or None, 使えない時のコード, 理由）.

    backend: auto（GEMINI_API_KEY があれば gemini、無くて fastembed が入っていれば local、どちらも無ければ off）
             / gemini / local / off
    auto で何も無いのは選んでいないのと同じなのでコードは出さない。名指しで使えない時だけ M630。
    """
    cfg = cfg or {}
    backend = str(cfg.get("backend") or "auto").lower()
    model = cfg.get("model") or None
    timeout = float(cfg.get("timeout_sec") or 3.0)
    has_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    if backend == "off":
        return None, None, "off"
    if backend == "auto":
        if has_key:
            return GeminiEmbedder(model, timeout_sec=timeout), None, "gemini"
        if fastembed_installed():
            return LocalEmbedder(model, cache_dir=str(cache_dir) if cache_dir else None), None, "local"
        return None, None, "no_backend"
    if backend == "gemini":
        if not has_key:
            return None, WARN_SEMANTIC_UNAVAILABLE, "GEMINI_API_KEY_not_set"
        return GeminiEmbedder(model, timeout_sec=timeout), None, "gemini"
    if backend == "local":
        if not fastembed_installed():
            return None, WARN_SEMANTIC_UNAVAILABLE, "fastembed_not_installed"
        return LocalEmbedder(model, cache_dir=str(cache_dir) if cache_dir else None), None, "local"
    return None, WARN_SEMANTIC_UNAVAILABLE, f"unknown_backend:{backend}"


def default_min_score(embedder: Embedder) -> float:
    model = getattr(embedder, "model", embedder.name)
    return DEFAULT_MIN_SCORE.get(model, FALLBACK_MIN_SCORE)


def _normalize(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n > 0 else v


def _pack(v: list[float]) -> str:
    return base64.b64encode(array("f", v).tobytes()).decode("ascii")


def _unpack(s: str) -> list[float]:
    a = array("f")
    a.frombytes(base64.b64decode(s))
    return a.tolist()


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.@-]+", "_", name)[:80] or "embedder"


@dataclass(frozen=True)
class SemanticHit:
    path: str
    heading: str
    start_line: int
    end_line: int
    score: float


@dataclass
class _Chunk:
    path: str
    start_line: int
    end_line: int
    heading: str
    digest: str
    vec: list[float] | None = None


class SemanticIndex:
    """キャラの記憶 Markdown の塊ごとの埋め込み（メモリ上＋runtime のファイルに控え）."""

    def __init__(
        self,
        char_dir: Path,
        embedder: Embedder,
        *,
        cache_dir: Path | None = None,
        index_dirs: tuple[str, ...] = DEFAULT_INDEX_DIRS,
        window_lines: int = 40,
        min_score: float | None = None,
        min_chars: int = 4,
        on_issue: Callable[[str, str], None] | None = None,
        background: bool = True,
    ) -> None:
        self.char_dir = Path(char_dir).resolve()
        self.embedder = embedder
        self.index_dirs = index_dirs
        self.window_lines = max(5, int(window_lines))
        self.min_score = float(min_score) if min_score is not None else default_min_score(embedder)
        self.min_chars = max(1, int(min_chars))
        self.on_issue = on_issue
        self.background = background
        self.cache_file = (Path(cache_dir) / f"{_slug(embedder.name)}.json") if cache_dir else None
        self.last_error_code: str | None = None
        self._chunks: list[_Chunk] = []
        self._stamps: dict[str, tuple[float, int]] = {}
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._failed_stamps: dict[str, tuple[float, int]] | None = None
        self._query_failing = False
        self.kick()

    # --- 索引（裏で作り直す） ---

    def _current_stamps(self) -> dict[str, tuple[float, int]]:
        out: dict[str, tuple[float, int]] = {}
        for rel, p in memory_files(self.char_dir, self.index_dirs).items():
            try:
                st = p.stat()
            except OSError:
                continue
            out[rel] = (st.st_mtime, st.st_size)
        return out

    def busy(self) -> bool:
        w = self._worker
        return w is not None and w.is_alive()

    def kick(self) -> None:
        """記憶ファイルが変わっていたら作り直しを始める（裏のスレッド。走っている間は何もしない）."""
        if self.busy():
            return
        stamps = self._current_stamps()
        with self._lock:
            if stamps == self._stamps or stamps == self._failed_stamps:
                return
        if self.background:
            self._worker = threading.Thread(target=self._rebuild, args=(stamps,), daemon=True,
                                            name=f"ttl-semantic-{self.char_dir.name}")
            self._worker.start()
        else:
            self._rebuild(stamps)

    def wait(self, timeout: float | None = None) -> None:
        w = self._worker
        if w is not None:
            w.join(timeout)

    def _load_cache(self) -> dict[str, str]:
        if self.cache_file is None or not self.cache_file.exists():
            return {}
        try:
            payload = json.loads(self.cache_file.read_text(encoding="utf-8"))
            if payload.get("embedder") != self.embedder.name:
                return {}
            vecs = payload.get("vectors", {})
            return {str(k): str(v) for k, v in vecs.items()} if isinstance(vecs, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_cache(self, vectors: dict[str, str]) -> None:
        if self.cache_file is None:
            return
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"embedder": self.embedder.name, "vectors": vectors}), encoding="utf-8")
            os.replace(tmp, self.cache_file)
        except OSError:
            pass  # 控えが書けなくても、次に起動した時に作り直すだけ

    def _rebuild(self, stamps: dict[str, tuple[float, int]]) -> None:
        chunks: list[_Chunk] = []
        texts: dict[str, str] = {}
        for rel, p in memory_files(self.char_dir, self.index_dirs).items():
            if rel not in stamps:
                continue
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for s, e, h, b in chunk_lines(lines, self.window_lines):
                text = f"{h}\n{b}"[:MAX_CHUNK_CHARS]
                digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
                chunks.append(_Chunk(rel, s, e, h, digest))
                texts[digest] = text

        cached = self._load_cache()
        with self._lock:
            for c in self._chunks:
                if c.vec is not None and c.digest not in cached:
                    cached[c.digest] = _pack(c.vec)
        missing = [d for d in texts if d not in cached]
        if missing:
            try:
                vecs = self.embedder.embed([texts[d] for d in missing], query=False)
            except Exception as exc:  # noqa: BLE001 — 埋め込みの失敗では会話を止めない
                self._issue(WARN_SEMANTIC_FAILED, f"index:{type(exc).__name__}:{exc}")
                with self._lock:
                    self._failed_stamps = stamps
                return
            for d, v in zip(missing, vecs):
                cached[d] = _pack(_normalize(v))
        keep = {d: cached[d] for d in texts}
        for c in chunks:
            c.vec = _unpack(keep[c.digest])
        if missing or len(keep) != len(cached):
            self._save_cache(keep)
        with self._lock:
            self._chunks = chunks
            self._stamps = stamps
            self._failed_stamps = None
        if self.last_error_code == WARN_SEMANTIC_FAILED and not self._query_failing:
            self.last_error_code = None

    def _issue(self, code: str, detail: str) -> None:
        self.last_error_code = code
        if self.on_issue is not None:
            try:
                self.on_issue(code, detail)
            except Exception:  # noqa: BLE001
                pass

    # --- 検索 ---

    def worth_asking(self, text: str) -> bool:
        """短すぎる発言（「うん」「おはよ」）は埋め込みを呼ばない."""
        return len(_NON_SPACE.findall(text)) >= self.min_chars

    def search(
        self,
        text: str,
        *,
        exclude_paths: set[str] | None = None,
        only_paths: set[str] | None = None,
        limit: int = 3,
    ) -> list[SemanticHit]:
        """発言に意味が近い塊を近い順に返す（1 ファイル 1 件、min_score 未満は捨てる）."""
        if limit <= 0 or not self.worth_asking(text):
            return []
        self.kick()
        with self._lock:
            chunks = [c for c in self._chunks if c.vec is not None]
        exclude = exclude_paths or set()
        chunks = [c for c in chunks if c.path not in exclude and (only_paths is None or c.path in only_paths)]
        if not chunks:
            return []
        try:
            q = _normalize(self.embedder.embed([text.strip()[:MAX_CHUNK_CHARS]], query=True)[0])
        except Exception as exc:  # noqa: BLE001
            if not self._query_failing:  # 落ちっぱなしの間は 1 回だけ記録する
                self._issue(WARN_SEMANTIC_FAILED, f"query:{type(exc).__name__}:{exc}")
            self._query_failing = True
            return []
        if self._query_failing:
            self._query_failing = False
            if self.last_error_code == WARN_SEMANTIC_FAILED:
                self.last_error_code = None
        scored = sorted(((sum(a * b for a, b in zip(q, c.vec)), c) for c in chunks if c.vec),
                        key=lambda t: -t[0])
        hits: list[SemanticHit] = []
        seen: set[str] = set()
        for score, c in scored:
            if score < self.min_score:
                break
            if c.path in seen:
                continue
            seen.add(c.path)
            hits.append(SemanticHit(c.path, c.heading, c.start_line, c.end_line, round(score, 3)))
            if len(hits) >= limit:
                break
        return hits
