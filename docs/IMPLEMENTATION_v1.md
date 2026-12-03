# v1.0 実装メモ（ttl-core ＋ Headless CUI）

`docs/spec/` の v0.2 仕様のうち、v1.0（たたき台の範囲）で実装したものと、仕様からの読み替え・積み残しをまとめる。GUI（Tauri）は v1.1 以降で、それまでは仮 GUI（`gui/mock/`）を使う。

## 範囲

| 段 | 中身 | 実装 |
| :--- | :--- | :--- |
| 1 | ttl-core と CUI、いろはと個チャ（gemini アダプタ） | `kernel.py` / `cli.py` / `server.py` / `adapters/gemini.py` |
| 2 | グループ1部屋：全員応答・指名応答・A2A 上限、Claude キャラ1人 | `kernel.py`（ルーター）/ `adapters/anthropic.py` / `characters/claude/` |
| 3 | 表面ログ：整形・20文字分割・感情 | `surface.py` |
| 4 | 蒸留（おやすみ・24時間・文脈7割・手動）とローカル保存 | `distill.py` / `memory.py` |
| 5 | ワークスペースと Tools（確定6個＋採用4個） | `tools.py` / `paths.py` |

## ファイル

```text
backend/ttl/
├── kernel.py        常駐カーネル（ルーター・セッション管理・表面ログ書き出し・モジュール呼び出し）
├── kernel_mods/     カーネルの役割ごとのモジュール（Kernel に混ぜて使う）
│   ├── rooms.py     ルームの設定・ワークスペース
│   ├── chars.py     キャラの一覧と設定（モデル・既定の場所・好感度）
│   ├── attach.py    発言の添付（画像・声・ファイル・選択範囲・コンソール・検索結果）
│   ├── speak.py     キャラ1人の1回の発言（文脈 → 送信 → ツール → 書き残し）
│   ├── mem_sync.py  記憶の裏の git と同期先
│   └── auto.py      自分から動くもの（Heartbeat・リマインダー・蒸留・トークンの上限）
├── server.py        127.0.0.1 の WebSocket(/ws) + REST
├── guard.py         /ws と REST の門番（Host・Origin を見て別のサイトを断る、M661）
├── cli.py           ttl コマンド（Headless CUI）
├── surface.py       表面ログ（①整形 ②20文字分割 ③感情 ④JSONL書き出し）
├── rooms.py         ルーム定義と表示用の会話履歴
├── characters.py    キャラ定義の読み込み・検証・テンプレートからのコピー・雛形作成
├── memory.py        3層記憶の読み書き（手元メモ・状態値・フォーカス・日記）
├── context.py       初期文脈の組み立て
├── toxic_pipes/     記憶パイプ（全メモ・クリップボード・read_memory・しおり、docs/TOXICPIPES_SPEC.md）
├── distill.py       蒸留（オンデマンド）
├── tools.py         Tools（ワークスペースの中だけ）
├── errors.py        Tusk_core 準拠のエラーコードとマーカー
├── settings.py      settings.json
├── keys.py          API キーの保存と読み込み（ttl setup）
├── memgit.py        キャラごとの記憶の裏の git と、ぶつかりの合流
├── memsync.py       記憶の GitHub 同期（ttl memory、v1.1。キャラごとのブランチ）
├── web.py           web_search / web_fetch の中身（v1.1）
├── reminders.py     set_reminder の置き場と時刻の読み取り（v1.1）
├── os_notify.py     リマインダーを OS の通知で出す（Windows はタスク スケジューラに予約）
├── setup_gui.py     ttl setup：アプリの設定（キー）を開く
├── paths.py         ワークスペース・ユーザーデータ・配布物の置き場
└── adapters/        gemini / anthropic / mock（テスト用）
```

## 仕様からの読み替え

* **モデルID**：対話「3.5 Flash-lite」は `gemini-3.5-flash-lite`、実作業「4-hydrogen」は `gemini-4-hydrogen` で確定（2026-11-18、文豪確認済み）。キャラごとの変更は `character.json` で。Claude キャラは `claude-opus-5-5`（対話は effort=low、作業は effort=high）。
* **セッションと履歴**：アダプタには履歴を渡さず、「直近の会話」を初期文脈に入れ、以後はそのキャラがまだ受け取っていない発言をまとめて入力にする。グループでは前の人の発言が `名前: 本文` の形で次の人の入力に入る。
* **ツールの出し分け**：作業モデル（と auto 部屋）は全 Tools。対話モデルは `read_artifact` / `list_files` / `search_files` / `open_in_artifact` / `remember` / `read_memory` / `distill` だけ。
* **auto 部屋の作業モデル引き継ぎ**（02 §3.3 の3）：生成中のセッションをまたいでモデルを替えるのは各社で難しいので、`write_artifact` / `edit_artifact` / `run_cmd` を呼んだ次の発言から、その部屋は作業モデルになる。蒸留したら対話モデルに戻る。
* **感情**：`[EMO: タグ]` で補正、`[MODE: モード名]` で `state.json` の `current_mode` をコード側で書き換える。モード別ベース値は各キャラの `character.json` の `emotion_modes`（いろはは `state_simulation_rule.md` §2 の表）。
* **表面ログを切る**：ログは全ルームで1本なので、蒸留のたびにファイル全体を切る。
* **24時間蒸留**：`state.json` に `last_distill_time` を足した。一度も蒸留していない時は手元メモができた時刻から数える。
* **API キーの窓**（`ttl setup` / `setup_api_keys.bat`）：環境変数だけで渡す方針 [A8] はそのままで、設定の手間を肩代わりする。Windows はユーザー環境変数（HKCU\Environment、setx と同じ場所）に書き、開いているターミナルにも効くよう起動時に読み直す。macOS/Linux はユーザーデータの `keys.env`（権限600）。既に環境変数があればそちらが優先。settings.json には書かない。入れる場所はアプリの設定のキー欄（`keys.set`）。`ttl setup` は (1) 画面が開いていれば `gui.open` でそこに設定のキーを開かせ（本番の画面は接続の最初に `gui.hello` を送るので、開いているかが分かる）、(2) 無ければデスクトップアプリを `--settings keys` で立て（探し順は `TTL_DESKTOP` → `ttl-core.exe` の隣（ランチャーが `TTL_CORE_EXE` を渡す）→ PATH の `tusk-toxiclove` → `src-tauri/target`）、(3) 画面が無い・アプリが無い時はターミナルで聞く（`--cli` なら最初から）。ブラウザで本番の画面を開く時は `/gui/?settings=keys` でも開く。ttl-core.exe の Job は、自分から抜けると言った子（このアプリ）だけ抜けられるようにした。前の tkinter の窓はやめた（2026-11-27）。
* **割り込み**：生成中に同じルームへ発言が来たら止める。止めた発言は `interrupted: true` で履歴に残り、次の入力に「（途中で止まった）」付きで入る。

