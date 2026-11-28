# 13. 許可（承認・常に許可・開発者モード・ワークスペースの外）

2026-11-28 せんせーの指示。実装は `backend/ttl/permissions.py`・`tools.py`・`kernel.resolve_approval`・`src/js/dialogs.js`。

## 方針

- Chat でも Work でも、ツールも許可も同じ。Work は「コーディングの時のパワーアップ」＝強いモデル（`model_work`）に切り替えるだけ。
- 聞くもの：コマンド（`tools.run_cmd.policy = ask` の時、読むだけのもの以外）／内蔵ブラウザで普通のリンク以外を押す・文字を入れる／ワークスペースの外のファイル。
- 承認画面に「（名前）を常に許可」を出す。押すと白リストに足して、今回も通す。設定のコマンドの所で見て消せる。

## 白リスト

| 種類 | 設定キー | 「常に許可」で足すもの | 当たり方 |
| :--- | :--- | :--- | :--- |
| プログラム | `tools.run_cmd.allowlist` | 先頭のプログラム名（`npm`。パス・`.exe` は落とす） | 先頭が一致。つなぎ（`; && |`）・リダイレクト・展開が入ったら聞く。引数がワークスペース（と許可フォルダ）の外でも聞く |
| サイト | `browser.allow_sites` | ホスト（`www.` は落とす） | 同じホストかサブドメイン |
| フォルダ | `tools.files.allow_dirs` | 触ろうとしたファイルの親フォルダ（`run_cmd` の cwd はそのフォルダ） | そのフォルダの中全部 |

シェル・インタプリタ（`cmd` `powershell` `bash` `python` `node` など）と `rm` `del` などには「常に許可」を出さない（丸ごと許すと何でも走る）。秘密の場所が出てくるコマンドにも出さない。

## ワークスペースの外

- 既定は不可ではなく「毎回聞く」。答える画面が無い・断られた・時間切れなら F042。
- 「今回だけ」はその発言の間だけ、そのフォルダを通す（同じフォルダのファイルを続けて読むたびに聞かない）。
- 秘密の場所（`.env`・`.ssh` `.aws` `.gnupg` などのフォルダ丸ごと・鍵・TTL の設定と記憶の置き場）は聞く前に F300 で止める。
- 外のファイルは書き換えの控え（changes.py）を取らない（↶ で戻せない）。右の画面にも開かない（`read_artifact` で読む）。

## 開発者モード

`permissions.developer_mode`（設定のコマンドの所の </> スイッチ。ON の間は歯車に DEV）。

- コマンド・ブラウザ（`write_policy = deny` でも）・ワークスペースの外を聞かずに全部通す。
- `browser_open` で localhost（手元の開発サーバー）も開ける。ttl-core 自身のポートと LAN・社内のアドレスは開かない。`write_policy = deny` も開発者モードが勝つ（白リストのサイトは deny に負ける）。
- 秘密の場所だけはそのまま：ファイルは F300、秘密が出てくるコマンドは聞く。

## 口

- `approval.request` の payload に `always: {kind: program|site|folder, value}`（出せる時だけ）。`outside_path` は `op`（read/write/delete/move/run）と `path`。
- `approval.respond {request_id, approved, always}`。always=true で白リストに足し、`permissions.changed` を出す（M380）。
- CUI：`[y/N/a]`、a で常に許可。開発者モードは `ttl config set permissions.developer_mode true`。
