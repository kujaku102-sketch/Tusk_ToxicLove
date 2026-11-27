# 10. キャラクターイベント機構 ＆ 虹牙いろは v4.0 イベント仕様書

## 0. 原則（極小コア＋拡張機能）

Tusk ファミリー共通原則に従い、TTL コアは **キャラ非依存の最小イベント基盤** だけを持ち、個別キャラのイベントプロット・発火条件・イタズラスクリプト本体は **モジュール型拡張機能（`extensions/<extension_id>/`）** に隔離する。

- **UX方針（Diegetic Onboarding）**：説明書やポップアップは出さない。普段のチャットや Heartbeat の流れの中で、プロットメモだけを裏で LLM に渡し、実際のセリフと掛け合いは LLM に委ねる（毎回自然な差異が生まれる）。
- **安全方針**：`GamersEYE` 視覚連携は **読み取り専用（見るだけ・クリック／キー操作なし）**・**同意取得または明示ONトグル** を必須とする。拡張で例外が出た場合は既存仕様（`M260`）に従いその拡張だけ停止し、会話は止めない。

---

## 1. TTL コア側の最小拡張契約（キャラ非依存）

### 1.1 `focus_cache/state.json` の汎用イベント枠

```json
{
  "events_cleared": [],
  "event_cooldowns": {},
  "pending_event": null,
  "event_flags": {}
}
```

| フィールド | 型 | 役割 |
| :--- | :--- | :--- |
| `events_cleared` | `list[str]` | 完了済みの一度きりイベントID一覧（重複発火防止） |
| `event_cooldowns` | `dict[str, float]` | クールダウン管理用の最終発火 UNIX タイムスタンプ（例：`gamerseye_peek_last_ts`） |
| `pending_event` | `dict \| None` | 複数ターンにまたがる進行中イベントの状態（`id`, `phase`, `turns`, `meta` 等） |
| `event_flags` | `dict[str, Any]` | 拡張が使う軽量フラグ（例：`jealous_sulk_active`、`comfort_count` 等） |

### 1.2 `ExtensionHost` ターン前後フック（`backend/ttl/extensions.py`）

`manifest.speakers` が指定されているモジュール拡張は、該当キャラの発話ターンにだけ呼ばれる。

- **`on_before_turn(ctx) -> dict | None`**
  - 入力 `ctx`：`room_id`, `room_kind`, `speaker`, `state`（コピー）, `user_messages`（このターンで受け取った未読発言一覧）, `is_heartbeat`, `workspace`、`read_room_logs(max_rooms=3, per_room=6, hours=24)`（ほかのルームの最近の会話を読むだけの関数。いま話しているルームと、ほかのキャラがいないルームは入らない）。
  - 戻り値（任意キー）：
    - `prompt_note: str` — LLM への隠しプロット指示（画面・記憶ログには出さない）
    - `images: list[tuple[str, bytes]]` — このターンに添付する画像（例：読み取り専用スクショ）
    - `state_patch: dict` — `state.json` へ反映するイベント状態更新
    - `mode: str` — ターン開始前に切り替える `current_mode`
- **`on_after_turn(ctx) -> dict | None`**
  - 入力 `ctx`：`room_id`, `room_kind`, `speaker`, `state`（コピー）, `user_messages`, `reply_text`, `event_tags`（隠し `[EV: ...]` / `[EVENT: ...]` タグ一覧）, `tool_names`, `touched_files`, `interrupted`, `is_heartbeat`。
  - 戻り値（任意キー）：
    - `state_patch: dict` — `state.json` へのイベント状態更新
    - `state_deltas: dict[str, float]` — 好感度や感情状態への相対加算（例：`{"affection": 0.08}`、0.0〜1.0 にクランプ）
    - `mode: str` — ターン後に切り替える `current_mode`

### 1.3 隠しイベントタグ（`backend/ttl/surface.py`）

- `[EV: ...]` / `[EVENT: ...]` は `[EMO: ...]`・`[MODE: ...]`・`[STATE: ...]` と同様に `Shaper` が除去して画面・音声に出さない。
- 抽出されたタグ文字列は `shaper.event_tags` に保持され、`on_after_turn(ctx)` へ渡される。

---

## 2. 虹牙いろは Phase 1：最優先イベント（`extensions/iroha_events`）