## v1.1 で足したもの（v1.0 の積み残し）

* **呼び方の切替（Stage A → B、04 §6）**：仕様の「構造化出力で呼び方を返させる」は、各社で同じ形にしやすいツールで読み替えた。個チャで、まだ解禁していないキャラにだけ `propose_nickname`（候補を出す）と `confirm_nickname`（ユーザーの答え）を見せる。キャラは候補を出して1回確認し、ユーザーが OK したらカーネルのコードが `private_mode_unlocked = true`、`active_target_person`、`affection += 0.15`（0〜1に収める）を書き換え、`people/<呼称>/profile.md` を作る。解禁したらセッションを作り直して、Stage B の状態で初期文脈を組み直す。グループでは出さない。
* **`run_cmd` の実行前確認（`tools.run_cmd.policy = ask`）**：allowlist に当たるコマンドはそのまま実行し、ほかはカーネルが `approval.request` イベントを出して答えを待つ。CUI は「実行していい？ [y/N]」と聞き、y 以外は断る。API のクライアントは `approval.respond`（`request_id`, `approved`）で答える。`tools.run_cmd.ask_timeout_sec`（既定300秒）返事がなければ断った扱い（M180）。

## v1.1-2 で足したもの（CUI で先に作れる分）

* **記憶の GitHub 同期の初期設定（`ttl memory init`）**：`characters/` を git にして `.gitignore`（手元メモは入れない）を置き、push 先を繋ぐ。`--remote <URL>` は先に GitHub で Private のリポを作っておく形、`--create <名前>` は `gh` コマンドがあれば非公開リポを作って push までやる。キーなしで api.github.com を引いて、公開リポなら繋がない。配布物のリポ（`Tusk_ToxicLove`）も断る。確かめられない時（オフラインなど）は注意だけ出して進む。成功したら `memory.sync = github`。`ttl memory sync`（手動）／`status`／`off` もある。蒸留の Step 7 は `pull --rebase` してから push するようにした（別の PC で育った記憶を先に取り込む）。
* **キャラ追加**：`ttl char new <id>` は足りない所（表示名・アダプタ・対話/作業モデル・別名・一人称・ユーザーの呼び方）をターミナルで聞いて、作ったら有効化まで。`-y` で聞かずに既定値、`--no-enable` で作るだけ。前は雛形に対話/作業モデルが入っていなくて動かなかったので、アダプタごとの既定値を入れた（gemini はいろはと同じ、anthropic は claude-opus-5-5）。`ttl char add <フォルダ>` は育成キットなどで作ったキャラフォルダをコピーして取り込む（元は触らない、旧レイアウトも直す）。API は `character.create` の引数を増やし、`character.import` を足した。
* **`web_search` / `web_fetch`**：検索は各社の検索付きモデルに頼む形。`tools.web.search = auto` なら Gemini のキーがあれば Google 検索、無ければ Claude の web_search（`web_search_20260209`）。まとめと出典 URL をキャラに返す。`web_fetch` は http(s) だけ、ローカル・社内向けのアドレス（127.0.0.1 のカーネル自身の API を含む）は読まない（M700、リダイレクト先も確かめる）。HTML は本文のテキストにして `tools.web.fetch_max_chars`（既定2万字）で切る。`tools.web.enabled = false` で両方消える。
* **`view_image`**：ワークスペース内の png / jpg / gif / webp（5MB まで）。Claude はツール結果の中に画像を入れ、Gemini は関数の答えの後ろに画像を付けて渡す。
* **`set_reminder`**：`at` は「30分後」「+2h」「1時間半後」「21:00」「明日 8:00」「明日 午後3時半」「2026-11-20 09:30」を読む（PC の時刻）。ユーザーデータの `reminders.json` に貯めて、カーネルが動いている間（`ttl serve` か `ttl chat`）に20秒ごとに見回り、時刻が来たらそのキャラがそのルームで話しかける。止まっていた間に過ぎた分は次の起動で「遅れた」と言って話す（M720）。`ttl reminder list | cancel <id>`、API は `reminder.list` / `reminder.cancel`、イベントは `reminder.fired`。
* **OS の通知**（`reminders.os_notify`、既定 ON）：頼まれた時に OS のスケジューラへ1件ずつ予約するので、TTL を閉じていても時刻に通知が出る。常駐方式にしなかったのは、自動起動の登録が要らず、再起動後や TTL を一度も開いていなくても OS が起こしてくれるから。
  * Windows：`schtasks /Create /XML` で1回きりのタスク `TuskToxicLove-reminder-<id>`（管理者不要）。時刻に `pythonw` が `runtime/reminder_notify.pyw` を起こしてトーストを出す（黒い窓は出ない）。スリープ・電源オフで逃した分は戻った時にすぐ出す（7日まで）。終わったタスクは Windows が消す。トーストは押すまで残り、再通知／閉じるのボタンつき。差出人名のために HKCU に AppUserModelId を書く。
  * Linux：`systemd-run --user` のタイマー → `notify-send`。macOS：予約はせず、TTL が動いている間だけ `osascript`。
  * 予約から呼ばれる処理は通知を出すだけ（カーネルも LLM も立てない）。出したら `runtime/reminders_notified/<id>` に印を置き、次に TTL を開いた時にキャラがチャットで遅れて話しかける（M720）。TTL が動いている時は、カーネルが先に拾えば予約を外して自分で通知を出す（重ねない）。
  * 取り消し（`ttl reminder cancel`・`reminder.cancel`）で予約も外す。この機能の前に頼んだ分は、次にカーネルを起動した時に予約し直す。`ttl reminder list` の `OS` 列が予約済みの印。`ttl reminder test` で通知を今1回出せる。
  * 予約できない時は M721（その分は TTL が動いている間だけ）、通知を出せない時は M722。
