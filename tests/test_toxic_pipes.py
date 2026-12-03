"""ToxicPipes 単体テスト ＆ nanakiba_iroha 実データ Read-Only 結合テスト."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from ttl.toxic_pipes import (
    ERR_PATH_OUT_OF_SCOPE,
    ToxicPipes,
    WARN_BOOKMARK_INDEX_BROKEN,
    WARN_CLIP_LIMIT_EXCEEDED,
    WARN_MEMORY_NOT_FOUND,
    resolve_session_filename,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
IROHA_DIR = REPO_ROOT / "characters" / "nanakiba_iroha"


def _build_fixture_char(root: Path) -> Path:
    """テスト用の軽量キャラクター記憶フォルダを構築する."""
    char_dir = root / "test_char"
    (char_dir / "00_AGENT").mkdir(parents=True)
    (char_dir / "10_SOURCE").mkdir(parents=True)
    (char_dir / "20_INTERPRETATION").mkdir(parents=True)
    (char_dir / "focus_cache").mkdir(parents=True)
    (char_dir / "long_term_memory" / "projects").mkdir(parents=True)

    (char_dir / "00_AGENT" / "persona.md").write_text("# 秘密の憲法\n", encoding="utf-8")

    voice_md = "\n".join(
        [
            "# 音声ランタイム記録",
            "概要テキスト。",
            "",
            "## マイク設定",
            "入力ゲインは 0.8。",
            "",
            "## 音声モデルと速度",
            "Flash-lite は応答がとても速い。",
            "Aivis での読み上げテストが良好だった。",
            "",
            "## 付録",
            *[f"補足行 {i}" for i in range(1, 120)],
        ]
    )
    (char_dir / "long_term_memory" / "projects" / "voice.md").write_text(voice_md, encoding="utf-8")
    (char_dir / "20_INTERPRETATION" / "private_note.md").write_text(
        "# 秘密ノート\nこれは個チャ限定。\n",
        encoding="utf-8",
    )

    routes = {
        "schema_version": 1,
        "character_id": "test_char",
        "routes": [
            {
                "id": "voice_project",
                "label": "音声ランタイム記録",
                "scope": "PUBLIC_SAFE",
                "file": "long_term_memory/projects/voice.md",
                "keywords": ["音声", "Flash-lite", "Aivis"],
                "aliases": {"音声": ["音声モデルと速度"]},
            },
            {
                "id": "private_secret",
                "label": "個チャ限定ノート",
                "scope": "PRIVATE_CORE",
                "file": "20_INTERPRETATION/private_note.md",
                "keywords": ["秘密ノート"],
            },
        ],
    }
    (char_dir / "focus_cache" / "associative_routes.json").write_text(
        json.dumps(routes, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return char_dir


class TestToxicPipes(unittest.TestCase):
    def test_resolve_session_filename(self) -> None:
        self.assertEqual(resolve_session_filename("dm"), "dm.md")
        self.assertEqual(resolve_session_filename("dm_user1"), "dm_user1.md")
        self.assertEqual(resolve_session_filename("work"), "room_work.md")
        self.assertEqual(resolve_session_filename("room_zatsudan"), "room_zatsudan.md")
        # TTL カーネルのルームID：個チャは dm:<キャラID>、":" は吸収する
        self.assertEqual(resolve_session_filename("dm:nanakiba_iroha"), "dm.md")
        self.assertEqual(resolve_session_filename("team:dev"), "room_team_dev.md")
        with self.assertRaises(ValueError):
            resolve_session_filename("../escape")

    def test_auto_log_dm_and_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            char_dir = _build_fixture_char(Path(tmp))
            dm_pipes = ToxicPipes(char_dir, room_id="dm", char_name="iroha")
            res = dm_pipes.append_auto_log(
                user_text="おはよう！\n音声テストしたよ",
                reply_text="おはよっ！ちゃんと声届いた？",
                speaker="user",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["path"], "focus_cache/sessions/dm.md")

            dm_text = (char_dir / "focus_cache" / "sessions" / "dm.md").read_text(encoding="utf-8")
            self.assertIn("おはよう！ / 音声テストしたよ", dm_text)
            self.assertIn("**iroha**: おはよっ！ちゃんと声届いた？", dm_text)

            group_pipes = ToxicPipes(char_dir, room_id="work", char_name="iroha")
            res_g = group_pipes.append_auto_log(
                user_text="設計見直そう",
                reply_text="りょーかい！",
                other_messages=[("claude", "仕様書を確認したよ")],
            )
            self.assertTrue(res_g["ok"])
            self.assertEqual(res_g["path"], "focus_cache/sessions/room_work.md")
            group_text = (char_dir / "focus_cache" / "sessions" / "room_work.md").read_text(encoding="utf-8")
            self.assertIn("**claude**: 仕様書を確認したよ", group_text)

    def test_clipboard_pin_truncate_and_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            char_dir = _build_fixture_char(Path(tmp))
            pipes = ToxicPipes(char_dir, max_clips_per_session=2)

            r1 = pipes.clip_remember("ToxicPipesは4本構成で進める", tag="project", priority="high")
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["priority"], "high")
            self.assertFalse(r1["truncated"])

            r2 = pipes.clip_remember("あ" * 300, tag="long_note", priority="invalid_val")
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["priority"], "normal")
            self.assertTrue(r2["truncated"])

            r3 = pipes.clip_remember("3件目は上限超過")
            self.assertFalse(r3["ok"])
            self.assertEqual(r3["code"], WARN_CLIP_LIMIT_EXCEEDED)

            block = pipes.recent_clipboard_block(limit=5)
            self.assertIn("ToxicPipesは4本構成で進める", block)

    def test_memory_reader_readonly_and_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            char_dir = _build_fixture_char(Path(tmp))
            pipes = ToxicPipes(char_dir, max_read_lines=20, max_read_chars=2500)

            # 正常スライス & 行幅クランプ
            r_ok = pipes.read_memory("long_term_memory/projects/voice.md", start_line=1, end_line=100)
            self.assertTrue(r_ok["ok"])
            self.assertEqual(r_ok["start_line"], 1)
            self.assertEqual(r_ok["end_line"], 20)
            self.assertTrue(r_ok["truncated"])
            self.assertTrue(r_ok["has_more"])
            self.assertEqual(r_ok["next_start_line"], 21)

            # パストラバーサル拒否 (F042)
            r_trav = pipes.read_memory("../outside.txt")
            self.assertFalse(r_trav["ok"])
            self.assertEqual(r_trav["code"], ERR_PATH_OUT_OF_SCOPE)

            # 00_AGENT/ はホワイトリスト外 (F042)
            r_agent = pipes.read_memory("00_AGENT/persona.md")
            self.assertFalse(r_agent["ok"])
            self.assertEqual(r_agent["code"], ERR_PATH_OUT_OF_SCOPE)

            # 絶対パス拒否 (F042)
            r_abs = pipes.read_memory("C:/Windows/System32/drivers/etc/hosts")
            self.assertFalse(r_abs["ok"])
            self.assertEqual(r_abs["code"], ERR_PATH_OUT_OF_SCOPE)

            # 不在ファイル (M623)
            r_missing = pipes.read_memory("long_term_memory/projects/nonexistent.md")
            self.assertFalse(r_missing["ok"])
            self.assertEqual(r_missing["code"], WARN_MEMORY_NOT_FOUND)

            # Read-Only 保証: write/delete 系メソッドが存在しない
            for forbidden in ("write_memory", "delete_memory", "edit_memory", "overwrite_memory"):
                self.assertFalse(hasattr(pipes.memory_reader, forbidden))

    def test_bookmark_hint_matching_scope_and_clipboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            char_dir = _build_fixture_char(Path(tmp))
            pipes = ToxicPipes(char_dir, allowed_scopes={"PUBLIC_SAFE"})

            # キーワード + aliases で「## 音声モデルと速度」(7行目開始) をピンポイント特定
            hints = pipes.find_bookmark_hints("昨日の音声テストどうだった？")
            self.assertEqual(len(hints), 1)
            self.assertEqual(hints[0].path, "long_term_memory/projects/voice.md")
            self.assertEqual(hints[0].start_line, 7)

            # ヒット0件ならプロンプト無変更（0 tokens）
            plain = "おなかすいたなぁ"
            self.assertEqual(pipes.inject_bookmark_hints(plain), plain)

            # PUBLIC_SAFE のみ許可時は PRIVATE_CORE ルートが出ない
            self.assertEqual(pipes.find_bookmark_hints("秘密ノートを見せて"), [])

            # 個チャ（allowed_scopes=None）なら PRIVATE_CORE もヒットする
            dm_pipes = ToxicPipes(char_dir, allowed_scopes=None)
            dm_hints = dm_pipes.find_bookmark_hints("秘密ノートを見せて")
            self.assertEqual(len(dm_hints), 1)
            self.assertEqual(dm_hints[0].path, "20_INTERPRETATION/private_note.md")

            # clipboard.md に追記された項目もしおり候補として浮上する
            pipes.clip_remember("ToxicPipesの実装を今日中に仕上げる", tag="project", priority="high")
            clip_hints = pipes.find_bookmark_hints("ToxicPipesの進捗どう？")
            self.assertTrue(any(h.path == "focus_cache/clipboard.md" for h in clip_hints))

    def test_fulltext_finds_unrouted_memory_by_partial_match(self) -> None:
        """辞書（routes）に載っていない記憶も、本文の部分一致で行番号つきのしおりになる（Phase 2）."""
        with tempfile.TemporaryDirectory() as tmp:
            char_dir = _build_fixture_char(Path(tmp))
            food = ["# ごはんメモ", *[f"雑記 {i}" for i in range(1, 60)], "## 好きな食べ物", "味噌ラーメンが一番。", "餃子もいける。"]
            (char_dir / "long_term_memory" / "projects" / "food.md").write_text("\n".join(food), encoding="utf-8")
            pipes = ToxicPipes(char_dir)

            hints = pipes.find_bookmark_hints("ラーメン食べに行こうよ")
            self.assertEqual([h.path for h in hints], ["long_term_memory/projects/food.md"])
            self.assertEqual(hints[0].start_line, 61)  # 「## 好きな食べ物」の節
            self.assertIn("ラーメン", hints[0].matched_keywords)
            read_res = pipes.read_memory(hints[0].path, hints[0].start_line, hints[0].end_line)
            self.assertIn("味噌ラーメン", read_res["content"])

            # 2 文字の語でも当たる
            self.assertEqual([h.path for h in pipes.find_bookmark_hints("餃子どう？")], ["long_term_memory/projects/food.md"])
            # 辞書で当たったファイルは二重に出さない
            voice = pipes.find_bookmark_hints("Aivisの読み上げ")
            self.assertEqual([h.path for h in voice], ["long_term_memory/projects/voice.md"])

            # 書き換えたら次の検索で入れ直される
            (char_dir / "long_term_memory" / "projects" / "food.md").write_text("# ごはんメモ\nカレー派になった。\n", encoding="utf-8")
            self.assertEqual(pipes.find_bookmark_hints("ラーメン食べに行こうよ"), [])
            self.assertEqual(pipes.find_bookmark_hints("カレー食べたい")[0].path, "long_term_memory/projects/food.md")

    def test_fulltext_respects_scopes(self) -> None:
        """PRIVATE_CORE のファイルは本文に当たっても、隠す時は全文検索からも出ない."""
        with tempfile.TemporaryDirectory() as tmp:
            char_dir = _build_fixture_char(Path(tmp))
            (char_dir / "focus_cache" / "sessions").mkdir()
            (char_dir / "focus_cache" / "sessions" / "dm.md").write_text("個チャ限定の話をした\n", encoding="utf-8")
            (char_dir / "00_AGENT" / "persona.md").write_text("# 憲法\n個チャ限定の約束\n", encoding="utf-8")

            dm = ToxicPipes(char_dir)
            self.assertEqual([h.path for h in dm.find_bookmark_hints("個チャ限定って何だっけ")],
                             ["20_INTERPRETATION/private_note.md"])

            group = ToxicPipes(char_dir, denied_scopes={"PRIVATE_CORE"})
            self.assertEqual(group.find_bookmark_hints("個チャ限定って何だっけ"), [])

            public_only = ToxicPipes(char_dir, allowed_scopes={"PUBLIC_SAFE"})
            self.assertEqual(public_only.find_bookmark_hints("個チャ限定って何だっけ"), [])

    def test_fulltext_unavailable_falls_back_to_routes(self) -> None:
        import sqlite3
        from unittest import mock

        from ttl.toxic_pipes import WARN_FULLTEXT_UNAVAILABLE

        with tempfile.TemporaryDirectory() as tmp:
            char_dir = _build_fixture_char(Path(tmp))
            with mock.patch("ttl.toxic_pipes.fulltext.sqlite3.connect", side_effect=sqlite3.OperationalError("no fts5")):
                pipes = ToxicPipes(char_dir)
            self.assertEqual(pipes.bookmark_hint.fulltext_error_code, WARN_FULLTEXT_UNAVAILABLE)
            self.assertEqual(pipes.find_bookmark_hints("音声テスト")[0].path, "long_term_memory/projects/voice.md")

    def test_broken_routes_json_fails_soft(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            char_dir = _build_fixture_char(Path(tmp))
            (char_dir / "focus_cache" / "associative_routes.json").write_text("{broken", encoding="utf-8")

            pipes = ToxicPipes(char_dir)
            self.assertEqual(pipes.bookmark_hint.last_error_code, WARN_BOOKMARK_INDEX_BROKEN)
            self.assertEqual(pipes.inject_bookmark_hints("音声テスト"), "音声テスト")

    def test_integration_with_nanakiba_iroha_readonly(self) -> None:
        """配布キャラ nanakiba_iroha の実データで Pipe 4 -> Pipe 3 が通ることを検証."""
        if not IROHA_DIR.exists():
            self.skipTest("nanakiba_iroha directory not found")

        pipes = ToxicPipes(IROHA_DIR, room_id="dm", char_name="iroha")
        hints = pipes.find_bookmark_hints("ぷるり区民のみんなに挨拶しよう！")
        self.assertGreaterEqual(len(hints), 1)

        top = hints[0]
        read_res = pipes.read_memory(top.path, start_line=top.start_line, end_line=top.end_line)
        self.assertTrue(read_res["ok"], f"read_memory failed for {top.path}: {read_res}")
        self.assertTrue(len(read_res["content"]) > 0)


if __name__ == "__main__":
    unittest.main()
