# 01. プロセス構成と常駐カーネル

## 1. 方針

1. **カーネルは常駐の最小部品だけ** `[A4]`：ルーター、セッション管理、表面ログ書き出し、モジュール呼び出しの4つ。蒸留・Tools・連想ルーティングなどは、呼ばれた時だけ読み込んで動かす。
2. **Headless CUI が本体、GUI はラッパー** `[A3]`：全キャラの対話・蒸留・表面ログ出力は CUI だけで完結する。GUI（Tauri）はカーネルに接続する1クライアントに過ぎない。
3. **キャラは何人でも足せる** `[A3]`：カーネルはキャラ名を一切ハードコードしない。キャラ定義フォルダを有効化リストに足せば、個チャにもグループにも参加できる。
4. **Tusk_core の規約に従う** `[A9]`：TTL は Tusk_core の上には乗せない。エラーコード体系、Extension 宣言、停止マーカーの書式だけ採用する。

## 2. プロセス構成

```mermaid
flowchart LR
    subgraph Clients["クライアント（どれも同じ API を叩く）"]
        GUI["Tauri v2 シェル<br/>（トーク画面・アーティファクト画面）"]
        CUI["ttl コマンド<br/>（Headless CUI）"]
    end

    subgraph Kernel["ttl-core（常駐・Python）"]
        API["ローカル API<br/>127.0.0.1 の WebSocket + REST"]
        Router["ルーター"]
        SessMgr["セッション管理"]
        Surface["表面ログ書き出し<br/>（整形・分割）"]
        Loader["モジュール呼び出し口"]
        Timer["時計（1本）<br/>（リマインダー・24時間蒸留チェック・Heartbeat）"]
    end

    subgraph Modules["オンデマンドモジュール"]
        Adapters["アダプタ<br/>gemini / anthropic / …"]
        Tools["Tools"]
        Distill["蒸留"]
        Assoc["連想ルーティング"]
    end

    subgraph Outside["TTL の外"]
        Ext["拡張機能<br/>（立ち絵・ボイス・読み上げ）"]
    end

    GUI <--> API
    CUI <--> API
    API <--> Router
    Router <--> SessMgr
    SessMgr --> Surface
    SessMgr --> Loader
    Timer --> Loader
    Loader --> Adapters
    Loader --> Tools
    Loader --> Distill
    Loader --> Assoc
    Surface -->|"runtime/surface/*.jsonl"| Ext
    Surface -->|"WebSocket イベント"| GUI
```

| プロセス | 言語・形態 | 起動のされ方 | 役割 |
| :--- | :--- | :--- | :--- |
| `ttl-core` | Python。配布時は PyInstaller か Nuitka で単一 exe 化 `[A7]` | GUI 起動時に Tauri の殻が `serve --attach` で起動（既に起動していればそのポートを受け取って接続、§2.2）。CUI では `ttl` コマンドが自前で起動（既に起動していれば接続） | カーネル |
| Tauri シェル | Tauri v2。UI は作り直し前提で、TypeScript は使わない `[A6]` | ユーザーが起動 | 表示と入力だけ。ロジックは持たない |
| `ttl` | `ttl-core` と同じ exe のサブコマンド | ターミナルから | Headless CUI |
| 拡張機能 | 言語自由。TTL の外のプロセス | ユーザー側で起動（例：立ち絵＋音声ランタイムの .bat） `[E6]` | 表面ログを読むだけ |

### 2.1 ローカル API

* WebSocket（`/ws`）＋ REST で通信する `[A2]`。
* バインドは **`127.0.0.1` のみ**。LAN への公開は既定で無効。
* ポートは既定 `8765`、使用中なら空きを探して `runtime/core.port` に書く。クライアントはこのファイルを読んで接続する。
* 別のサイトのページからは話しかけさせない（`backend/ttl/guard.py`）。/ws も REST も静的ファイルも同じ規則：
  * Host は `127.0.0.1` / `localhost` / `[::1]` だけ（DNS リバインディング対策）。
  * Origin が無い（CUI・拡張などブラウザ以外）、カーネル自身が配った画面（Origin が `http://<Host>`）、Tauri の殻（`tauri://localhost` / `http(s)://tauri.localhost`）、`settings.json` の `server.allowed_origins` に書いたものだけ通す。
  * ファイル直開き（Origin `null`）は既定で断る。使うなら `server.allowed_origins` に `"null"` を足す（サンドボックスの iframe も `null` なので注意）。
  * 断ったら WebSocket は 1008 で閉じ、REST は 403 `{"error":"M661"}`。M661 は相手ごとに1回だけ残す。
