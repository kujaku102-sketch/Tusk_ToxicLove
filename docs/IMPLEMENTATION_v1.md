# v1.0 実装メモ（ttl-core ＋ Headless CUI）

`docs/spec/` の v0.2 仕様のうち、v1.0（たたき台の範囲）で実装したものと、仕様からの読み替え・積み残しをまとめる。GUI（Tauri）は v1.1 以降。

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
├── server.py        127.0.0.1 の WebSocket(/ws) + REST
├── cli.py           ttl コマンド（Headless CUI）
├── surface.py       表面ログ（①整形 ②20文字分割 ③感情 ④JSONL書き出し）
├── rooms.py         ルーム定義と表示用の会話履歴
├── characters.py    キャラ定義の読み込み・検証・テンプレートからのコピー・雛形作成
├── memory.py        3層記憶の読み書き（手元メモ・状態値・フォーカス・日記）
├── context.py       初期文脈の組み立てと連想ルーティング
├── distill.py       蒸留（オンデマンド）
├── tools.py         Tools（ワークスペースの中だけ）
├── errors.py        Tusk_core 準拠のエラーコードとマーカー
├── settings.py      settings.json
├── keys.py          API キーの保存と読み込み（ttl setup）
├── setup_window.py  API キーを入れる窓（tkinter）
├── paths.py         ワークスペース・ユーザーデータ・配布物の置き場
└── adapters/        gemini / anthropic / mock（テスト用）
```

## 仕様からの読み替え

* **モデルID**：対話「3.5 Flash-lite」は `gemini-3.5-flash-lite`、実作業「4-hydrogen」は `gemini-4-hydrogen` で確定（2026-11-18、文豪確認済み）。キャラごとの変更は `character.json` で。Claude キャラは `claude-opus-5-5`（対話は effort=low、作業は effort=high）。
* **セッションと履歴**：アダプタには履歴を渡さず、「直近の会話」を初期文脈に入れ、以後はそのキャラがまだ受け取っていない発言をまとめて入力にする。グループでは前の人の発言が `名前: 本文` の形で次の人の入力に入る。
* **ツールの出し分け**：作業モデル（と auto 部屋）は全 Tools。対話モデルは `read_artifact` / `list_files` / `search_files` / `open_in_artifact` / `remember` / `distill` だけ。
* **auto 部屋の作業モデル引き継ぎ**（02 §3.3 の3）：生成中のセッションをまたいでモデルを替えるのは各社で難しいので、`write_artifact` / `edit_artifact` / `run_cmd` を呼んだ次の発言から、その部屋は作業モデルになる。蒸留したら対話モデルに戻る。
* **感情**：`[EMO: タグ]` で補正、`[MODE: モード名]` で `state.json` の `current_mode` をコード側で書き換える。モード別ベース値は各キャラの `character.json` の `emotion_modes`（いろはは `state_simulation_rule.md` §2 の表）。
* **表面ログを切る**：ログは全ルームで1本なので、蒸留のたびにファイル全体を切る。
* **24時間蒸留**：`state.json` に `last_distill_time` を足した。一度も蒸留していない時は手元メモができた時刻から数える。
* **API キーの窓**（`ttl setup` / `setup_api_keys.bat`）：環境変数だけで渡す方針 [A8] はそのままで、設定の手間を肩代わりする。Windows はユーザー環境変数（HKCU\Environment、setx と同じ場所）に書き、開いているターミナルにも効くよう起動時に読み直す。macOS/Linux はユーザーデータの `keys.env`（権限600）。既に環境変数があればそちらが優先。settings.json には書かない。窓は tkinter の仮のもので、GUI ができたら設定画面に移す。
* **割り込み**：生成中に同じルームへ発言が来たら止める。止めた発言は `interrupted: true` で履歴に残り、次の入力に「（途中で止まった）」付きで入る。

## v1.1 で足したもの（v1.0 の積み残し）

* **呼び方の切替（Stage A → B、04 §6）**：仕様の「構造化出力で呼び方を返させる」は、各社で同じ形にしやすいツールで読み替えた。個チャで、まだ解禁していないキャラにだけ `propose_nickname`（候補を出す）と `confirm_nickname`（ユーザーの答え）を見せる。キャラは候補を出して1回確認し、ユーザーが OK したらカーネルのコードが `private_mode_unlocked = true`、`active_target_person`、`affection += 0.15`（0〜1に収める）を書き換え、`people/<呼称>/profile.md` を作る。解禁したらセッションを作り直して、Stage B の状態で初期文脈を組み直す。グループでは出さない。
* **`run_cmd` の実行前確認（`tools.run_cmd.policy = ask`）**：allowlist に当たるコマンドはそのまま実行し、ほかはカーネルが `approval.request` イベントを出して答えを待つ。CUI は「実行していい？ [y/N]」と聞き、y 以外は断る。API のクライアントは `approval.respond`（`request_id`, `approved`）で答える。`tools.run_cmd.ask_timeout_sec`（既定300秒）返事がなければ断った扱い（M180）。

## 積み残し

* 選択範囲メンションは API（`room.post` の `attachments`）だけ。チップを出す画面は GUI 側。
* トーク画面（09）は GUI 側。
* `memory.sync = github` は、`characters/` が既に git リポジトリで push 先が設定されている前提（作る導線は GUI）。
* 連想ルーティングはキーワード一致だけ。

## 動かし方

```bash
pip install -e ".[dev]"
ttl setup                         # API キーを入れる窓（ターミナルなら ttl setup --cli）
ttl chat --char いろは
ttl room new dev --members いろは,claude --name 開発会議
ttl chat --room dev
ttl serve                         # GUI など別クライアントから使う時
pytest                            # API キーなしで通る（mock アダプタ）
```

開発中にユーザーデータを汚したくない時は `TTL_HOME` / `TTL_WORKSPACE` で置き場を変えられる。
