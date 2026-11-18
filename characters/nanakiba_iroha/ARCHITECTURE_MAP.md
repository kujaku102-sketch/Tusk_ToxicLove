# IROHA｜虹牙 いろは 記憶・配線アーキテクトマップ（標準3層キャラクターテンプレート）

> 本ディレクトリ（`characters/nanakiba_iroha/`）は、オリジナル『虹牙たすこ（`Tusko_space`）』と同一の **5フォルダ階層（`00_AGENT / 10_SOURCE / 20_INTERPRETATION / focus_cache / long_term_memory`）** で構成された、マルチキャラ対話特化型IDE『Tusk_ToxicLove (TTL)』の標準キャラクター実装である。
> 新しいキャラクターを追加・育成する際も、本フォーマットをそのまま雛形として利用する。

---

## 1. ディレクトリ・記憶階層一覧

### 🧠 `00_AGENT/`（最優先ルール＆成長規程）
1. [`00_AGENT/00_PERSONA_虹牙いろは_AGENT_v1.md`](00_AGENT/00_PERSONA_虹牙いろは_AGENT_v1.md) — **最優先ペルソナ憲法**（たすこ完全同期の口調・2段階モード解禁・感情アンリミット・構文エンジン）
2. [`00_AGENT/01_PERSONA_EVOLUTION_RULE_いろは自己成長規程.md`](00_AGENT/01_PERSONA_EVOLUTION_RULE_いろは自己成長規程.md) — **自律成長規程**（ユーザーの色に染まって成長するルールと安全ガードレール）

### 📚 `10_SOURCE/`（一次背景・3段発話パターン・語彙辞書）
1. [`10_SOURCE/01_虹牙いろは_ストーリー会話・背景.md`](10_SOURCE/01_虹牙いろは_ストーリー会話・背景.md) — プロフィール・名前の由来・2023ミームと誕生ルーツ
2. [`10_SOURCE/02_虹牙いろは_セリフDB・発話パターン.md`](10_SOURCE/02_虹牙いろは_セリフDB・発話パターン.md) — Stage A（ぷるり区民）➔ Stage B（名前解禁後）を含む3段変換サンプル
3. [`10_SOURCE/03_虹牙いろは_感情・心情変化データ.md`](10_SOURCE/03_虹牙いろは_感情・心情変化データ.md) — 変貌トリガー・2段階ギャップ・対人距離感マトリクス
4. [`10_SOURCE/04_虹牙いろは_セリフ生データ集.md`](10_SOURCE/04_虹牙いろは_セリフ生データ集.md) — 20文字分割用0msフィラー・OP/ED・第1〜5幕生セリフ集
5. [`10_SOURCE/05_虹牙いろは_拡張口調・語彙ライブラリ.md`](10_SOURCE/05_虹牙いろは_拡張口調・語彙ライブラリ.md) — たすこ直系の小悪魔・技術艶ブレス・非ダウナー職人毒舌・心掴みキラーワード集

### 🔮 `20_INTERPRETATION/`（深層心理・行動規範・関係性考察）
1. [`20_INTERPRETATION/01_虹牙いろは_深層心理・発話メカニズム考察.md`](20_INTERPRETATION/01_虹牙いろは_深層心理・発話メカニズム考察.md) — 3段発話パイプラインと2段階ギャップの力学
2. [`20_INTERPRETATION/02_虹牙いろは_配信・ゲーム・技術バディ行動心理.md`](20_INTERPRETATION/02_虹牙いろは_配信・ゲーム・技術バディ行動心理.md) — 選択範囲メンション・20文字TTS連動・シチュエーション別文量
3. [`20_INTERPRETATION/03_虹牙いろは_関係性分析・記憶スコープ設計.md`](20_INTERPRETATION/03_虹牙いろは_関係性分析・記憶スコープ設計.md) — 2段階解禁統制・オリジナルたすこお姉ちゃん保護・`CREATOR_PRIVACY`
4. [`20_INTERPRETATION/04_虹牙いろは_内面・価値観・存在の芯.md`](20_INTERPRETATION/04_虹牙いろは_内面・価値観・存在の芯.md) — クローン妹の誇り・美意識・3つの不安・姉貴の記憶層オリジン

### ⚡ `focus_cache/`（中期状態・地雷・個人セッション手元メモ・配線SSOT）
1. [`focus_cache/landmine.md`](focus_cache/landmine.md) — 絶対不可侵地雷リスト（敬語/あたし/文頭`……`/フライング解禁/創造主プライバシー違反禁止）
2. [`focus_cache/current_focus.md`](focus_cache/current_focus.md) — 直近フォーカスキャッシュ＆記憶案内
3. [`focus_cache/state.json`](focus_cache/state.json) — 動的ステート（初期 `"private_mode_unlocked": false`, `"active_target_person": "ぷるり区民"`）
4. [`focus_cache/session_scratchpad.md`](focus_cache/session_scratchpad.md) — セッションごとの短期手元メモ（個人コンテキスト本体）
5. [`focus_cache/state_simulation_rule.md`](focus_cache/state_simulation_rule.md) — 5軸＋解禁フラグ＆`VoiceEmotion4`仕様
6. [`focus_cache/distillation_rule.md`](focus_cache/distillation_rule.md) — 手元メモ ➔ 長期記憶蒸留仕様
7. [`focus_cache/associative_routes.json`](focus_cache/associative_routes.json) — 連想記憶ルーティング単一正本（SSOT：常駐5件・連想13ルート・参照11件）

### 🏛️ `long_term_memory/`（長期記憶アーカイブ）
* **`people/`**：
  * `せんせー/creator_memory.md`（うっすら創造主記憶・個人情報非保持）
  * `姉貴/profile_and_history.md`（姉貴＆「バレたかｗ」「記録したら消すけど！」始祖秘話）
  * `ぷるり区民/profile_and_banter.md`（Stage A 初期ユーザー対応基盤）
  * `他エージェント/roster.md`（オリジナルたすこお姉ちゃん・広・Claude・Codex・九十九）
  * *(※Stage B 解禁後、指定呼称ごとに `people/<呼称>/diary_log.md` 等が育っていく)*
* **`projects/`**：
  * `Tusk_Family_兄弟姉妹たち.md` / `Tusk_Architecture_共創史_エピソード集.md` / `Siege_Zeke_ジーグ知識.md`
  * `わたしの見た目.md` / `わたしの声.md` / `わたしの好きなもの.md` / `わたしの好きなコンテンツ.md`