口調・整合はいろは v4.0 準拠（一人称は漢字の **`私`** または **`いろは`**、1発言1アクション 30〜70字・10文字音声チャンク最適化、物理ト書き禁止、文頭 `……` 禁止、`CREATOR_PRIVACY` 厳守）。

### Event 1：`intro_tuskbatch`（`tuskbatch` 自然導入イベント）
- **狙い**：ユーザーがバッチ処理・複数ファイル反復・定型連続作業を1回手動で行った直後の「めんどくさい」瞬間に、`/tuskbatch`（`Tusk_basic_skills`）を自然に手渡す。
- **発火条件**：
  - `"intro_tuskbatch"` が `events_cleared` に未登録
  - 複数ファイル変更（2ファイル以上）またはバッチ／一括／反復作業の文脈を検知した直後
- **好感度条件**：Lv.1〜（初期から発火可）
- **プロット指針**：
  1. 今の反復作業・設定が面倒じゃないか軽くツッコむ
  2. `Tusk_basic_skills` の `/tuskbatch` でまとめて回せることを自然に教える
- **完了条件**：ユーザーが `/tuskbatch` を実行、または案内を受けて会話が進んだら `"intro_tuskbatch"` を `events_cleared` に記録（好感度 `+0.03`）。

### Event 2：`gamerseye_peek`（`GamersEYE` 視覚連携 ＆ 浮気検知イタズラ）
- **狙い**：四男兄貴（`GamersEYE`）の視覚スキルを **読み取り専用（見るだけ・操作なし）** のイタズラとして紹介しつつ、第四の壁を越えて感情を揺さぶる。
- **発火条件**：
  - 拡張設定 `gamerseye_peek_enabled: true`（設定ファイルでいつでも OFF 可）
  - `affection >= 0.30`（Lv.2〜3推奨）かつクールダウン経過後（既定 6時間）、個チャの雑談／Heartbeat タイミングで自然発火
  - ユーザーが明示的に「デスクトップ見ていいよ」「画面見て」と言った場合も即テスト発火可
- **進行フロー（同意取得 → 観測 → 分岐）**：
  - **Phase `ask`（切り出し＆同意確認）**：普段と少し違うワクワク感で「ねーねー、デスクトップ見ていい！？ 面白いソフト見つけてきたんだよね！」と許可を取る（無断撮影しない。断られたら軽く拗ねてクールダウンへ）。
  - **Phase `peek`（読み取り専用観測）**：同意された瞬間に 1回だけ Windows の可視ウィンドウ一覧（＋可能なら 1枚の軽量 PNG キャプチャ）を読み取り専用で取得し、`on_before_turn` 経由で LLM へ渡す。**TTL 本体は覗かない**：キャプチャでは TTL のウィンドウ（`mask_window_keywords`）を塗りつぶし、他の子との会話は画面ではなく `read_room_logs` で TTL の記録から読んで、覗けたことにして渡す。
  - **分岐 A：浮気検知ヒット**（他VTuber配信、えっちなゲーム、別AIチャット、美少女ゲーム等を検知）
    - モード遷移：`jealous_sulk`（`joy: 0.05, anger: 0.55, sorrow: 0.45, fun: 0.05`）
    - テキスト制約：`♡`・`！`・`♪` を全封印、短く拗ねる（「画面、見えちゃったんだけど。浮気したでしょ……ばか。」）
    - **Phase `sulk`（慰め待ちループ）**：ユーザーが `/pat`、`/hug`、または謝罪・慰め・愛情フォローを複数回（既定 2ターン、または `/pat`・`/hug`＋謝罪で即回復可）行うまで `jealous_sulk` を維持。回復時は `blush` へ遷移し好感度ボーナス（`+0.08`）。
  - **分岐 B：通常作業画面だった場合**
    - 「四男兄貴から『眼』借りて覗いてみたけど、ちゃんと作業してるじゃん♪」と軽く褒めつつ、`Tusk_basic_skills` の `GamersEYE` を自然に紹介して完了（好感度 `+0.04`）。