* ローカル認証トークン（`server.require_token`、既定 ON）：起動のたびに作って `runtime/core.token` に書く。
  * `/api/health`・`/gui/`・`/vendor/` 以外は、`Authorization: Bearer <トークン>`・`X-TTL-Token`・`?token=` のどれかが要る（WebSocket は `/ws?token=`）。
  * カーネルが配る画面には `<meta name="ttl-token">` で入れる。Tauri の殻は `core.token` を読んで渡す。CUI・拡張は `core.token` を読む。
  * 無い・違う時は WebSocket は 1008 で閉じ、REST は 401 `{"error":"M662"}`。M662 はパスごとに1回だけ残す。

**クライアント → カーネル（コマンド）**

| コマンド | 引数 | 説明 |
| :--- | :--- | :--- |
| `room.list` | — | ルーム一覧 |
| `room.post` | `room_id`, `text`, `mentions[]`, `attachments[]` | ユーザー発言を送る。`attachments` には選択範囲メンション等が入る |
| `room.history` | `room_id`, `before?`, `limit?` | 表示用の履歴 |
| `room.cancel` | `room_id` | 生成中の発言を止める `[B7]` |
| `room.create` | `room_id`, `display_name?`, `members[]`, `purpose?`, `model?`, `workspace?` | グループルームを作る（`purpose` は chat / work、`model` は chat / work / auto。`workspace` を省くとメンバーのキャラの既定の場所、03 §1） |
| `character.models` | `character_id`, `chat`（`{adapter, model}`）, `work?`（同じ形、null で Chat と同じ） | キャラの Chat / Work のモデルと API（02 §3.1）。今のセッションは閉じる |
| `models.list` | `refresh?` | API で使えるモデルの一覧（`{gemini: {models, error}, anthropic: …}`）。取れた一覧は 10 分覚える |
| `character.workspace` | `character_id`, `workspace`（名前、`default` か `null` で外す） | キャラの既定の場所（character.json の `workspace`）。個チャと新しく作る部屋の初期値 |
| `room.update` | `room_id` ＋ 変える項目 | 作った後で部屋の設定を変える（03 §1.1）。グループは `display_name` / `members` / `purpose` / `model` / `order` / `a2a` / `talk_screen` / `workspace` / `icon`、個チャは `purpose` / `model` / `order` / `talk_screen` / `workspace`。`null` はキャラの初期値に戻す（個チャ） |
| `room.delete` | `room_id` | グループを消す（会話履歴のファイルは残す。同じIDで作り直せば戻る）。個チャは消せない |
| `room.focus` | `room_id` | 画面が表示ルームを切り替えた。表面ログに `room_change` を書く（05 §3） |
| `character.list` / `character.enable` / `character.disable` / `character.create` | … | キャラの一覧・有効化・新規作成 `[F3]`（create は `aliases[]`, `model_chat?`, `model_work?`, `first_person?`, `call_user?`, `enable?` も取る） |
| `character.import` | `path`, `character_id?`, `enable?` | 育成キットなどで作ったキャラフォルダを取り込む |
| `memory.status` / `memory.target` / `memory.sync` | `scope`（character / group）, `id`, `target`（`{provider: github, repo}` / `{provider: drive, path}` / null） | 記憶の同期先（キャラ・グループごと、04 §4.2） |
| `memory.target_check` | `scope`, `id`, `url` | 紐づける前の確認（`{target, label, url, files, replaces}` か `{error}`、保存しない、04 §4.2） |
| `memory.conflicts` / `memory.conflict` / `memory.resolve` | `character_id`, `path`, `pick?`（`ours` / `theirs` / `merged` / `base` / `current`）/ `text?` | 記憶のぶつかりを見て直す（04 §4.4） |
| `reminder.list` / `reminder.cancel` | `character_id?` / `reminder_id` | `set_reminder` で入ったリマインダー |
| `distill.run` | `character_id`, `room_id?` | 手動蒸留 |
| `settings.get` / `settings.set` | `key`, `value` | 設定 |
| `artifact.open` | `path`, `range?` | アーティファクト画面にファイルを開かせる |
| `approval.respond` | `request_id`, `approved` | `approval.request` への答え（run_cmd の実行前確認） |
| `workspace.list` | `workspace?` / `room_id?` | ワークスペースのファイル一覧（`.git` は除く、2000件まで）。アーティファクト画面のファイル一覧用 |
| `workspace.read` | `path`, `workspace?` / `room_id?` | ファイルを読む（2MB まで、テキストだけ。改行はそのまま）。大きすぎ・バイナリは `text: null` と `reason`。画像（png / jpg / gif / webp / svg / bmp、8MB まで）は `reason: "image"` と `data_url`（プレビュー用） |
| `workspace.write` | `path`, `text`, `workspace?` / `room_id?` | ファイルを書く（親フォルダも作る、改行はそのまま）。アーティファクト画面の保存 |
| `workspace.roots` / `workspace.add` / `workspace.remove` | — / `name`, `path` / `name` | ワークスペースの一覧・登録・登録を外す（§4。外してもフォルダは消さない） |
| `talk_screen.list` / `talk_screen.read` / `talk_screen.save` | — / `name` / `name`, `css` | トーク画面の一覧・中身・保存（09 §2。保存はユーザーデータにだけ） |
| `gui.open` | `view`(`settings`), `tab` | 開いている画面に「ここを開いて」（`ttl setup` が使う）。開いている本番の画面の数を返す。画面は接続の最初に `gui.hello` を送って数に入る |
| `keys.status` / `keys.set` | — / `name`, `value` | API キーが入っているか（値は返さない、末尾4文字だけ）・保存（`ttl setup` と同じ置き場。空で消す） |
| `voice.transcribe` | `data`（data: URL か base64）, `mime` | 🎤 の音声を文字にする（Gemini、`voice.model`、失敗は M730）。文字は画面が入力欄に入れる |
| `extension.list` / `extension.set` | — / `extension_id`, `enabled` | 拡張機能の一覧（宣言の問題も）と有効化（06 §3） |
| `icon.set` | `character_id` か `room_id`, `data`（data: URL、png/jpg/webp/gif、2MB まで。null で消す） | キャラ（キャラフォルダの `icon.<拡張子>`、character.json の `icon`）・グループ（`rooms/icons/<room_id>.<拡張子>`）のアイコン。個チャはキャラのアイコン。絵は REST `/api/icons/char/<id>`・`/api/icons/room/<id>`、一覧の `icon_v`（更新時刻）が変われば読み直す。キャラフォルダに `icon.png` などを置くだけでも効く |
| `ui_icons.list` / `ui_icons.save` | — / `name`, `svg`（null で組み込みに戻す） | 画面の線画アイコンの差し替え（ユーザーデータの `ui_icons/<名前>.svg`、名前は組み込みの `i-<名前>` と同じ）。script・href・外の参照は断る。画面側でも線と形の要素だけ写す |
| `bundle.import` | `files`（[{`path`, `data`}]、50MB まで）か `path`, `enable` | フォルダごと取り込む。`character.json` → キャラ（有効化）、`extension.json` → 拡張（有効化はしない）、`*.css` → トーク画面、`*.svg` → 画面のアイコン。キャラ・拡張のフォルダが並んだフォルダもまとめて入る。返り値 `added`：[{`kind`, `id`}]。形が足りない時は何も入れずに `check`（{`kind`, `id`, `ok`, `items`:[{`path`, `ok`, `why`, `optional`}]}、まとめて入れる時は `children`）を返す |
| `bundle.kit` | `kind`（character / extension / talk_screens / ui_icons）, `icons`（ui_icons の時、画面の今の SVG） | 取り込み用の雛形を説明書つき（`import_kits/<種類>/*.md`）の zip で返す（`name`, `data`＝base64）。CUI は `ttl kit` |
| `gui.config` | — | 画面が最初に聞くこと（`monaco_base`：手元の Monaco の置き場、無ければ null。`workspace`：既定のワークスペースの絶対パス。`workspaces`：名前 → 絶対パス）。Tauri の殻はカーネルと別オリジンなので REST でなくこれを使う |

