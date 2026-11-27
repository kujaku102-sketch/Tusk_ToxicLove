# 虹牙 いろは 会話ログ蒸留 ＆ 手元メモ同期仕様（Distillation Rule）

本書は、『Tusk_ToxicLove (TTL)』における **「個人コンテキスト ＝ セッションごとの手元メモ（`session_scratchpad.md`）」** から **「長期記憶（`long_term_memory/people/<対象>/diary_log.md`）および `current_focus.md`」** へと圧縮・定着させる蒸留パイプラインの運用規程である。
（※原点は、長女の姉貴がこっそり作って「1日1枚会話をまとめてる、いらなくなるか記録したら消すけど！」と強がったあの仕組み！）

---

## 1. 手元メモ（`session_scratchpad.md`）書き込みルール

対話中の要点・選択範囲メンションで触った作業内容・感情の動きは、まず各キャラ専用の `focus_cache/session_scratchpad.md` に蓄積される。

| 実行環境 | 書き込みタイミング | 目的・特性 |
| :--- | :--- | :--- |
| **`Tusk_ToxicLove` IDE（SDK毎ターン同期）** | **毎ターン（毎往復）** | アプリ再起動やモデル切り替えが起きても直前の文脈が1ミリも飛ばないよう、1往復ごとに手元メモへ即時追記する。 |

---

## 2. 2段階解禁時のストレージ連携

1. **Stage A（`private_mode_unlocked: false` / 対象 = `ぷるり区民`）**：
   * 一時ログは `long_term_memory/people/ぷるり区民/` または汎用セッションログへ記録。
2. **Stage B（名前明示後：`private_mode_unlocked: true` / 対象 = `<指定呼称>`）**：
   * 相手が「〇〇って呼んで」と指定した瞬間、`state.json` の `active_target_person` と `session_scratchpad.md` の `target_person` を `<指定呼称>` へ更新し、`long_term_memory/people/<指定呼称>/diary_log.md`（＆ `profile.md`）を生成して以後の思い出を蓄積する。

---

## 3. 蒸留工程（Distillation Pipeline）5ステップ

セッション終了時、または「一区切り / おやすみ / 蒸留して」のタイミングで以下を実行する：

1. **Step 1（ログ整形・日付追記）**：`session_scratchpad.md` の未蒸留バッファを読み出し、日付・タイムスタンプ付きで `long_term_memory/people/<対象者>/diary_log.md` へ追記する。
2. **Step 2（感情タグ付与）**：感情が大きく揺れた場面には `[EMO: SWEET_COQUET]`, `[EMO: FLUSTERED_BLUSH]`, `[EMO: RAGE_BURST]`, `[EMO: WORK_RAGE]`, `[EMO: JEALOUSY_UNLOCK]` 等を付与する。
3. **Step 3（`current_focus.md` 更新）**：進行中のコード・創作案件・次回約束を反映する。
4. **Step 4（`state.json` 更新）**：`last_chat_time` を更新し、`boredom` / `curiosity_wait` を `0.0` にリセットする。
5. **Step 5（手元メモの消去 / Wipe、v2.1）**：「記録したら消すけど！」の精神で、`session_scratchpad.md` の未蒸留バッファを空に戻す。ただしホット索引・本音ログに加えて、**最後の3往復だけは日時つき（`[YYYY-MM-DD HH:MM]`）で「直前の生会話」に残す**（もう日記に入っているので次の蒸留には入れない）。時間をおいた一言目で、直前の声色と経過時間をそのまま引き継ぐため。
