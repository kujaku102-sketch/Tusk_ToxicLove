# TTL 仮GUI

本番 GUI ができるまで実際に使う仮の画面。見た目は momotalk-kai から流用した（色・アイコン・レイアウト）。
本番 GUI は Tauri の殻（`src-tauri/` ＋ `src/`、docs/IMPLEMENTATION_v1.md）で作り直していて、ここは捨てる前提。

* HTML / CSS / 素の JavaScript だけ。ビルドなし、TypeScript なし。外部ライブラリは右画面の Monaco だけ。
* **CUI が本体、GUI は殻**：`ttl serve` の `/ws` にコマンドを投げて、返ってくるイベントを描くだけ。誰が答えるか・割り込み・整形・感情・ツール実行は全部カーネルが決める。
* カーネル側で足したのは、ワークスペースのファイルを読み書きする `workspace.list` / `workspace.read` / `workspace.write` と、この画面を `/gui/` で配ることだけ。

## 画面

左から「ルーム一覧」「トーク」「右画面」。右画面はトークの右上のボタンで開け閉めでき、間の線をドラッグすると幅が変わる（幅と開閉は覚えておく）。

**文字は少なく**：説明文やラベルは置かず、アイコン・色・バーで伝える。文字が要る所も短く（ボタンの説明はマウスを乗せると出る）。左上の点が緑ならつながっている、赤なら切れている（トークが薄くなる）。

| 機能 | 画面での見え方 |
| :--- | :--- |
| 個チャ | 左の「個チャ」からキャラを選ぶ。右上の 🌙 で `distill.run` |
| グループ | 左の「グループ」。下のメンバーを押すと `@名前` が入る（指名）。指名なしは全員が答える |
| グループを作る | 「グループ」の ＋。名前、メンバー（アバターを押して入れる／外す）、種類（💬 雑談／🛠 作業／⚙ でモデルを選ぶ）、ID（空なら自動）で `room.create`。ヘッダーに種類の札が出る |
| 割り込み | 返事の途中で送ると、カーネルが止めて先にそっちを処理する。赤い ■ ボタンは `room.cancel`。止まった発言は点線と ✂ |
| アーティファクト | 右画面の左にワークスペースのファイル一覧（📁 フォルダ名、🔍 で絞り込み、↻ で読み直し）。押すと Monaco で開く。キャラが `open_in_artifact` を使うと勝手に開いて、指定の行がピンクに光る |
| 選択範囲メンション | Monaco で範囲を選んで **Ctrl+L**（か 📌）。入力欄の上に `📌 path:L3-L4` のチップが付いて、送るとその範囲が添付される。何も選んでなければカーソルの行。送った吹き出しのチップを押すとその範囲を開き直す |
| 保存 | **Ctrl+S**（か 💾）で `workspace.write`。ファイル名の横に、未保存は ●、保存したら ✓、キャラが書き換えて読み直したら ↻、失敗は ⚠（マウスを乗せると理由）。未保存のまま別のファイルを開こうとすると確認が出る |
| 実行前の確認 | 設定の `tools.run_cmd.policy` が `ask` の時、キャラが `run_cmd` を使うと「コマンド実行する？」が出る（誰のリクエストか・コマンド・場所・残り秒数と逆進行バー）。「実行」か「キャンセル」で `approval.respond`。バーが 0 になると閉じて自動キャンセル（既定 300 秒）、Esc もキャンセル。断ったコマンドはトークに ⛔ と取り消し線で残る |
| 表面ログ | 右画面の「表面ログ」タブ。`speech.chunk` の本文・mode・感情タグ・VoiceEmotion4（joy/anger/sorrow/fun）のバー、`turn.start/end`、`surface.cancel`、`artifact.open`、`approval.*` など。「このルーム」を外すと全ルーム。🗑 で消す |

吹き出しは `speech.chunk` が来るたびに1つずつ増える（＝表面ログから描いている）。発言が終わったら履歴（`room.history`）から描き直す。

## 動かし方

```bat
ttl gui
```

カーネル（`ttl serve`）を立てて、ブラウザで `http://127.0.0.1:8765/gui/` を開く。もう `ttl serve` が動いていればその画面を開くだけ。`gui\mock\open_mock.bat` も同じことをする。

`index.html` をブラウザで直接開くと、カーネルが断る（Origin が `null` になるので、別のサイトの iframe と見分けがつかない）。どうしても直開きしたい時は `ttl config set server.allowed_origins '["null"]'` を入れる（ポートは 8765〜8774 を順に探す。別のポートなら `index.html?port=8800`。Monaco は CDN から読む）。

### Monaco の読み込み

1. 手元：`TTL_MONACO_DIR`（なければ `user_data/vendor/monaco`）の下に `vs/loader.js` があれば、それを `/vendor/monaco/vs` で配って使う。ネットなしで動かしたい時は npm の `monaco-editor@0.52.2` の `min/` の中身をそこに置く。
2. CDN：jsdelivr → cdnjs の順。
3. どれもだめなら素のテキスト欄になる（行番号で選ぶ・Ctrl+L・Ctrl+S はそのまま使える）。

どれで読んだかはブラウザのコンソールに出る。テキスト欄の時だけ右画面の下に「簡易エディタ」と出る。

### API キーなしで試す

mock アダプタと台本（`demo_script.json`）を使う：

```bash
export TTL_HOME=/tmp/ttl-demo TTL_WORKSPACE=/tmp/ttl-demo-ws
# settings.json の adapters.enabled に "mock" を足し、キャラの provider.adapter を "mock" にする（tests/conftest.py と同じ）
TTL_MOCK_SCRIPT=gui/mock/demo_script.json TTL_MOCK_DELAY=0.15 ttl gui
```

台本の1項目は文字列（そのまま返事）か `{"tool": "open_in_artifact", "args": {...}}`（ツールを呼ぶ）。

## スクショ

`screens/` に置いた（mock アダプタ＋台本で撮影）。01〜05 は右画面を足す前の画面。

* `01_dm.png` 個チャ
* `02_streaming.png` 返事が流れている途中（入力中・止めるボタン）
* `03_interrupt.png` 割り込み（止まった発言と、次の返事）
* `04_group.png` グループ（全員応答 → @Claude 指名）
* `05_surface_all.png` 表面ログを全ルーム表示
* `06_artifact_open.png` キャラが `open_in_artifact` でファイルを開いて、行が光っている
* `07_mention_chip.png` 選択範囲を Ctrl+L でチップにしたところ
* `08_approval.png` `run_cmd` の実行前確認（逆進行バー）
* `09_group_created.png` ＋で作ったグループで、確認してから実行した後
* `10_surface_tab.png` 右画面の「表面ログ」タブ
* `11_room_dialog.png` グループを作るダイアログ
* `12_cancelled.png` キャンセルと時間切れで断ったコマンドの印

## やっていないこと

キャラ追加・設定画面・記憶やリマインダーの一覧・キャラの立ち絵アイコン・ファイルの新規作成と削除。必要なら CUI（`ttl character new` など）で。