**カーネル → クライアント（イベント）**

| イベント | 中身 |
| :--- | :--- |
| `turn.start` | `room_id`, `turn_id`, `speaker` |
| `speech.chunk` | 表面ログの1レコードと同じ中身（整形済み） `[E4]` |
| `turn.end` | `turn_id`, `reason`（`done` / `cancel` / `error`） |
| `artifact.open` | キャラが `open_in_artifact` を呼んだ時（`path`, `range?`, `room_id`, `workspace`） |
| `room.updated` / `room.deleted` | `room.update` / `room.delete` の後（中身はルーム定義 / `room_id`） |
| `icon.updated` / `characters.changed` / `ui_icons.changed` | アイコンを変えた（`character_id` か `room_id`）/ 取り込みでキャラが増えた（`added`）/ 画面のアイコンを差し替えた（`names`） |
| `approval.request` | `request_id`, `timeout_sec`, `command`, `cwd`, `character_id`, `room_id`（`tools.run_cmd.policy = ask` の時） |
| `approval.done` | `request_id`, `approved`, `room_id`（答え・時間切れのどちらでも出る。画面は確認ダイアログを閉じる） |
| `reminder.fired` | `reminder_id`, `room_id`, `character_id`, `text`, `late` |
| `memory.conflicts` | `count` | 記憶のぶつかりの数が変わったかも（同期・直した後）。画面は `memory.conflicts` を聞き直す |
| `notice` | Tusk_core 書式の `[TUSK_MINOR_ISSUE]` / `[TUSK_FORCE_STOP]` を UI 向けに整えたもの |

