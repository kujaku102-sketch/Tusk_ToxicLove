# 04. 3層記憶

## 1. 配置

ユーザーデータ側で育てる（配布テンプレートは読み取り専用） `[D6]`。

```text
%APPDATA%\Tusk_ToxicLove\characters\<char_id>\
├── focus_cache\
│   ├── landmine.md
│   ├── current_focus.md
│   ├── state.json
│   ├── associative_routes.json
│   ├── clipboard.md              # 「これ覚えて」のピン留め（ToxicPipes）。蒸留で移して空に
│   └── sessions\                 # 第1層：手元メモ＝全メモ（ルームごと） [D1]
│       ├── dm.md                 # 個チャ
│       └── room_<room_id>.md     # 各グループ
└── long_term_memory\
    ├── people\<呼称>\diary_log.md   # 第3層：日記はここに統一 [D2]
    ├── people\<呼称>\profile.md
    └── projects\…
```

* 既存の `focus_cache/session_scratchpad.md` は `sessions/dm.md` に移す。
* 個チャとグループの手元メモは分ける `[D1]`。同じキャラでも混ざらない。
* ファイル名はルームIDから決める：個チャ（`dm:<キャラID>`）は `dm.md`、グループは `room_<room_id>.md`（`:` などは `_` に）。
* 記憶の読み書きは ToxicPipes の4本（全メモ・クリップボード・read_memory・しおり）で行う。詳しくは `docs/TOXICPIPES_SPEC.md`。

## 2. 層ごとの読み書き

| 層 | ファイル | 読む | 書く |
| :--- | :--- | :--- | :--- |
| 第1層（短期） | `sessions/<room_key>.md` | セッション開始時（末尾3000字。それより前は `read_memory`） | **毎ターン**、受け取った発言と自分の発言を全文で機械追記（全メモ）。500行か64KBを超えたら蒸留する。蒸留できなければ `sessions/archive/<room_key>/` へ退避する |
| 第2層（中期） | `current_focus.md` / `landmine.md` / `state.json` / `clipboard.md` | セッション開始時（クリップボードは新しい8件） | `state.json` は毎ターン。`clipboard.md` は `remember`。`current_focus.md` は蒸留時だけ |
| 第3層（長期） | `diary_log.md` ほか | しおりで場所を出し、キャラが `read_memory` で読む | 蒸留時だけ |

* ARCHITECTURE.md の図には「蒸留 → 第2層」の矢印を足す `[D3]`（蒸留 Step 3 で `current_focus.md` を更新するため）。

## 3. 蒸留

### 3.1 いつ動くか `[D4]`

1. キャラの `sleep_words`（例：「おやすみ」）をユーザーが言った時。
2. 最後の蒸留から `distill.idle_hours`（既定24時間）経った時。カーネルのタイマーが起動時と1時間ごとに確認する。
3. セッションの文脈が上限の7割を超えた時（セッションを作り直す前に）。
4. 手動（GUI のボタン、`ttl distill`、キャラ自身の `distill` Tool）。

蒸留はオンデマンドモジュールで、呼ばれた時だけ読み込む `[A4]`。作業モデル（`model_work`）を使う。

### 3.2 手順

`characters/nanakiba_iroha/focus_cache/distillation_rule.md` の5ステップをそのまま使い、ルーム単位で回す。

1. 対象ルームの手元メモの未蒸留分を、日付付きで `people/<対象者>/diary_log.md` へ追記。
2. 感情が大きく動いた場面に `[EMO: …]` タグを付ける。
3. `current_focus.md` を更新。クリップボードの項目は取りこぼさずに移す。
4. `state.json` の `last_chat_time` を更新、`boredom` / `curiosity_wait` を 0 に。
5. 手元メモを初期テンプレートへ戻す（生ログは `sessions/archive/<room_key>/` に `status: distilled` で残す。`distill.keep_raw` が false なら捨てる）。移したクリップボードも空にする。
   **v2.1**：戻す前に、③の最後の3往復（`distill.keep_recent_turns`、既定 3）を日時つき（`[YYYY-MM-DD HH:MM]`）で `## 直前の生会話（蒸留しても残る）` へ移す。日記にはもう入っているので次の蒸留には入れない。会話履歴がまだ無い再開（再起動・別の端末・蒸留の直後）の時だけ、①②と一緒に文脈へ入れて、一言目から直前の声色と経過時間をつなぐ。

退避したまま蒸留していない分（`status: pending`）があれば、Step 1 の前に古い順に1本ずつ同じ手順で蒸留する。
6. **（追加）** そのルームの表面ログを切る `[E3]`（`05_surface_log.md`）。
7. **（追加）** 裏の git が ON なら commit。そのキャラ（グループの部屋ならそのグループも）に同期先があれば送る（§4.2）。

途中で失敗したら `F620-F639` で止め、手元メモは消さない（Step 5 より前で止まれば再実行できる）。

## 4. 裏の git と同期 `[D5]`

### 4.1 裏の git（キャラごと、ON/OFF）

