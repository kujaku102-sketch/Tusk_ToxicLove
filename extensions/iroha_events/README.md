# iroha_events（虹牙いろは イベント機構 Phase 1＋2）

`Tusk_ToxicLove (TTL)` のモジュール型拡張機能（`docs/spec/10_character_events.md` 準拠）。
いろは専用の自然な会話イベント（プロット指針のみを LLM に渡し、セリフは毎回動的生成）を提供する。

## 収録イベント（Phase 1）
1. **`intro_tuskbatch`**：複数ファイル反復・バッチ作業の直後に `Tusk_basic_skills` の `/tuskbatch` を自然に紹介。
2. **`gamerseye_peek`**：四男兄貴（`GamersEYE`）の**読み取り専用**視覚連携イタズラ。同意をもらってから1回だけ画面を覗き（TTL 本体のウィンドウは塗りつぶして写さない。他の子との会話は TTL の記録から読む）、他VTuber・えっちなゲーム・別AIの気配があれば `jealous_sulk` へ遷移（`/pat` や慰めで照れ回復＆好感度ボーナス）。
3. **`name_unlock_serious`**：`private_mode_unlocked == false` かつ好感度 `0.45` 到達で真剣な名前呼び解禁イベントへ。
4. **昇格会話（`milestone_lv2` / `milestone_lv3`）**：Lv.1→2（0.30）・Lv.2→3（0.65）の一度きり節目反応。

## 収録イベント（Phase 2：Tusk Family 小ネタ）
小ネタは全部まとめて `cameo_min_gap_sec`（既定1時間）に1回まで、ネタごとにもクールダウンあり。作業の急ぎ（エラー・実装して 等）の時は出ない。
5. **`cameo_act4_tuskfolio`**：組版・レイアウト・PDF の話（または `.folio` `.pdf` `.idml` 等を触った次のターン）で次男兄貴 `Act4.1`、メモリ・重さの話で三男兄貴 `Tuskfolio` を引き合いに一言からかう（12時間に1回）。
6. **`cameo_siege_zeke`**：Heartbeat（30%）・「暇」「退屈」等（必ず）・普通の雑談（5%）で五男兄貴ジーグが「7色TCGやらねぇのか！」と乱入（12時間に1回）。ついでにネタを1つ紹介する。ネタの仕入れ口は `siege_zeke_neta.source` で差し替える：
   - `repo`（既定）：`Siege_Zeke_openbeta` の `main` からカードを1枚。索引（`std_ex.js` / `sztb_ex.js`）は1日1回だけ取り、カードは出す時に1枚だけ取る。つながらない時は前に取れたカードの控え（`neta_cache.json`、40枚まで）から出す。
   - `file`：`path` の JSON を読む（クローラー役の出力用）。JSON 配列・`{"items": [...]}`・JSON Lines のどれでもよく、1件は文字列か `name`/`title`・`text`/`summary`・`url` を持つ dict（カードの定義そのままでも可）。相対パスは拡張のフォルダから。
   - `off`：仕入れない。
   - どれも空だった時は `siege_zeke_cards`（手書きの一覧）から。宣伝の一言は `siege_zeke_promo`。
   - **特別カード**（`siege_zeke_special_cards`）：仕入れ口に名前が `match` のカードが現れたら、次のジーグ乱入で一度だけ `line` のセリフで紹介する（`{name}` は呼び名、解禁前は「ぷるり区民」。Lv.3 前は `♡` を外す）。索引を取り直した時に、新しく足されたカードだけ中身を見る。今は『虹牙 たすこ』のカード（そのうち実装）を入れてある。
7. **`cameo_kageokuri`**：いろはが `generate_image` で絵を描いた次のターンに、六男兄貴 `KAGEOKURI` に決めポーズさせられた体で照れる。`cameo_kageokuri_selfie` が ON ならレア差分自撮りを1枚描く（6時間に1回）。
8. **`cameo_sister_tasko`**：個チャで好感度 `0.55` 以上になったら一度だけ、姉のたすこ（黒パーカーで深夜配信）の話をして「浮気しちゃダメ」と釘を刺す。`sister_tasko_hint` に配信の探し方を書いておけば聞かれた時に答える。

## 導入＆設定
- TTL に取り込む：`ttl import extensions/iroha_events`（またはフォルダごと画面にドロップ）→ 設定 › 拡張 で `iroha_events` を有効化。
- `config.json` で `gamerseye_peek_enabled`（読み取り専用画面観測の ON/OFF）、`gamerseye_capture_image`、`mask_window_keywords`（写さないウィンドウ）、`peek_logs_enabled`（他の子との会話ログを読むか）、`gamerseye_cooldown_sec`、`jealous_comfort_turns` などをいつでも変更できる。
- Phase 2 は `cameos_enabled` で全部まとめて、`cameo_*_enabled` / `sister_tasko_enabled` で個別に OFF できる。
