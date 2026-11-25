# TTL 外部サービス隔離ゲートウェイ（設計1・設計2 運用用）

TTL コアや LLM に直接 OAuth トークン・PAT・認証フォルダ（例: `D:\google_integration`）を渡さず、
許可したリポジトリ／許可したフォルダ ID だけを外側ラッパー経由で操作するためのツール群です。

## 構成

- `common.py` — ポリシー検証、パス脱出／秘密ファイル遮断、出力伏せ字、JSONL 監査ログ
- `ttl_gh_gw.py` — GitHub 限定ゲートウェイ（`repo-info` / `pr-list` / `issue-list` / `issue-create` / `pr-create` のみ。削除・secret・force-push は非実装）
- `ttl_gdrive_gw.py` — Google Drive 限定ゲートウェイ（`list` / `search` / `download` / `upload` のみ。削除・共有変更は非実装）
- `policy.example.json` — ポリシー設定の雛形。コピーして `~/.ttl_gateway/policy.json`（Windows は `C:\Users\<名前>\.ttl_gateway\policy.json`）に置く。別の場所にしたい時は、ユーザー環境変数 `TTL_GATEWAY_POLICY` で指す。
  - コマンドの引数（`--policy`）では選べない。AI が自分で書いたポリシーを渡して素通りするのを止めるため。
  - ワークスペースの中に置いたポリシーは読まない（AI が書き換えられるので）。

## ワークスペース境界（設計2）との組み合わせ

1. 資格情報フォルダ（`D:\google_integration` や `%APPDATA%\Tusk_ToxicLove`）は**絶対に `workspace.add` に登録しない**。
2. 案件フォルダは `workspace.add` で名前付き登録し、作業部屋にだけ紐づける。
3. 読み取り系ゲートウェイコマンドだけ必要に応じ `settings.json` の `tools.run_cmd.allowlist` へ登録し（`python` のような頭の名前だけで登録すると何でも通るので、`python -m tools.gateways.ttl_gh_gw pr-list *` のように丸ごとの形で書く。つなぎ・リダイレクトが入ったコマンドは一覧にあっても聞く）、書き込み・アップロードは `policy: "ask"`（人間承認）＋ `allow_write` / `allow_upload` 制御の二段構えにする。