* `character.json` の `memory_git`（既定 `true`）で、キャラごとに ON/OFF。キャラ一覧の枝アイコン、CUI は `ttl memory git <キャラ> on|off`、API は `character.memory_git`。
* ON のキャラは `characters/<id>/` がそれぞれ git リポジトリになる。`.gitignore` で手元メモ（`focus_cache/sessions/`）は入れない。
* commit するのは：蒸留の後（Step 7）、時計の見回り（`memory.git_interval_sec`、既定 600 秒。話し中は待つ。`state.json` だけの変化は待つ）、同期の前。
* OFF のキャラは git を一切触らない。OFF にしても `.git` は消さないので、ON に戻せば履歴の続きから。
* git が入っていない PC では `M629` を1回出して、git 無しで続ける。

### 4.2 同期先（キャラごと・グループごと）

TTL 全体で1つの送り先は持たない。**キャラごと・グループごとに** 送り先を決める（決めなければ手元だけ）。
設定はユーザーデータの `memory_sync.json`（`tools/memory_sync` と同じファイル・同じ書き方。リポ名やフォルダはリポジトリに書かない）。中身は `backend/ttl/memtargets.py`。

| 種類 | 送り先 | 置き方 |
| :--- | :--- | :--- |
| `github` | 非公開リポ（`owner/リポ`、ブランチ既定 `main`） | キャラはリポの直下（キャラの家のリポ。例：たすこ → Nanakiba-Tasko）。グループは `ttl_rooms/<room_id>/`。`gh` のログインで API を叩く。clone しない・リポの他のファイルは触らない。1回の同期は1コミット |
| `drive` | フォルダ（Google ドライブのパソコン版の同期フォルダなど） | キャラは `<フォルダ>/<キャラID>/`、グループは `<フォルダ>/ttl_rooms/<room_id>/` |
| `gdrive`（`folder_id`） | URL で指定した Google ドライブのフォルダ。Drive の API で直に読み書き（パソコン版は要らない）。`token.json` は 送り先の `token_path` → `TTL_GDRIVE_TOKEN` → `TTL_GDRIVE_CREDENTIALS_DIR/token.json` → `~/.ttl_gateway/google/token.json` | `drive` と同じ並び（キャラは `<キャラID>/`、グループは `ttl_rooms/<room_id>/`）。下のフォルダは書く時に作る |
| `gdrive`（`mappings`） | Google の API で Docs と対応づける形 | token.json がある時は本体（`gdrive_native`）、無ければ外部ツール（`tools/memory_sync`、`M632`） |

* 送る物：キャラは `long_term_memory/` と `focus_cache` の決まったファイル（`include_prefixes` / `include_files` で変えられる）。手元メモは送らない。グループは部屋の設定（`room.json`）と会話（`history.jsonl`）。
* 消さない。片方にしか無いファイルは向こうへ足す。
* 前回そろえた版の印（`runtime/memory_sync_base.json`、端末ごと・送り先ごと）と比べて、**片方だけ変わっていればその側を採る**（短く書き直した・行を消した、も届く）。
* 両方で変わっていた時（と、印がまだ無くて中身が違う時）だけ合わせて、ぶつかり画面（§4.4）に載せる：`diary_log*.md` は見出しごとの和集合、`state.json` は新しい方＋累積の印、`*.jsonl` は id ごとの和集合、ほかの `*.json` はキーの和集合（ぶつかったキーは手元）、ほかは長い方（同じ長さで違えば手元を送る、`M632`）。手元を書き換える前に `.sync_backups/<日時>/` へ控え。
* いつ合わせるか：送り先を決めた時、蒸留のあと（そのキャラと、グループならそのグループ）、手動（左バーの同期ボタン・設定・`ttl memory sync`）。
* 取り込み：起動時（同期先のあるキャラとグループ全部）、キャラの文脈を組む前、時計の見回り（話し中でない時）。キャラごとに `memory.pull_interval_sec`（既定 600 秒、0 で止める）に1回まで。文脈を組む前は `memory.pull_wait_sec`（既定 5 秒）だけ待ち、間に合わなければ会話を先に進めて裏で続ける（`M633`）。取り込んだら、そのキャラの動いていない部屋の文脈を組み直す。
* 公開リポと配布物のリポ（`Tusk_ToxicLove`）には繋がない（`F623`）。送れなかったら `F622`（手元の記憶はそのまま）。
* 指定は URL を貼る：`https://github.com/<owner>/<リポ>[/tree/<ブランチ>]`、`https://drive.google.com/drive/folders/<ID>`（Drive パソコン版のフォルダのパスも可）。読めない URL は `F623 bad_url`。
* 紐づける前に確認：`memory.target_check`（届くか・公開リポでないか・向こうに今ある記憶の件数・付け替えなら今の先、保存しない）→ 確認ダイアログ（誰の → どこへ、キャンセル／紐づける）→ `memory.target` で保存して1回合わせる。外す時も同じダイアログ。
* 画面：設定の同期タブにキャラとグループが並び、札を押すと URL 欄。キャラの設定・グループの設定にも同じ札。CUI は `ttl memory target <キャラ | room:<ID>> <URL> [-y]`（確認は y/N）、または `github <owner/リポ> | drive <フォルダ> | none`。
* 前の版の TTL 全体の送り先（`memory.remote`）は使わない。候補に出るだけ。