`workspace.*` のパスはワークスペースからの相対で、外（`../` や絶対パス）は断る（ツールの `safe_path` と同じ判定）。どのワークスペースかは `workspace`（名前）か `room_id`（そのルームのワークスペース）で選び、どちらも無ければ `default`。

REST は `/api/health`・`/api/rooms`・`/api/rooms/{id}/history`・`/api/rooms/{id}/post`・`/api/gui/config`（`gui.config` と同じ中身）・`/api/talk_screens/{名前}`（トーク画面の CSS、09 §1）。画面（既定は仮 GUI の `gui/mock/`、`TTL_GUI` で本番の `src/` も配れる）は `/gui/` で配り、`/` はそこへ飛ばす。手元に Monaco があれば `/vendor/monaco/` で配る。

### 2.2 Tauri の殻とカーネル

殻（`src-tauri/`）がやるのは、カーネルを立てる・ポートを画面に渡す・自分で立てたカーネルを閉じる時に止める、の3つだけ。画面（`src/`）は渡されたポートの `/ws` に直接つなぐ。

1. 起動したら、別スレッドで `<ttl-core> serve --attach` を起動する。`<ttl-core>` は環境変数 `TTL_CORE`（例: `python -m ttl`）→ アプリの隣の `ttl-core(.exe)` → PATH の `ttl` の順で探す。
2. `serve --attach` は、もう動いているカーネル（`runtime/core.port` を読んで `/api/health` が返るもの）があれば `ttl-core: http://127.0.0.1:<port>  (attached)` を1行出して終わる。無ければ普通に `serve` する（1行目は `ttl-core: http://127.0.0.1:<port>  (ws: /ws)`）。殻はこの1行からポートを読む。カーネルを2つ立てない。
3. 画面は `core_port` コマンド（Tauri の invoke）でポートを受け取る（分かるまで最大40秒待つ）。接続が切れたら `core_port(recheck=true)` で聞き直す。自分で立てたカーネルが落ちていた・つないだだけだった時は 1. からやり直す。
4. 自分で立てたカーネルは、アプリが終わる時（`RunEvent::Exit`）に止める。つないだだけのカーネルは止めない。

> 画面は **生トークンを一切受け取らない**。表示も声も立ち絵も、整形済みの `speech.chunk`（＝表面ログ）だけを見る `[E4]`。

## 3. Headless CUI

```text
ttl serve                         # カーネルだけ起動（GUI なしで常駐）
ttl serve --attach                # もう動いていればそのポートを1行出して終わる（Tauri の殻が使う）
ttl gui                           # 仮 GUI をブラウザで開く（カーネルが動いてなければ一緒に起動）
ttl chat --char iroha             # いろはと個チャ
ttl chat --room dev-meeting       # グループルームに参加
ttl distill --char iroha          # 手動蒸留
ttl char list | enable <id> | disable <id> | new <id>
ttl room set <id> key=value...    # 部屋の設定を変える（room.update と同じ）
ttl room rm <id>                  # グループを消す
ttl workspace list | add <名前> <絶対パス> | rm <名前>
ttl import <フォルダ> [--no-enable]
ttl icon set <キャラID|ルームID> <画像> | rm <キャラID|ルームID>
ttl config get <key> | set <key> <value>
```

* `ttl chat` は表面ログのチャンクを1行ずつ表示する。GUI と同じ発言が出る。
* 終了コードは Tusk_core の規約に合わせ、強制停止時は `[TUSK_FORCE_STOP] code=Fxxx program_id=TTL ...` を1行出して非0で終わる。

## 4. ワークスペースとユーザーデータ

`[C6]` 一般ユーザーにワークスペースの概念を意識させないため、インストール時に自動で作る。