* 対話モデルにも全部のツールを出す（2026-11-19 後半から。違いはモデルの強さだけ）。

## Agent ループの切替（2026-11-19、たすこの追加設計メモ §1）

* `/work` は雑談部屋・個チャ・グループでも、その発言だけ作業モデル＋全ツール。
* 対話モデルのツールから web を外した（書き込み・コマンドは元から無い）。リマインダー・蒸留・呼び方・添付を読む read 系は残す。
* ツールの往復に上限（`agent.max_steps.chat` 3 / `.work` 24）。前は上限に着くと最後のツール結果への返事を読まずに抜けて、返事が消えていた。今は上限後の呼び出しに「上限」と返して言葉で答えさせる（2回まで、M682）。
* `policy = ask` の時、読むだけのコマンドは聞かずに通す（`tools.run_cmd.read_only_auto`）。危ないコマンドの一覧で弾くのではなく、通していいものを決め打ちにしている（`;` `&&` `|` `>` `$()` などが入ったら聞く）。
* ■（cancel）で run_cmd のコマンド自体も止める。前は待つのをやめるだけで、子プロセスは最後まで動いていた。POSIX はプロセスグループごと、Windows は `taskkill /T`。

* **見直し（2026-11-19 後半、文豪）**：雑談と作業の違いはモデルの強さだけにした。対話モデルにも作業と同じツール（書き込み・コマンド・git・web・アーティファクト）を渡し、往復の上限もどちらも 24。雑談の初期文脈には「ツールは頼まれた時や必要な時だけ使う」と一言入れる。auto 部屋で書き込み・コマンドを使ったら作業モデルへ引き継ぐ動きはそのまま。確認ダイアログと ■ も変わらない。
* **画像生成（`generate_image`）**：会話モデル（雑談でも作業でも、Gemini でも Claude でも）とは別に、Gemini の画像専用モデル（`tools.image.model`、既定 `gemini-3.1-flash-image`）をツールから呼ぶ。ワークスペースに保存して右の画面に開き、描いた画像はキャラにも返す。`source` に画像を渡すと描き直し。「〜描いて」「画像生成して」のような頼みは、対話モデルが口だけで断らないよう `generate_image` を必ず呼ばせる。GEMINI_API_KEY が無い・描けない時は M702。`tools.image.enabled = false` で消える。

## ToxicPipes（記憶パイプ）

main に入った ToxicPipes（`backend/ttl/toxic_pipes/`）をカーネルにつなぎ、前からあった仕組みと置き換えた。

* 手元メモ → **全メモ**（AutoLogPipe）。受け取った発言と自分の発言を、要約せずに毎ターン追記する。置き場とファイル名（`dm.md` / `room_<id>.md`）と見出しは前と同じなので、蒸留はそのまま読める。初期文脈には末尾3000字だけ入れる。500行か64KBを超えたらそのターンの後に蒸留する。
* `remember` → **クリップボード**（`focus_cache/clipboard.md`）。タグと優先度つき、1セッション20件・1件250字まで。初期文脈に新しい8件。蒸留で current_focus か日記へ移して空にする。
* 連想ルーティング（ファイル丸ごと最大2本）→ **しおり＋`read_memory`**。発言の前に場所だけ最大3件添え、中身はキャラが `read_memory` で読む。
* グループと解禁前の個チャでは `PRIVATE_CORE` をしおりにも `read_memory` にも出さない（前のルーティングと同じ線）。
* しおりは辞書（`associative_routes.json` のキーワード・別名）で当たらなかった分を、記憶 Markdown の全文検索（標準 `sqlite3` の FTS5、日本語は 2 文字切り）で埋める。辞書に載っていない記憶も行番号つきで出る。まだ枠が残っていれば、埋め込みの意味検索で「言い方は違うけど同じ話」（「甘いもの好き？」→ 好きな食べ物の節）を拾う（`settings.memory.semantic`、既定は GEMINI_API_KEY があれば gemini-embedding-001）。試すのは `ttl hints <キャラ> "<発言>"`。詳細は TOXICPIPES_SPEC §4 Pipe 4。
* しおりが出ていて「〜覚えてる？」「〜だっけ」と聞かれた時は `read_memory` を必ず呼ばせる（`kernel_mods/speak.py` の `_force_tool`）。Flash-lite がしおりを見ずに作り話で答えるのを防ぐ。
* 設定 `context.route_file_max_chars` は使わなくなったので消した。

## 仮 GUI（`gui/mock/`）

本番 GUI（Tauri）は文豪の素材待ち。それまで使う画面として、モックGUI（momotalk-kai の見た目を流用した使い捨て）を土台に足した。詳しくは `gui/mock/README.md`。

* `ttl gui` でカーネルを立ててブラウザで `http://127.0.0.1:8765/gui/` を開く（もう動いていれば開くだけ）。
* 右画面にアーティファクト（Monaco 0.52.2）と表面ログ。Monaco は手元（`TTL_MONACO_DIR` か ユーザーデータの `vendor/monaco`）→ CDN → 素のテキスト欄の順で読む。
* 選択範囲メンション：範囲を選んで Ctrl+L でチップ、送ると `room.post` の `attachments` に `{kind: selection, path, start_line, end_line, language, text}`。
* Ctrl+S で保存（`workspace.write`）、`open_in_artifact` で開いて行を光らせる、`run_cmd` の実行前確認ダイアログ、＋でグループ作成（`room.create`）。
* カーネル側に足したのは `workspace.list` / `workspace.read` / `workspace.write`、`/gui/` と `/vendor/monaco/` の配信、`/api/gui/config`。

## 本番 GUI の殻（`src-tauri/` ＋ `src/`）