### 4.3 ぶつかった時の合流

別の PC で育った記憶とぶつかっても止めない。git の履歴（共通の祖先）を使って合わせ、`M628` に合わせたファイルを残す。

| ファイル | 合わせ方 |
| :--- | :--- |
| `*.md` / `*.txt` / `*.jsonl` | git の union（両方の行を残す）。日記は追記なので両方の日が残る |
| `*.json` | キーごとの3方向マージ。片方だけ変えたキーはその値、両方変えたキーは `last_updated_iso` が新しい方。`id` などの付いた配列は要素ごと |
| 片方で消して片方で変えた | 残っている方 |
| 文字でないファイル | 手元 |

* 別の PC で別々に履歴を始めていた（共通の祖先が無い）時は union を切って、同じ行を2回入れないように合わせる。
* 合流そのものが始まらない壊れ方（ネットワーク、権限など）だけ `F622`。手元の記憶はそのまま。

### 4.4 ぶつかりを画面で直す

自動の合流は止めないまま、両方の端末で変わっていたファイルは「ぶつかり」として `.git/ttl-conflicts.json` に残す（端末ごと。履歴にも同期にも乗らない）。同期先との合わせ（§4.2）で両方変わっていた分も同じ記録へ入る（裏の git が OFF のキャラはキャラフォルダ直下の `.sync_conflicts.json`）。この記録は共通の祖先の中身を持たないので `base` は選べない。

* 1ファイル1件。手元・向こう・共通の祖先・合流した中身を持つ。直す前にまたぶつかったら新しい方で置き換える（手元 = その合流の直前の手元）。
* 画面（左バーの枝アイコン、数つき）で差分を見て、**手元／向こう／合流のまま／手で直す** を選ぶ。選んだ中身で書いて `memory(fix)` で commit し、記録から消す。そのキャラに同期先があればそのまま送る。
* 文字でないファイルと 400KB を超えるファイルは記録しない（手元のまま）。

## 5. 状態値 `[F4]`

* `state.json` の数値（`boredom`、`affection`、`anxiety` など）と `VoiceEmotion4`（`joy` / `anger` / `sorrow` / `fun`）は **すべて 0〜1**。加減した結果も 0〜1 に収める。
* 旧仕様の「`sorrow` は上限 0.10」は Antigravity の制限回避のための名残なので廃止する。キャラ側の各ルールファイルからも順次外す。

### 5.1 `<turn_meta>` のハイブリッド状態エンジン（v4.1）

`<turn_meta>` が ON のキャラ（character.json の `turn_meta.enabled`。書かなければ `focus_cache/state_simulation_rule.md` があるキャラ）は、時計と重力・安全弁をカーネル、感情の向きをモデルが持つ。

* **会話の前**：ユーザーの入力で退屈・待ちを戻す前の state から、前回の会話からの経過時間で `boredom` / `curiosity_wait` / `anxiety`（放置不安）を上げた実効ステートを作り、経過時間・`tone_anchor` と一緒に発言の直前へ添える。
* **会話の後**：`affection += delta（±0.05、好感度の段階が ON のキャラか、段階を持たず `turn_meta.affection_delta: true` のキャラ＝たすこ。♡ を明示的に OFF にしたキャラは動かさない）`、`combat_focus = ×0.85 + 0.075 + delta（±0.50）`、`anxiety = ×0.80 + delta（±0.50）`、`boredom = ×0.25 + delta（−0.50〜+0.30）`、`voice_emotion = voice`、`tone_anchor.tone = tone_note`。数でない・NaN・無限大の値は捨てる。
* **スコープ**：個チャで呼び方が決まった（`private_mode_unlocked`）時だけ `PRIVATE_CORE`。それ以外は `PUBLIC_SAFE`：`anger >= 0.70` なら `fun >= 0.50`（`turn_meta.public_rage_fun_min`）、private 専用モード（既定 `toxic_jealous` / `rebel_care` / `deep_resonance` / `raw_spillover`）は `turn_meta.public_fallback_mode` へ。`sorrow` の上限は PUBLIC_SAFE でも付けない（§5、2026-11-27 文豪の決定）。
* **好感度の段階**：段階の基本モードは段階が決める（Lv.1 で沼のモードは選べない）。
* **T13**：`PRIVATE_CORE` で `t13: true` か `mode: raw_spillover` のターンは、言葉（本心ではない）を②本音ログへ刻む。

## 6. Stage A → B の切替 `[F5]`

1. 毎ターン、対話モデルの応答と一緒に「ユーザーが呼び方を指定したか」を構造化出力で返させる（`{"nickname": "…" | null}`）。
2. 値が返ったら、キャラに「〇〇って呼んでいい？」と1回確認させる。
3. ユーザーが肯定したら、コード側で `state.json` の `private_mode_unlocked = true`、`active_target_person = "<呼称>"`、`affection += 0.15`（0〜1 に収める）にして、`people/<呼称>/` を作る。

状態の書き換えはモデルに任せず、必ずカーネルのコードで行う。