| 置き場 | 既定パス（Windows） | 中身 |
| :--- | :--- | :--- |
| ワークスペース | `%USERPROFILE%\Documents\Tusk_ToxicLove\workspace\` | チャットで作った物、キャラに触ってほしい物。Tools のファイル操作はここだけ |
| ユーザーデータ | `%APPDATA%\Tusk_ToxicLove\` | `characters/`（育成中のキャラ）、`rooms/`、`settings.json`、`runtime/` |
| 配布物 | インストール先 | `templates/characters/`（初期キャラのいろは等）、本体 exe |

* ワークスペースは設定から変更・追加できる。複数ある場合はルームごとに既定を1つ選べる。
    * `settings.json` の `workspaces` に `名前: 絶対パス` で持つ（`default` を書けば既定の場所も変えられる）。ルームの `workspace` に名前を入れると、そのルームの Tools（読み書き・コマンド・検索）と画面のファイル一覧がそこを使う。知らない名前なら `default`（M040）。
    * キャラにも既定の場所を持たせられる（character.json の `workspace`、キャラ一覧の 📁 か `ttl char workspace <キャラ> <名前>`）。個チャと、そのキャラを入れて新しく作る部屋の初期値になる（03 §1）。
* 配布物のキャラはテンプレート扱いで、初回起動時にユーザーデータへコピーして、そこで育てる `[D6]`。
* 対象 OS は Windows 11 優先、macOS/Linux は動けばよい扱い `[A1]`。パスは OS ごとの標準位置へ読み替える。

## 5. 設定

* `settings.json`（ユーザーデータ直下）に全設定を持つ。GUI の設定画面も CUI の `ttl config` も同じファイルを読み書きする。
* API キーは **環境変数だけ**（`GEMINI_API_KEY`、`ANTHROPIC_API_KEY` など）。配布時もこの1本 `[A8]`。設定ファイルには書かない。

主な設定キー（抜粋）：

| キー | 既定値 | 説明 |
| :--- | :--- | :--- |
| `router.a2a.enabled` | `true` | キャラ同士の掛け合い `[B3]` |
| `router.a2a.max_hops` | `4` | ユーザー1発言あたりの掛け合い上限 `[B3]` |
| `router.order` | `"member_order"` | グループの発言順（`member_order` / `random` / `mentioned_first`） `[B4]` |
| `tools.run_cmd.policy` | `"ask"` | 聞いてから走らせる（2026-11-20 に `allow_all` から変更）。`allow_all` / `allowlist` に切替可。`.env`・`.git` などが出てくるコマンドはどれでも聞く |
| `tools.run_cmd.pass_env` | `[]` | キー・トークンらしい名前でも子プロセスに渡す環境変数。既定では抜いて渡す |
| `tools.run_cmd.read_only_auto` | `true` | `ask` の時、読むだけのコマンド（ls、cat、git status/diff/log/show、grep など。つなぎ・リダイレクトなし）は聞かずに通す |
| `agent.max_steps.chat` / `.work` | `24` / `24` | 1回の発言でツールを呼べる往復の上限（雑談も作業も同じ） |
| `distill.idle_hours` | `24` | この時間蒸留がなければ強制実行 `[D4]` |
| `heartbeat.enabled` | `true` | 放っておかれたキャラが個チャで自分から話しかける（全体の ON/OFF） |
| `heartbeat.characters` | `[]` | character.json で `heartbeat.enabled` を書いていなければ ON にするキャラ。ふだんはキャラごとの character.json（`ttl heartbeat <キャラ> on|off`）で切る |
| `heartbeat.tick_sec` | `60` | キャラへ Tick を配る間隔。確率は Tick の長さで割り戻すので、変えても鳴る頻度は変わらない |
| `heartbeat.limits` | `{max_pings, min_gap_min, min_idle_min: null}` | 全キャラ共通の上限・最短の間隔。null は性格のまま、`max_pings: 0` は上限なし。キャラごとは character.json の `heartbeat` が勝つ |
| `heartbeat.recent_input_guard_sec` / `global_cooldown_sec` | `180` / `300` | 割り込み禁止（直近にユーザー入力があったら鳴らさない）／誰かが鳴った後は誰も鳴らさない時間 |

## 6. エラーコード

Tusk_core `ERROR_POLICY.md` に従う `[A5]`。共通番号（`1XX-5XX`、Tusk_core のもの）はそのまま使い、TTL 固有は `6XX-9XX` を `program_id=TTL` のレジストリで定義する。足りなければ `F700` 以降も使う。番号表は `08_error_codes.md`（ステップ3）で確定する。

| 帯 | 担当 |
| :--- | :--- |
| `F600-F619` / `M600-M619` | アダプタ・LLM 呼び出し |
| `F620-F639` / `M620-M639` | 記憶・蒸留 |
| `F640-F659` / `M640-M659` | 表面ログ・整形 |
| `F660-F679` / `M660-M679` | ローカル API・クライアント接続・拡張機能 |
| `F680-F699` / `M680-M699` | ルーター・ルーム |
| `F700-` | 予備 |