Tauri v2 の殻と、その中身の画面。素の HTML / CSS / JavaScript（ES モジュールにもしない）、ビルドなし、TypeScript なし。見た目は素材が届くまでの仮で、仮 GUI は土台にせず部品（Monaco の読み込み・吹き出しの組み立て・確認ダイアログ）だけ持ってきた。

* **殻（Rust）**：カーネルを `serve --attach` で立てる（もう動いていればそれにつなぐ）・ポートを画面に渡す（`core_port`）・自分で立てたカーネルを終了時に止める、だけ。接続が切れたら画面が聞き直し、落ちていれば立て直す（01 §2.2）。
* **画面**：左がルーム列（アイコンだけ。個チャは丸、グループは角丸、選択中は強調色の輪と左の線、生成中は呼吸、未読は数字）、中央がトーク、右がアーティファクト（ファイル一覧＋Monaco）と表面ログ。右は開け閉めと幅を覚える。
* **トーク画面**（09）：個チャはキャラの `talk_screen`、グループは `vanilla`。カーネルが `/api/talk_screens/<名前>.css` で配り、画面はルームを開くたびに差し替える。初期は `vanilla` と `iroha`（仮の配色）。
* **文字は少なく**：ラベルや説明文は置かず、アイコン・色・形で見せる（説明はマウスを乗せると出る）。言葉が要るのは確認ダイアログ（「コマンド実行する？」「(名前)のリクエスト」「場所: (パス)」「あと◯秒で自動キャンセル」＋逆進行バー）と、未保存の確認（「保存する？」）くらい。
* **Monaco**：ttl-core の手元（`/vendor/monaco/vs`）→ 同梱（`src/vendor/monaco/vs`、`python scripts/fetch_monaco.py` で置く。git には入れない）→ CDN → 素のテキスト欄。
* 未保存のまま別のファイルを開く・ウィンドウを閉じる時は「保存する？」（保存／保存しない／キャンセル）。`window.confirm` は WebView によって出ないので使わない。
* カーネル側に足したのは `serve --attach`、`gui.config`（ws）、`/api/talk_screens/{名前}`、トーク画面の配布物のコピー。`pick_port` は macOS/Linux で `SO_REUSEADDR` を付けて、落としたばかりのカーネルの TIME_WAIT でポートがずれないようにした。

動かし方：

```bash
pip install -e ".[dev]"                 # ttl が PATH に入る
cargo install tauri-cli --version "^2"  # 初回だけ
python scripts/fetch_monaco.py          # 任意（ネットなしでも Monaco を使う時）
cd src-tauri && cargo tauri dev         # 殻を起動（ttl-core も一緒に立つ）
```

* カーネルの起動コマンドを変える時は `TTL_CORE`（例: `TTL_CORE="python -m ttl"`）。
* ブラウザで試すだけなら `TTL_GUI=src ttl gui`（同じ画面をカーネルが `/gui/` で配る）。
* Linux で `cargo` から作る時は WebKitGTK の開発パッケージ（`libwebkit2gtk-4.1-dev` など）が要る。

## 計画書との突き合わせで足したもの（2026-11-19）

`docs/spec/` と見比べて、まだ無かったものを足した。

**カーネル**

* **部屋の設定をあとから変える**（03 §1.1）：`room.update` / `room.delete`。個チャは変えた所だけ `rooms/private/<char_id>.json`。初期文脈が変わる時はセッションを作り直す。
* **ワークスペース複数**（01 §4）：`settings.json` の `workspaces`、`workspace.add` / `remove` / `roots`。ルームの `workspace` がそのルームの Tools と画面のファイル一覧に効く。
* **表面ログの `room_change`**（05 §3）：画面が `room.focus` を送ると書く。
* **添付**（07 §2.1）：`file`（場所だけ）と `image`（ワークスペースの画像か貼り付け、各社のアダプタへ画像として）。
* **拡張機能**（06）：`extension.json` を確かめる。`/api/ext/event` は `sends_events` の宣言が要る。モジュール型（`on_raw_text` / `on_speech_chunk` / `on_room_change`）を読み込み、例外はその拡張だけ止める（M660）。
* **Gemini の文脈キャッシュ**（02 §4.2）：ペルソナ・地雷・フォーカスを `cachedContents` に。作れない時は M602 で今までどおり。クラウドのこの環境ではキャッシュの口がプロキシで 404 になるので、実際に載るかは家の PC で確かめる。
  * 効いてるかは `ttl cache`（`-f` で流しっぱなし、`--clear` で消す）。記録は `runtime/cache.jsonl`。キャッシュの作成・使い回し・作れなかった理由と、応答ごとの「入力のうちキャッシュから読んだトークン数」（`usage_metadata.cached_content_token_count`）が出る。TTL が作った `cachedContents` に載った応答は「明示」、Gemini が勝手に効かせた分は「暗黙」。Claude も同じ行に `cache_read_input_tokens` を出す。
* **🎤 の文字起こし**：`voice.transcribe`（Gemini、M730）。
* **トーク画面の保存**（09 §2）：`talk_screen.list` / `read` / `save`。
* `character.disable`、`keys.status` / `keys.set`（値は返さない）、`extension.list` / `set`。
* いろはの `state_simulation_rule.md` から「sorrow 上限 0.10」を外した（04 §5）。

**画面（`src/`）**

