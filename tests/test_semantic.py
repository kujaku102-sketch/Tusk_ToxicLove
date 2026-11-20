"""しおりの意味検索（ToxicPipes Phase 3、埋め込み）。本物の API は叩かず、偽の埋め込みで確かめる."""

import hashlib
import json
import threading
from pathlib import Path

import pytest

from ttl.adapters import mock
from ttl.toxic_pipes import SemanticIndex, ToxicPipes, make_embedder
from ttl.toxic_pipes import semantic as sem

from test_toxic_pipes import _build_fixture_char

# 語 → 意味の軸。言い方が違っても同じ軸に乗れば近い、という偽の埋め込み
CONCEPTS = {
    "food": ["食べ", "ラーメン", "甘い", "スイーツ", "ごはん", "餃子", "おやつ"],
    "voice": ["音声", "声", "読み上げ", "マイク", "しゃべ"],
    "secret": ["秘密", "ないしょ", "個チャ限定"],
    "hair": ["髪", "ヘア", "ツインテ"],
}


class FakeEmbedder:
    def __init__(self, name="fake@5"):
        self.name = name
        self.model = "fake"
        self.calls: list[tuple[bool, int]] = []
        self.fail_query = False
        self.lock = threading.Lock()

    def embed(self, texts, *, query):
        with self.lock:
            self.calls.append((query, len(texts)))
        if query and self.fail_query:
            raise TimeoutError("slow")
        out = []
        for t in texts:
            v = [float(sum(t.count(w) for w in words)) for words in CONCEPTS.values()]
            # どれにも乗らない分は文ごとにばらばらの小さな成分（無関係な文どうしは近くならない）
            seed = hashlib.sha1(t.encode("utf-8")).digest() * 2
            v.extend((b - 127.5) / 127.5 * 0.1 for b in seed[:64])
            out.append(v)
        return out

    def doc_calls(self):
        return [n for q, n in self.calls if not q]

    def query_calls(self):
        return [n for q, n in self.calls if q]


def _index(char_dir, emb, tmp, **kw):
    kw.setdefault("min_score", 0.8)
    kw.setdefault("background", False)
    return SemanticIndex(char_dir, emb, cache_dir=Path(tmp) / "emb", **kw)


def _add_food(char_dir):
    food = ["# 雑記帳", *[f"雑記 {i}" for i in range(1, 50)], "## おやつ", "スイーツは甘いのが正義。プリン最強。"]
    (char_dir / "long_term_memory" / "projects" / "food.md").write_text("\n".join(food), encoding="utf-8")


def test_semantic_fills_what_dictionary_and_fulltext_miss(tmp_path):
    char_dir = _build_fixture_char(tmp_path)
    _add_food(char_dir)
    emb = FakeEmbedder()
    pipes = ToxicPipes(char_dir, semantic=_index(char_dir, emb, tmp_path))

    # 「甘いもの」は全文検索では引けない（漢字 1 文字の語は捨てる）ので、意味検索で拾う
    hints = pipes.find_bookmark_hints("甘いもの好き？")
    assert [h.path for h in hints] == ["long_term_memory/projects/food.md"]
    assert hints[0].start_line == 51  # 「## おやつ」の節
    assert hints[0].matched_keywords[0].startswith("意味が近い ")
    block = pipes.bookmark_hint.format_hint_block(hints)
    assert "food.md (L51-L52)" in block


def test_dictionary_and_fulltext_come_first_and_are_not_repeated(tmp_path):
    char_dir = _build_fixture_char(tmp_path)
    _add_food(char_dir)
    emb = FakeEmbedder()
    # 話題が 2 つ混ざった発言は近さが薄まる（0.7 前後）ので閾値を下げておく
    pipes = ToxicPipes(char_dir, semantic=_index(char_dir, emb, tmp_path, min_score=0.6))

    hints = pipes.find_bookmark_hints("Aivisの読み上げと、甘いもの")
    assert [h.path for h in hints] == ["long_term_memory/projects/voice.md", "long_term_memory/projects/food.md"]
    assert hints[0].score > hints[1].score  # 辞書の当たりが上

    # 枠が埋まっていたら埋め込みを呼ばない
    pipes.bookmark_hint.max_hints = 1
    before = len(emb.query_calls())
    assert [h.path for h in pipes.find_bookmark_hints("Aivisの読み上げと、甘いもの")] == [
        "long_term_memory/projects/voice.md"]
    assert len(emb.query_calls()) == before


