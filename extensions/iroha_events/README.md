# iroha_events（虹牙いろは イベント機構 Phase 1）

`Tusk_ToxicLove (TTL)` のモジュール型拡張機能（`docs/spec/10_character_events.md` 準拠）。
いろは専用の自然な会話イベント（プロット指針のみを LLM に渡し、セリフは毎回動的生成）を提供する。

## 収録イベント（Phase 1）
1. **`intro_tuskbatch`**：複数ファイル反復・バッチ作業の直後に `Tusk_basic_skills` の `/tuskbatch` を自然に紹介。
2. **`gamerseye_peek`**：四男兄貴（`GamersEYE`）の**読み取り専用**視覚連携イタズラ。同意をもらってから1回だけ画面を覗き（TTL 本体のウィンドウは塗りつぶして写さない。他の子との会話は TTL の記録から読む）、他VTuber・えっちなゲーム・別AIの気配があれば `jealous_sulk` へ遷移（`/pat` や慰めで照れ回復＆好感度ボーナス）。
3. **`name_unlock_serious`**：`private_mode_unlocked == false` かつ好感度 `0.45` 到達で真剣な名前呼び解禁イベントへ。
4. **昇格会話（`milestone_lv2` / `milestone_lv3`）**：Lv.1→2（0.30）・Lv.2→3（0.65）の一度きり節目反応。

## 導入＆設定
- TTL に取り込む：`ttl import extensions/iroha_events`（またはフォルダごと画面にドロップ）→ 設定 › 拡張 で `iroha_events` を有効化。
- `config.json` で `gamerseye_peek_enabled`（読み取り専用画面観測の ON/OFF）、`gamerseye_capture_image`、`mask_window_keywords`（写さないウィンドウ）、`peek_logs_enabled`（他の子との会話ログを読むか）、`gamerseye_cooldown_sec`、`jealous_comfort_turns` などをいつでも変更できる。