* ルーム設定（ヘッダーのつまみ）：名前・メンバー・部屋の種類・モデル・順番・掛け合い・トーク画面（色見本）・ワークスペース・削除（2回押し）。
* キャラ（左下の人）：使う／外すのスイッチ、新しいキャラ（名前・ID・G/C・一人称・呼び方・別名）、フォルダから取り込む。
* 設定（左下の歯車）：API キー・部屋の既定（順番・掛け合い・蒸留の時間・web・リマインダー）・コマンド実行（全部／聞く／allowlist）・ワークスペース・記憶の保管庫（作る／つなぐ／送る／ローカルに戻す）・拡張機能・トーク画面の編集。値は変えたらすぐ書く（保存ボタンは置かない）。
* 🎤：押して話す、もう一度押すと文字になって入力欄に入る（送るのは自分で）。声の大きさで丸が膨らむ。
* 画像を入力欄に貼る・落とすと添付、右のファイル一覧から落とすとファイルの添付。
* 右画面：画像はプレビュー（押すと等倍）、Markdown は目のボタンでプレビュー（HTML は通さず組み立てる。中の相対リンクで別のファイルを開く）。選択範囲の横に浮くピン（Ctrl+L と同じ）。
* ヘッダーのベル：そのルームのリマインダーの一覧と取り消し。
* アイコン：キャラ一覧・ルーム設定のアバターを押す（か画像を落とす）と絵を変えられる、× で頭文字に戻る。設定 > アイコンで画面の線画を1つずつ .svg に差し替え（× で戻す）。素材が届いたら、キャラフォルダに `icon.png`、ユーザーデータの `ui_icons/` に `<名前>.svg` を置くだけでも入る。
* フォルダごと取り込み：画面のどこに落としても、キャラ画面・設定（拡張・トーク画面・アイコン）のボタンで選んでも、中身を見てキャラ・拡張・トーク画面・アイコンに振り分ける（`bundle.import`、CUI は `ttl import`）。拡張は入れるだけで、有効にするのは自分。Tauri の殻は `dragDropEnabled: false` にして、画面がファイルの落とし込みを受け取れるようにした。

## Heartbeat（2026-11-19、たすこの追加設計メモ §2）

Nanakiba-Tasko の `scripts/common/tasko_heartbeat.py`（退屈度の確率ダイス＋連投 ping）を土台にして、TTL 向けに詰め直した。

* **時計は1本**：前はリマインダー（20秒）と蒸留チェック（1時間）を別々のタスクで回していた。`Kernel._clock_loop` にまとめて、20秒ごとにリマインダー、`distill.check_interval_sec` ごとに蒸留チェック、`heartbeat.tick_sec`（60秒）ごとに Heartbeat を配る。
* **判定はキャラごとのルールで、API は叩かない**：`heartbeat.evaluate()` は純粋な計算。character.json の `heartbeat`（`minutes_to_max`、`per_minutes`、`min_idle_min`、`min_gap_min`、`max_pings`、`anxiety_per_hour`、段階ごとの `directives`）を既定値に重ねて使う。無いキャラは既定値。ON/OFF と性格はキャラごと（下の「キャラごとの ON/OFF と性格」）。
* **鳴る時だけ LLM**：発火したら個チャへ `kind=heartbeat` の `[HEARTBEAT_PING]（ユーザーの発言ではない。<指示>）` を投げ、そのキャラに1回だけ話してもらう。部屋の設定どおり対話モデルで話す。
* **たすこ版から変えたところ**
  * 確率を Tick の長さで割り戻す（`1-(1-boredom)^(dt/10分)`）。たすこ版は「10分 Tick ごとに boredom% のダイス」なので、Tick を短くするとそのぶん多く鳴いていた。
  * 放置が `min_idle_min`（20分）未満なら鳴らない。前の ping から `min_gap_min`（15分）は空ける。`max_pings`（3回）連投したら、返事が来るまで黙る。
  * 指示のサンプル文を選んで渡すのはやめて、段階ごとの指示だけ渡す。言い回しはキャラの文脈に任せる。
  * 「おやすみ」の後も黙らない（文豪の決定）。
* **割り込み禁止と同時発火防止**：どこかの部屋で生成中、またはどの部屋でもユーザーが `recent_input_guard_sec`（3分）以内に打っていたら保留にする。1回の Tick で鳴るのは1人だけで、鳴った後 `global_cooldown_sec`（5分）は誰も鳴らさない。保留の間も boredom は高いまま残るので、ガードが外れたら鳴りやすい。
* **ping は入力にも記憶にも数えない**：退屈と連投のリセットは `post()` で `kind` が user / action の時だけやる（リマインダーと ping は数えない）。グループで話しかけてもリセットされる。ping の文は全メモに入れず、キャラの返事だけ残す。本番 GUI の履歴にも ping は出さない。
* いろはの `state_simulation_rule.md` に §4 を足した（コピーした時に落ちていた）。**既に入っている家PCのいろは**には、テンプレートの変更はコピーされない（既にあるキャラは触らない [D6]）。既定値でも鳴るけど、いろは用の指示を使いたい時は `characters/nanakiba_iroha/character.json` の `heartbeat` をユーザーデータ側にもコピーする。

## 溜まった全メモの退避（2026-11-19、TOXICPIPES_SPEC §4 Pipe 1 のローテーション）

* **閾値を超えたらまず蒸留、できなければ退避**：全メモ（`sessions/<room_key>.md`）が500行か64KBを超えたら、そのターンの後に蒸留する（前と同じ）。キーが無い・落ちている・返事が壊れているなどで蒸留できなかった時は、未蒸留分を `sessions/archive/<room_key>/<日時>-NN.md` に `status: pending` で移して手元メモを空に戻す（M626）。手元メモが膨らみ続けて、毎ターン蒸留し直すのを止めるため。
* **次の蒸留で古い順に拾う**：pending があれば、今の手元メモより先に1本ずつ蒸留して `status: distilled` にする。1本ずつなので、途中で失敗しても済んだ分は済んだまま（日記にも入ったまま）。クリップボードは最初に蒸留できた1本で昇格して空に戻す。放置24時間の蒸留チェックも pending だけのルームを拾う。
* **生ログは残す**：蒸留し終えた手元メモも捨てずに `status: distilled` で退避に残す（「言った・言われた」を消さない）。要らなければ `ttl config set distill.keep_raw false`。
* **会話はつながる**：退避した直後に作るセッションの初期文脈には、退避した最後の1本の末尾と、その場所が入る。前の話は `read_memory` で `focus_cache/sessions/archive/...` を読める。
* `sessions/` は記憶の同期（Git）に乗らない（端末ごとの短期記憶）ので、退避も同期しない。
* sleep_words や distill Tool で頼まれた蒸留は、失敗しても退避しない（閾値前なので手元メモは小さい）。

### 判定をたすこと同じ「感情値の確率ダイス」に（2026-11-19、文豪の指示）

