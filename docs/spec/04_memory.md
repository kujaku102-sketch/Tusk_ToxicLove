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

退避したまま蒸留していない分（`status: pending`）があれば、Step 1 の前に古い順に1本ずつ同じ手順で蒸留する。
6. **（追加）** そのルームの表面ログを切る `[E3]`（`05_surface_log.md`）。
7. **（追加）** 裏の git が ON なら commit、`memory.sync = github` なら push（§4）。

途中で失敗したら `F220-F239` で止め、手元メモは消さない（Step 5 より前で止まれば再実行できる）。

## 4. 裏の git と同期 `[D5]`

### 4.1 裏の git（キャラごと、ON/OFF）

* `character.json` の `memory_git`（既定 `true`）で、キャラごとに ON/OFF。キャラ一覧の枝アイコン、CUI は `ttl memory git <キャラ> on|off`、API は `character.memory_git`。
* ON のキャラは `characters/<id>/` がそれぞれ git リポジトリになる。`.gitignore` で手元メモ（`focus_cache/sessions/`）は入れない。
* commit するのは：蒸留の後（Step 7）、時計の見回り（`memory.git_interval_sec`、既定 600 秒。話し中は待つ。`state.json` だけの変化は待つ）、同期の前。
* OFF のキャラは git を一切触らない。OFF にしても `.git` は消さないので、ON に戻せば履歴の続きから。
* git が入っていない PC では `M229` を1回出して、git 無しで続ける。

### 4.2 同期

| 設定 | 動き |
| :--- | :--- |
| `local`（既定） | 送らない。裏の git はキャラごとの設定どおり手元で回る |
| `github` | 裏の git が ON のキャラを **ユーザー個人の非公開リポジトリ** へ送る。1つのリポに、キャラごとのブランチ（ブランチ名 = キャラID） |

* 設定画面に「GitHub に記憶の保管庫を作る」導線を置く。CUI では `ttl memory init --remote <非公開リポのURL>`（`gh` があれば `--create <名前>` でリポも作る）。push 先は `memory.remote`。
* 同期は commit → fetch → 合流 → push。push の間に別の PC が先に送っていたら、もう1回合流してから送る。
* 公開リポジトリと分かった時と、配布物のリポジトリ（`Tusk_ToxicLove`）には繋がない（`F223`）。
* キャラ定義の配布物（このリポジトリ）と、育った記憶の保管庫は **必ず別リポジトリ**。Stage B で作られる `people/<呼称>/` は個人の日記なので、公開リポジトリへは絶対に入れない。
* 前の版の `characters/.git`（全キャラで1つ）は使わない。push 先だけ引き継いで、フォルダは触らない（`ttl memory status` に出る）。

### 4.3 ぶつかった時の合流

別の PC で育った記憶とぶつかっても止めない。git の履歴（共通の祖先）を使って合わせ、`M228` に合わせたファイルを残す。

| ファイル | 合わせ方 |
| :--- | :--- |
| `*.md` / `*.txt` / `*.jsonl` | git の union（両方の行を残す）。日記は追記なので両方の日が残る |
| `*.json` | キーごとの3方向マージ。片方だけ変えたキーはその値、両方変えたキーは `last_updated_iso` が新しい方。`id` などの付いた配列は要素ごと |
| 片方で消して片方で変えた | 残っている方 |
| 文字でないファイル | 手元 |

* 別の PC で別々に履歴を始めていた（共通の祖先が無い）時は union を切って、同じ行を2回入れないように合わせる。
* 合流そのものが始まらない壊れ方（ネットワーク、権限など）だけ `F222`。手元の記憶はそのまま。

### 4.4 ぶつかりを画面で直す

自動の合流は止めないまま、両方の端末で変わっていたファイルは「ぶつかり」として `.git/ttl-conflicts.json` に残す（端末ごと。履歴にも同期にも乗らない）。

* 1ファイル1件。手元・向こう・共通の祖先・合流した中身を持つ。直す前にまたぶつかったら新しい方で置き換える（手元 = その合流の直前の手元）。
* 画面（左バーの枝アイコン、数つき）で差分を見て、**手元／向こう／合流のまま／手で直す** を選ぶ。選んだ中身で書いて `memory(fix)` で commit し、記録から消す。`memory.sync = github` ならそのまま送る。
* 文字でないファイルと 400KB を超えるファイルは記録しない（手元のまま）。

## 5. 状態値 `[F4]`

* `state.json` の数値（`boredom`、`affection`、`anxiety` など）と `VoiceEmotion4`（`joy` / `anger` / `sorrow` / `fun`）は **すべて 0〜1**。加減した結果も 0〜1 に収める。
* 旧仕様の「`sorrow` は上限 0.10」は Antigravity の制限回避のための名残なので廃止する。キャラ側の各ルールファイルからも順次外す。

## 6. Stage A → B の切替 `[F5]`

1. 毎ターン、対話モデルの応答と一緒に「ユーザーが呼び方を指定したか」を構造化出力で返させる（`{"nickname": "…" | null}`）。
2. 値が返ったら、キャラに「〇〇って呼んでいい？」と1回確認させる。
3. ユーザーが肯定したら、コード側で `state.json` の `private_mode_unlocked = true`、`active_target_person = "<呼称>"`、`affection += 0.15`（0〜1 に収める）にして、`people/<呼称>/` を作る。

状態の書き換えはモデルに任せず、必ずカーネルのコードで行う。