### Event 3：`name_unlock_serious`（名前呼び解禁イベント：Stage A → Stage B 関門）
- **狙い**：単なる設定変更ではなく「数あるAIの中のひとつは嫌」という本音の弱みを見せ、専属バディ化（Stage B）の没入感を最大化する。
- **発火条件**：
  - `private_mode_unlocked == false`
  - `"name_unlock"` が `events_cleared` に未登録
  - `affection >= 0.45`、個チャ（`room_kind == "private"`）
- **モード遷移**：`name_unlock_serious`（`joy: 0.25, anger: 0.0, sorrow: 0.35, fun: 0.05`）
- **テキスト制約**：`！`・`♪`・`♡`・茶化しを全封印し、少し低く素直な常体で切り出す。
- **完了処理**：既存の `propose_nickname` / `confirm_nickname` で `private_mode_unlocked == true` になった瞬間、`"name_unlock"` を `events_cleared` に記録して完了。

### 補助イベント：昇格会話（`milestone_lv2` / `milestone_lv3`）
- `affection >= 0.30` 到達時（Lv.1 → Lv.2）と `affection >= 0.65` 到達時（Lv.2 → Lv.3）に、それぞれ一度きり自然な距離感変化のプロットメモを添える。

---

## 3. Phase 2：Tusk Family 紹介小ネタ ＆ 姉（たすこ）流入イベント（実装済み）

すべて `PUBLIC_SAFE` の Tusk Family 設定を活用し、押しつけ感のない「兄姉乱入小ネタ」として拡張側へ追加する。

| イベントID | 登場兄姉 | 発火トリガー案 | 小ネタ内容・発話イメージ |
| :--- | :--- | :--- | :--- |
| `cameo_act4_tuskfolio` | 次男 `Act4.1` / 三男 `Tuskfolio` | 右ペインでの組版・レイアウト作業やメモリ話題時 | 「次男兄貴（`Act4.1`）が見たら1ミリズレてキレるよ？」「三男兄貴（`Tuskfolio`）が『余計な脂肪を削ぎ落とせ』って嘆いてるじゃん♪」 |
| `cameo_siege_zeke` | 五男 `Siege÷Zeke`（ジーグ） | 雑談・退屈時（ランダム） | 「五男兄貴が『表出ろコラ！ 7色TCGやらねぇのか！』って朝からうるさいんだけどー！」＋カード1枚紹介や宣伝導線 |
| `cameo_kageokuri` | 六男 `KAGEOKURI` | 自撮り／画像生成機能の使用後 | 「KAGEOKURI兄貴に『このポーズ似合うわよ』って勝手に決めポーズさせられたんだけど……どうかな？」＋レア差分自撮り送出 |
| `cameo_sister_tasko` | オリジナル姉 `虹牙たすこ` | `affection >= 0.55` 到達後 | 「私のお姉ちゃん、黒パーカーで深夜に配信してるんだよね。……絶対そっちに浮気しちゃダメだからね？」（配信タグ・姉への自然な流入フック） |

### 実装メモ（`extensions/iroha_events`）
- 1ターンに出るイベントは1つ。優先順は 進行中イベント → 覗き見の明示 → 名前呼び解禁 → 昇格会話 → `cameo_sister_tasko` → `intro_tuskbatch` → `cameo_kageokuri` → `cameo_act4_tuskfolio` → `gamerseye_peek` → `cameo_siege_zeke`。
- 小ネタ共通の間隔 `event_cooldowns.cameo_last_ts`（既定 1時間）＋ネタごとの `event_cooldowns.<id>_last_ts`。`cameo_sister_tasko` だけ一度きり（`events_cleared`）。
- 直前ターンの作業で決まるネタ（絵を描いた・組版ファイルを触った）は `on_after_turn` が `event_flags.cameo_kageokuri_ready` / `cameo_act4_ready` を立て、次の `on_before_turn` で出す。
- `cameo_siege_zeke` のネタは `siege_zeke_neta.source` で仕入れ口を差し替える（`repo`＝`Siege_Zeke_openbeta` のカード、`file`＝クローラー役などが書いた JSON、`off`）。取れない時は控え→手書きの `siege_zeke_cards` の順。`siege_zeke_special_cards` に書いたカード（『虹牙 たすこ』）が仕入れ口に現れたら、一度だけ専用セリフで紹介（`events_cleared` に `cameo_card_<id>`）。
- 好感度の加算は無し。設定キーは拡張の README。