* 10分に1回（`per_minutes`）、`Dice(1..100) <= max(boredom, anxiety≥0.30 ならその値) × 100` で発火。カーネルの Tick（60秒）が速くても、振るのは `state.json` の `last_roll_time` から `per_minutes` たった時だけ。前の「Tick の長さで割り戻す」計算はやめた。
* `anxiety` は放置1時間で +`anxiety_per_hour`（既定 0.15、上限 0.6）。0.70 以上は `panic_cling`、0.30 以上で夜（22〜6時）か静かな甘えの最中は `quiet_cling`、ほかは `tease_spook`。不安のモードが連投の段階より優先で、指示は `anxiety_directives`。キャラの `emotion_modes` にあるモードなら `current_mode` も切り替わり、表面ログの感情もそれに乗る（鳴かない時も寄せる）。
* 鳴いたら `boredom` −0.15（下限 0.3）。返事が来たら `anxiety` −0.30。まだ 0.30 以上なら一段やわらげたモード、下がりきったら Heartbeat の前のモードへ戻す。
* たすこ版と違うのは、連投の上限（`max_pings`、性格ごと）とセリフを指示だけにした所。`min_idle_min` / `min_gap_min` は普通では 0（たすこと同じ）、控えめ・静かだけ長め。

### 上限・最短の間隔は設定で（2026-11-19、文豪の指示）

* 役割分担：**Tick（時計）は TTL 本体（カーネル）が持つ**。Tick を受けた各キャラが、自分のルール（性格・数値）と自分の `state.json` の感情値で、個別に確率判定する（`heartbeat.evaluate()`。API は叩かない）。
* 上限・間隔は4段で重ねる：既定値 → 性格（preset）→ **全キャラ共通の設定**（settings.json の `heartbeat.limits`）→ **キャラごと**（character.json の `heartbeat`）。後ろが勝つ。
* 変えられるキー：`max_pings`（返事が無いまま話しかける上限。0 は上限なし＝たすこと同じ）、`min_gap_min`（話しかける最短の間隔）、`min_idle_min`（放置何分から）、`per_minutes`（ダイスを振る間隔）、`minutes_to_max`、`anxiety_per_hour`。
* 全キャラ共通：設定 → 部屋の既定の Heartbeat 行（ON/OFF・上限回数・最短の間隔。空は性格のまま）、または `ttl config set heartbeat.limits.max_pings 5`。
* キャラごと：`ttl heartbeat <キャラ> set max_pings=0 min_gap_min=20`（`max_pings=` のように空で消すと共通の設定・性格に戻る）、API `character.heartbeat` に同じキー（null で消す）。

### キャラごとの ON/OFF と性格（2026-11-19 追加）

* **初期値**：新しく作ったキャラ（character.json に `heartbeat` が無い）は ON。Claude は配布テンプレートで OFF（文豪の決定）。いろはは ON。
* **性格**：`heartbeat.preset` で土台を選んで、違うところだけ数値や `directives` で上書きする。

  | preset | 退屈が満タン | 鳴き始め | ping の間隔 | 連投 | 感じ |
  | :--- | :--- | :--- | :--- | :--- | :--- |
  | `clingy`（甘えん坊） | 60分 | すぐ（5分ごとにダイス） | 5分 | 4回 | 早く寂しくなる。anxiety も早く溜まる |
  | `normal`（普通） | 120分 | すぐ（10分ごとにダイス） | 10分 | 3回 | 既定。たすこと同じ |
  | `shy`（控えめ） | 240分 | 45分 | 30分 | 2回 | 遠慮がち |
  | `quiet`（静か） | 480分 | 90分 | 60分 | 1回 | 放置1回につき一言だけ。Claude の既定 |
* **切り替え**：キャラ一覧の波形アイコン（押すと ON/OFF、右クリックで性格を順に変える）、`ttl heartbeat <キャラ> on|off`、`ttl heartbeat <キャラ> preset <名前>`、`ttl heartbeat`（一覧）、API `character.heartbeat`（`enabled` / `preset`）。どれも character.json の `heartbeat` に書く。カーネルは Tick ごとに character.json を読み直すので、`ttl serve` を止めずに効く。
* **前から入っているキャラ**：ユーザーデータ側の character.json に `heartbeat` が無ければ、配布テンプレートの `heartbeat` を使う（いろはは ON、Claude は OFF）。切り替えた時は、テンプレートのルールを写してから書き換える。
* settings の `heartbeat.characters` は「character.json で enabled を書いていなければ ON にする」キャラ（既定は空）。

## 好感度の段階といろはのペルソナ改定（2026-11-19、文豪の指示書「その1」）

実機で初回から約200字の全部盛り・`♡` 全開になっていたのを直した。

* **初期値**：いろはの `affection` は 0.12、`current_mode` は `cheeky_appraise`（小生意気な値踏み。声は joy 0.50 / anger 0.05 / fun 0.65）。
* **段階**：character.json の `affection_levels`（Lv.1 `0.00〜` 値踏み・`♡` 封印／Lv.2 `0.30〜` 顔馴染み・`♪` 解禁／Lv.3 `0.65〜` 沼・甘やかし7：からかい3）。仕組みは `backend/ttl/affection.py`、キャラごとの差はデータだけ。
  * 毎ターン発言の直前に `[いまの距離感：…]` を添える（セッションの文脈はキャッシュされるので、上がった好感度に追いつかない）。
  * 段階の `mode` に合わせて current_mode も替わる（今のモードが段階の基本モードの時だけ。キレ芸・不安の最中は触らない）。
  * Heartbeat の指示も段階ごとに上書き（`heartbeat_directives` / `heartbeat_anxiety_directives`）。Lv.1 は軽いツッコミだけ、Lv.3 で今までの甘い駄々こね。
