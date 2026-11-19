# TTL 仮GUI

本番 GUI ができるまで実際に使う仮の画面。見た目は momotalk-kai から流用した（色・アイコン・レイアウト）。
本番 GUI は文豪の素材が届いたら Tauri の殻で作り直すので、ここは捨てる前提。

* HTML / CSS / 素の JavaScript だけ。ビルドなし、TypeScript なし。外部ライブラリは右画面の Monaco だけ。
* **CUI が本体、GUI は殻**：`ttl serve` の `/ws` にコマンドを投げて、返ってくるイベントを描くだけ。誰が答えるか・割り込み・整形・感情・ツール実行は全部カーネルが決める。
* カーネル側で足したのは、ワークスペースのファイルを読み書きする `workspace.list` / `workspace.read` / `workspace.write` と、この画面を `/gui/` で配ることだけ。

## 画面

左から「ルーム一覧」「トーク」「右画面」。右画面は右上の「右画面」で開け閉めでき、間の線をドラッグすると幅が変わる（幅と開閉は覚えておく）。

| 機能 | 画面での見え方 |
| :--- | :--- |
| 個チャ | 左の「個チャ」からキャラを選ぶ。右上の「蒸留」で `distill.run` |
| グループ | 左の「グループ」。下のメンバーを押すと `@名前` が入る（指名）。指名なしは全員が答える |
| グループを作る | 「グループ」の ＋。名前・ID（空なら自動）・メンバー・部屋の種類（雑談部屋／作業部屋／カスタムで chat・work・auto）を選んで `room.create` |
| 割り込み | 返事の途中で送ると、カーネルが止めて先にそっちを処理する。「止める」ボタンは `room.cancel`。止まった発言は点線と「✂ 途中で止まった」 |
| アーティファクト | 右画面の左にワークスペースのファイル一覧（絞り込み・↻ で読み直し）。押すと Monaco で開く。キャラが `open_in_artifact` を使うと勝手に開いて、指定の行がピンクに光る |
| 選択範囲メンション | Monaco で範囲を選んで **Ctrl+L**（か「📌 メンション」）。入力欄の上に `📌 path:L3-L4` のチップが付いて、送るとその範囲が添付される。何も選んでなければカーソルの行。送った吹き出しのチップを押すとその範囲を開き直す |
| 保存 | **Ctrl+S**（か「保存」）で `workspace.write`。書き換え中は「● 未保存」。未保存のまま別のファイルを開こうとすると確認が出る。キャラがファイルを書き換えたら、未保存でなければ開き直す |
| 実行前の確認 | 設定の `tools.run_cmd.policy` が `ask` の時、キャラが `run_cmd` を使うとダイアログが出る。「実行する」か「やめる」で `approval.respond`。時間切れ（既定 300 秒）と Esc は「やめる」扱い |
| 表面ログ | 右画面の「表面ログ」タブ。`speech.chunk` の本文・mode・感情タグ・VoiceEmotion4（joy/anger/sorrow/fun）のバー、`turn.start/end`、`surface.cancel`、`artifact.open`、`approval.*` など。「このルームだけ」を外すと全ルーム |

吹き出しは `speech.chunk` が来るたびに1つずつ増える（＝表面ログから描いている）。発言が終わったら履歴（`room.history`）から描き直す。

## 動かし方

```bat
ttl gui
```

カーネル（`ttl serve`）を立てて、ブラウザで `http://127.0.0.1:8765/gui/` を開く。もう `ttl serve` が動いていればその画面を開くだけ。`gui\mock\open_mock.bat` も同じことをする。

`index.html` をブラウザで直接開いてもいい（ポートは 8765〜8774 を順に探す。別のポートなら `index.html?port=8800`）。その場合 Monaco は CDN から読む。

### Monaco の読み込み

1. 手元：`TTL_MONACO_DIR`（なければ `user_data/vendor/monaco`）の下に `vs/loader.js` があれば、それを `/vendor/monaco/vs` で配って使う。ネットなしで動かしたい時は npm の `monaco-editor@0.52.2` の `min/` の中身をそこに置く。
2. CDN：jsdelivr → cdnjs の順。
3. どれもだめなら素のテキスト欄になる（行番号で選ぶ・Ctrl+L・Ctrl+S はそのまま使える）。

右画面の下に、どれで読んだかが出る。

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
* `08_approval.png` `run_cmd` の実行前確認
* `09_group_created.png` ＋で作ったグループで、確認してから実行した後
* `10_surface_tab.png` 右画面の「表面ログ」タブ

## やっていないこと

キャラ追加・設定画面・記憶やリマインダーの一覧・キャラの立ち絵アイコン・ファイルの新規作成と削除。必要なら CUI（`ttl character new` など）で。