def test_short_messages_do_not_call_the_api(tmp_path):
    char_dir = _build_fixture_char(tmp_path)
    emb = FakeEmbedder()
    pipes = ToxicPipes(char_dir, semantic=_index(char_dir, emb, tmp_path))
    assert pipes.find_bookmark_hints("うん") == []
    assert pipes.find_bookmark_hints("  おけ ") == []
    assert emb.query_calls() == []


def test_semantic_respects_scopes(tmp_path):
    char_dir = _build_fixture_char(tmp_path)
    emb = FakeEmbedder()
    idx = _index(char_dir, emb, tmp_path)
    dm = ToxicPipes(char_dir, semantic=idx)
    assert [h.path for h in dm.find_bookmark_hints("ないしょの話あったよね")] == ["20_INTERPRETATION/private_note.md"]

    group = ToxicPipes(char_dir, denied_scopes={"PRIVATE_CORE"}, semantic=idx)
    assert group.find_bookmark_hints("ないしょの話あったよね") == []

    public_only = ToxicPipes(char_dir, allowed_scopes={"PUBLIC_SAFE"}, semantic=idx)
    assert public_only.find_bookmark_hints("ないしょの話あったよね") == []


def test_below_min_score_is_dropped(tmp_path):
    char_dir = _build_fixture_char(tmp_path)
    emb = FakeEmbedder()
    pipes = ToxicPipes(char_dir, semantic=_index(char_dir, emb, tmp_path))
    # どの軸にも乗らない発言はどの塊とも近くない → min_score 未満
    assert pipes.find_bookmark_hints("明日の天気どうかな") == []
    assert emb.query_calls() == [1]


def test_vectors_are_cached_and_only_changed_chunks_are_reembedded(tmp_path):
    char_dir = _build_fixture_char(tmp_path)
    _add_food(char_dir)
    emb = FakeEmbedder()
    _index(char_dir, emb, tmp_path)
    first = sum(emb.doc_calls())
    assert first > 0
    cache_files = list((tmp_path / "emb").glob("*.json"))
    assert len(cache_files) == 1
    assert json.loads(cache_files[0].read_text(encoding="utf-8"))["embedder"] == "fake@5"

    # 起動し直しても、控えがあれば作り直さない
    emb2 = FakeEmbedder()
    idx2 = _index(char_dir, emb2, tmp_path)
    assert emb2.doc_calls() == []

    # 1 ファイル書き換えたら、変わった塊だけ
    (char_dir / "long_term_memory" / "projects" / "food.md").write_text(
        "# ごはんメモ\n餃子は焼き派。\n", encoding="utf-8")
    hits = idx2.search("餃子どう焼く？")
    assert emb2.doc_calls() == [1]
    assert [h.path for h in hits] == ["long_term_memory/projects/food.md"]
    assert hits[0].start_line == 1

    # モデル（名前）が変われば控えは使わない
    emb3 = FakeEmbedder(name="other@5")
    _index(char_dir, emb3, tmp_path)
    assert sum(emb3.doc_calls()) > 0


def test_background_rebuild_does_not_block_the_turn(tmp_path):
    char_dir = _build_fixture_char(tmp_path)
    _add_food(char_dir)
    gate = threading.Event()

    class Slow(FakeEmbedder):
        def embed(self, texts, *, query):
            if not query:
                gate.wait(5)
            return super().embed(texts, query=query)

    emb = Slow()
    idx = _index(char_dir, emb, tmp_path, background=True)
    pipes = ToxicPipes(char_dir, semantic=idx)
    # まだ索引ができていない間は、意味検索なし（埋め込みも呼ばない）で返す
    assert pipes.find_bookmark_hints("甘いもの好き？") == []
    assert emb.query_calls() == []
    gate.set()
    idx.wait(5)
    assert [h.path for h in pipes.find_bookmark_hints("甘いもの好き？")] == ["long_term_memory/projects/food.md"]