* **上がり方**：`affection_growth`（既定 話しかけるたびに +0.01、1日 +0.05 まで）。呼び方の解禁で +0.15 は今までどおり。Lv.2 まで4日ほど、Lv.3 まで11日ほど。段階を持たないキャラ（Claude など）は何も変わらない。
* **初回あいさつ**：`greetings.first_chat` を、そのキャラが個チャでまだ一度も話していない時だけ言わせる。
* **ペルソナ**：`00_PERSONA_虹牙いろは_AGENT_v1.md` の頭に改定ブロック（1発言1アクション・1〜2文・30〜70字、全部盛り禁止、10文字チャンク向けの区切り、好感度連動、固有挨拶）を最優先で置き、矛盾していた所（Stage A の甘さ、返答長 60〜110字など）を直した。landmine.md / current_focus.md / state_simulation_rule.md も合わせた。
* **既に入っているキャラへ**：`ttl char refresh nanakiba_iroha`（ペルソナ・地雷・状態ルール・蒸留ルールと、character.json の段階・あいさつ・足りないモード・Heartbeat の指示を写す。記憶・モデル・Heartbeat の ON/OFF と性格は触らない。前のは `<ユーザーデータ>/backups/` に残す）。好感度も最初からにする時は `--reset-affection`（呼び方はそのまま）。refresh しなくても段階・あいさつはテンプレートのを使うが、ペルソナは古いままになる。
* **裏コード**（段階を最短で確かめる用。画面・ヘルプには出さない）：チャットに「いろはだけのせんせー」とだけ打つと、いろはの好感度が 0.75（Lv.3）になる（character.json の `affection.cheats`）。ほかに、チャットの `/affection [キャラ] <値>`（`/好感度` も可）と CUI の `ttl char affection <キャラ> [値]`（`on` / `off` で ON/OFF）。値は 0〜1 / `lv1`〜`lv3` / `max` / `+0.1`。どれも履歴にもキャラにも渡さず、基本モードも段階に合わせる。
* 実機確認（クラウド、gemini-3.5-flash-lite）：初回「おはよー！ 虹牙たすこの非公式ブランチ、いろはだよっ♪ よろしくね、ぷるり区民！」、以降 30〜65字・`♡` なし、おやすみで終了定型。affection を 0.75 にすると「…♡って思った〜〜〜？ ばぁ〜〜か♡」が出る。

### 全キャラ共通にした（2026-11-19）

いろは専用だった好感度の段階を、どのキャラでも character.json だけで持てるようにした。いろはの挙動は変えていない。

* **書く場所**：character.json の `affection` ブロックにまとめた。`enabled`（ON/OFF）・`initial`（初期値）・`levels`（`min` が閾値、`tone` が段階ごとの口調、任意で `mode` / `heartbeat_*`）・`growth`（`per_message` / `per_day_max`）・`cheats`。いろはのテンプレートもこの形に直した。前の版のトップの `affection_levels` / `affection_growth` / `affection_cheats` もそのまま読む（家PCの refresh 済みのいろはは、作り直さず今までどおり動く）。
* **ON/OFF の既定**：`enabled` を書いていなければ、段階を書いてあるキャラだけ ON（いろは）、書いていないキャラは OFF（Claude など）。OFF の時は距離感も添えず、上がりもせず、Heartbeat の上書きも裏コードも効かない。
* **段階を書いていないキャラを ON にした時**：控えめな共通の3段階（`affection.DEFAULT_LEVELS`、0.00 はじめまして／0.35 話し慣れてきた／0.70 気心の知れた仲。性格はペルソナのまま距離の近さだけ動かす）を使う。好感度は `initial`（既定 0.3）から始め直す（Claude の state にあった 0.5 は使わない）。
* **切り替え**：キャラ一覧の ♡（押すと ON/OFF）、`ttl char affection <キャラ> on|off`、API `character.affection`（`on`）。character.json の `affection.enabled` だけ書き換える。
* **雛形**：`ttl char new` と雛形 zip の character.json に `affection` ブロック（OFF・共通の3段階・既定の上がり方）を入れた。state.json には `affection` を書かず、最初に話しかけた時に `initial` から始まる。書き方は `import_kits/character/README.md`、AI への頼み方は `INSTRUCTIONS.md` の 5.。
* **refresh**：`ttl char refresh` はテンプレートの `affection` ブロックを写す（ユーザーが決めた ON/OFF は残す。前の版のトップの key は消す）。`--reset-affection` は `affection.initial` に戻す。

## API キーと秘密ファイルを守る（2026-11-20）

* **秘密の場所**（`secret_guard.py`）：AI が呼ぶツール（read / write / edit / open_in_artifact / view_image / generate_image / run_cmd の cwd / git_commit の paths）は、ワークスペースの中でも秘密の場所を触らない（F700、記録は M703）。並びは Tusk_core の `config/policy-profile.json` と同じ：`.git` `.env` `secrets` `credentials` `truststore` `__pycache__`（パスのどこかの部分）、`.pem` `.pfx` `.p12` `.key`（拡張子）、`token.json` `credentials.json` `developer.key.json` `id_rsa` `id_ed25519`（名前）。TTL では `.env.local` などの `.env.*` も足した（`.example` `.sample` `.template` `.dist` の見本は通す）。大文字小文字は見ない。`list_files` / `search_files` には出さない。GUI のエディタとユーザーの添付は対象外。
* **環境変数**：`run_cmd` の子プロセスには、名前を `_` で割った語に KEY・TOKEN・SECRET・PASSWORD・CREDENTIAL・AUTH などがある変数を渡さない（`GEMINI_API_KEY`、`GITHUB_TOKEN`、`AWS_SECRET_ACCESS_KEY` など。`SSH_AUTH_SOCK` は渡す）。渡したい名前は `tools.run_cmd.pass_env` に書く。
* **伏せ字**：それでもツールの結果やエラー文にキーの値（8文字以上）が混ざったら `[伏せ字]` に置き換える（M704）。
* **`run_cmd` は既定で聞く**：`tools.run_cmd.policy` の既定を `allow_all` から `ask` にした。読むだけのコマンドは今までどおり聞かずに通す。前の版で保存した settings.json（schema 1）に `allow_all` が残っていたら、一度だけ `ask` に戻す（選び直せばそのまま）。秘密の場所が出てくるコマンド（`type .env`、`cat .git/config` など）は `allow_all` / allowlist でも聞き、聞けない時は断る。
* シェルの中まで見張るわけではない（`ask` で人が見るのが最後の砦）。Windows のユーザー環境変数を `reg query` で直接読むようなコマンドは、確認の窓で断る。

