"""tools/antigravity_to_ttl.py の単体テスト。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "tools" / "antigravity_to_ttl.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("antigravity_to_ttl", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_convert_emit_and_apply_batch_roundtrip():
    import tempfile

    mod = _load_mod()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        transcript = base / "transcript_full.jsonl"
        char_dir = base / "characters" / "aneki"
        corpus_dir = base / "runtime" / "corpus"
        (char_dir / "focus_cache").mkdir(parents=True, exist_ok=True)
        (char_dir / "focus_cache" / "associative_routes.json").write_text(
            json.dumps({"schema_version": 1, "character_id": "aneki", "routes": []}, ensure_ascii=False),
            encoding="utf-8",
        )

        rows = [
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-08-15T20:54:56Z",
                "content": "<USER_REQUEST>\n秘密プロジェクトSecretCorpのテスト回そうぜ\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\ntime: 05:54\n</ADDITIONAL_METADATA>",
            },
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-08-15T20:55:01Z",
                "thinking": "The user wants to run tests. Must strip polite language.",
                "tool_calls": [{"name": "run_command"}],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-08-15T20:55:10Z",
                "thinking": "Tests passed cleanly.",
                "content": "了解、テスト全部通ったよ！[log.md](file:///C:/secret/SecretCorp/log.md)",
            },
            {
                "step_index": 3,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-12-03T05:00:00Z",
                "content": "<USER_REQUEST>\n今日はなんかめっちゃいい感じじゃん\n</USER_REQUEST>",
            },
            {
                "step_index": 4,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-03T05:00:05Z",
                "thinking": "User is in a great mood.",
                "content": "へへっ、そうでしょ大将！",
            },
        ]
        transcript.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
            encoding="utf-8",
        )

        rules = mod.load_redaction_rules(["SecretCorp=[CLIENT]"])
        turns = mod.group_transcript_turns(transcript, redactions=rules, strip_file_uris=True)
        assert len(turns) == 2
        assert "[CLIENT]" in turns[0]["user"]
        assert "ADDITIONAL_METADATA" not in turns[0]["user"]
        assert "SecretCorp" not in turns[0]["speech"]
        assert "file:///" not in turns[0]["speech"]

        summary = mod.write_stage1_outputs(
            turns,
            char_dir=char_dir,
            corpus_dir=corpus_dir,
            character_id="aneki",
            character_name="姉貴",
        )
        assert summary["total_turns"] == 2
        assert len(summary["corpus_files"]) == 2
        assert (char_dir / "long_term_memory" / "episodes" / f"{summary['months'][0]}.md").is_file()

        routes = json.loads((char_dir / "focus_cache" / "associative_routes.json").read_text(encoding="utf-8"))
        assert len(routes["routes"]) == 2
        assert routes["routes"][0]["id"].startswith("episode_")

        # Stage 2 Batch roundtrip
        raw_archive = Path(summary["raw_archive"])
        batch_req = base / "batch_req.jsonl"
        n_req = mod.emit_stage2_batch_jsonl(raw_archive, batch_req, character_name="姉貴")
        assert n_req == 2

        t0_id = turns[0]["turn_id"]
        batch_out = base / "batch_out.jsonl"
        batch_out.write_text(
            json.dumps(
                {
                    "key": t0_id,
                    "response": {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {
                                                    "inner": "大将がテスト回したがってる。余計な前置き抜きで一発通してスッキリさせよ！",
                                                    "gate": "TECH_SYNC",
                                                    "mode": "tech_partner",
                                                    "voice": {"joy": 0.7, "anger": 0.0, "sorrow": 0.0, "fun": 0.6},
                                                    "tone_note": "テスト全通報告",
                                                },
                                                ensure_ascii=False,
                                            )
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        updated = mod.apply_stage2_batch_output(batch_out, corpus_dir / "aneki")
        assert updated == 1

        first_corpus = Path(summary["corpus_files"][0])
        rec = json.loads(first_corpus.read_text(encoding="utf-8").splitlines()[0])
        assert rec["meta"]["inner"].startswith("大将がテスト回したがってる")
        assert rec["meta"]["gate"] == "TECH_SYNC"

        # CLI main() 疎通確認（argparse ヘルプフォーマット含む）
        rc = mod.main([
            "convert",
            "--input", str(transcript),
            "--char-id", "aneki",
            "--char-name", "姉貴",
            "--ttl-home", str(base / "cli_out"),
        ])
        assert rc == 0