def test_failures_do_not_stop_the_conversation(tmp_path):
    char_dir = _build_fixture_char(tmp_path)
    _add_food(char_dir)
    issues = []
    emb = FakeEmbedder()
    emb.fail_query = True
    idx = _index(char_dir, emb, tmp_path, on_issue=lambda c, d: issues.append(c))
    pipes = ToxicPipes(char_dir, semantic=idx)
    assert pipes.find_bookmark_hints("甘いもの好き？") == []
    assert pipes.find_bookmark_hints("甘いもの好き？") == []
    assert issues == ["M231"]  # 落ちっぱなしの間は 1 回だけ
    # 辞書は今までどおり
    assert [h.path for h in pipes.find_bookmark_hints("Aivisの話")] == ["long_term_memory/projects/voice.md"]
    emb.fail_query = False
    assert [h.path for h in pipes.find_bookmark_hints("甘いもの好き？")] == ["long_term_memory/projects/food.md"]
    assert idx.last_error_code is None

    # 記憶の埋め込みが失敗したら、ファイルが変わるまで再挑戦しない
    class Broken(FakeEmbedder):
        def embed(self, texts, *, query):
            raise RuntimeError("quota")

    issues.clear()
    b = Broken()
    idx2 = SemanticIndex(char_dir, b, min_score=0.8, background=False, on_issue=lambda c, d: issues.append(c))
    assert idx2.search("甘いもの好き？") == []
    assert idx2.search("甘いもの好き？") == []
    assert issues == ["M231"]


def test_make_embedder_choice(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(sem, "fastembed_installed", lambda: False)
    assert make_embedder({"backend": "off"}) == (None, None, "off")
    assert make_embedder({"backend": "auto"}) == (None, None, "no_backend")
    assert make_embedder({"backend": "gemini"})[1] == "M230"
    assert make_embedder({"backend": "local"})[1] == "M230"
    assert make_embedder({"backend": "nope"})[1] == "M230"

    monkeypatch.setattr(sem, "fastembed_installed", lambda: True)
    e, code, why = make_embedder({"backend": "auto"})
    assert isinstance(e, sem.LocalEmbedder) and code is None and why == "local"

    monkeypatch.setenv("GEMINI_API_KEY", "x")
    e, code, why = make_embedder({"backend": "auto"})
    assert isinstance(e, sem.GeminiEmbedder) and e.model == "gemini-embedding-001"
    assert sem.default_min_score(e) == 0.68


async def test_kernel_adds_semantic_bookmark(kernel, monkeypatch):
    from ttl import kernel as kernel_mod

    emb = FakeEmbedder()
    monkeypatch.setattr(kernel_mod, "make_embedder", lambda cfg, cache_dir=None: (emb, None, "fake"))
    kernel.settings.set("memory.semantic.min_score", 0.8)
    iroha = kernel.registry.get("nanakiba_iroha")
    _add_food(iroha.root)
    idx = kernel.semantic_for(iroha)
    idx.wait(10)

    DM = "dm:nanakiba_iroha"
    mock.SCRIPT.append("プリンでしょ")
    await kernel.post(DM, "甘いもの好き？")
    await kernel.wait(DM)
    prompt = kernel.sessions[(DM, "nanakiba_iroha", "chat")].session.received[0]
    assert prompt.startswith("[記憶のしおり候補")
    assert "— hit: 意味が近い" in prompt
    assert (kernel.paths.runtime / "embeddings" / "nanakiba_iroha").is_dir()

    # off にしたら外れる
    kernel.settings.set("memory.semantic.backend", "off")
    monkeypatch.setattr(kernel_mod, "make_embedder", lambda cfg, cache_dir=None: (None, None, "off"))
    assert kernel.semantic_for(iroha) is None