## `<turn_meta>` 先行ストリーム ＋ 手元メモ v2.1（2026-11-27、たすこの引き継ぎ書）

正本は Nanakiba-Tasko の `scripts/common/tasko_api_chat.py` / `distill_session.py`（04a66ac）。TTL ではキャラ非依存の仕組みにした（たすこの個人記憶・固有の呼び名は持ち込まない）。

* **本体**：`backend/ttl/turn_meta.py`（抜き取り `TurnMetaFilter`・時計 `compute_elapsed_pre_state`・状態エンジン `apply_hybrid`）。つなぎは `kernel_mods/speak.py`（`_on_turn_meta` / `_after_turn_meta`）。出力規約は Layer A（文脈キャッシュの土台）、経過時間と実効ステートは毎ターン発言の直前。
* **ON/OFF**：character.json の `turn_meta.enabled`。書かなければ `focus_cache/state_simulation_rule.md` を持つキャラだけ ON（いろは・ローカルのたすこは ON、Claude は OFF）。抜き取り自体は OFF のキャラでも必ずやる。
* **漏らさない**：チャンク割れ・``` 囲み・閉じタグ抜け（改行入りの JSON も）・前に一言ある・2回出る・JSON 壊れ・異常な数値のどれでも、本心（inner）は画面・声・拡張・ルーム履歴・手元メモに出ない（`tests/test_turn_meta.py`）。前のレビューの残り（「はい！<turn_meta>…」で漏れる）もここで塞いだ。
* **声の口**：読めた meta の mode / voice はそのターンの最初の言葉から表面ログに乗る。立ち絵・読み上げ用に `turn_state` レコードも出す。読み上げ本体は入れていない（拡張が表面ログを読む）。
* **状態**：§5.1（04_memory.md）の式で state.json を更新。好感度は会話の中身で ±0.05 動く（段階 OFF のキャラは動かない）。meta がある発言では `[STATE: affection…]` タグで好感度を動かさない（二重に動かさない）。
* **T13**：PRIVATE_CORE で `t13` のターンは本音ログへ（言葉だけ。本心は残さない）。
* **手元メモ v2.1**：蒸留で③を空にする前に、最後の3往復を日時つきで `## 直前の生会話（蒸留しても残る）` へ。会話履歴が無い再開の時だけ文脈に入る。
* **確認**：本物の Gemini（いろは、`gemini-3.5-flash-lite`）で、3ターンとも meta を出して表面ログに漏れなし・好感度 0.12→0.21・tone_anchor が毎ターン更新・おやすみで3往復が残り、ルーム履歴を消して9時間後に「ただいま」で前日の設計の話を拾って返すのを見た。

## 積み残し

* 本番 GUI の素材を使った見た目とキャラの立ち絵アイコン（素材待ち）。画面の部品は上の分までそろった。
* しおりの意味検索（Phase 3）の手元版（`backend: local`、fastembed）は、クラウドから Hugging Face に出られずモデルを落とせなかったので未確認。閾値 0.5 も仮。gemini 版は実キーで確認済み。

## 動かし方

```bash
pip install -e ".[dev]"
ttl setup                         # API キー：アプリの設定を開く（ターミナルなら ttl setup --cli）
ttl chat --char いろは
ttl room new dev --members いろは,claude --name 開発会議
ttl chat --room dev
ttl gui                           # 仮 GUI（ブラウザ）
ttl serve                         # GUI など別クライアントから使う時
pytest                            # API キーなしで通る（mock アダプタ）
```

開発中にユーザーデータを汚したくない時は `TTL_HOME` / `TTL_WORKSPACE` で置き場を変えられる。

## Windows の配布物（2026-11-20）

`python scripts/build_windows.py` で Linux から作る（`apt install mingw-w64 nsis`、`rustup target add x86_64-pc-windows-gnu`）。`dist/` に2つできる。

* **`Tusk_ToxicLove-win64-setup.exe`**（インストーラー、`scripts/installer/ttl.nsi`）：ユーザーごとに `%LOCALAPPDATA%\Programs\Tusk_ToxicLove` へ入れる。管理者いらない。選べるのは「デスクトップ」（ショートカット）と「ターミナルで ttl-core」（ユーザーの PATH に足す）だけ。入れた直後に ttl-core の中身を展開しておく。WebView2 が無い PC だけ入れ方のページを開く。アンインストールはアプリと展開物だけ消して、データ（`%APPDATA%\Tusk_ToxicLove`）とワークスペースは残す。
* **`Tusk_ToxicLove-win64.zip`**（置くだけ版）：`tusk-toxiclove.exe`・`WebView2Loader.dll`・`ttl-core.exe`・`はじめに.txt` の4つだけ。

**`ttl-core.exe` は単体で動く1個の exe**（`scripts/ttl-core-launcher`、Rust）。Windows 用 Python ＋ ttl ＋ 依存 ＋ characters / talk_screens / import_kits / gui/mock を zip で中に抱えていて、初回だけ `%LOCALAPPDATA%\Tusk_ToxicLove\core\<中身のハッシュ>\` に展開し、そこの Python で `python -s -m ttl` を呼ぶ。中身が変わればハッシュが変わるので作り直し、古い版は消す。置き場は `TTL_CORE_CACHE` で変えられる。

* PyInstaller はクロスビルドできない（Wine も動かない）ので、PyInstaller の onefile と同じことを自前でやっている。`.pyc` は同じ 3.13 で先に作って入れてある（初回の起動を軽くする）。
* Windows では Job Object（閉じたら中を全部止める）に入るので、殻が `ttl-core.exe` を止めると Python とその子も止まる。Ctrl+C は Python に任せる。
* 殻の起動コマンドの探し順は `TTL_CORE` → 隣の `ttl-core.exe` → PATH の `ttl`。前の zip の `core/` 直起動はやめた。初回の展開ぶん、ポート待ちを 90 秒にした。
* ランチャー自身の引数：`ttl-core --ttl-unpack`（展開だけ）、`ttl-core --ttl-path add|remove`（PATH。NSIS の文字列は 1024 字で切れるのでこっちでやる）。
* 署名なし。Windows 実機での確認はまだ（家PC待ち）。
