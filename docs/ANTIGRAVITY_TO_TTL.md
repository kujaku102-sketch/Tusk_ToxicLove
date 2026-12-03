# Antigravity 記憶正本 ➔ TTL 移行＆ `Thinking -> inner` 変換マニュアル

Antigravity の生トランスクリプト（`.gemini/antigravity/brain/<conv-id>/.system_generated/logs/transcript_full.jsonl`）から、会話履歴・モデルの `thinking`・応答を抽出し、**Tusk_ToxicLove (TTL)** の長期記憶・しおり引き当て（`associative_routes.json` / `hints`）・学習コーパス（`corpus_log v1`）へ安全に移行するための手順書。

---

## 1. 全体構成（どこに何が置かれるか）

`tools/antigravity_to_ttl.py` は 1 つのキャラ ID に対して、TTL 標準ディレクトリ（既定：`%APPDATA%/Tusk_ToxicLove/` または環境変数 `TTL_HOME`）へ以下を書き出す：

```text
<TTL_HOME>/
├─ characters/<char_id>/
│  ├─ character.json
│  ├─ 00_AGENT/00_PERSONA_*.md
│  ├─ focus_cache/
│  │  └─ associative_routes.json              ← 月別エピソードへのしおりを自動マージ
│  └─ long_term_memory/episodes/
│     └─ YYYY-MM.md                           ← TTL hints（意味/全文検索）対象の記憶アーカイブ
└─ runtime/corpus/<char_id>/
   ├─ YYYY-MM.jsonl                           ← TTL corpus_log.py (v1) 互換の月別学習・参照 JSONL
   ├─ antigravity_turns_raw.jsonl             ← Stage 2 用の生ターンアーカイブ
   └─ thinking_to_inner_batch.jsonl           ← (emit-batch 時) Gemini Batch API 投入リクエスト
```

> **注意**：`characters/<char_id>/` と `runtime/corpus/<char_id>/` は個人のユーザーデータ配下に置かれるため、パブリックリポジトリ（`Tusk_ToxicLove`）には混入しない。

---

## 2. クイックスタート（Stage 1：決定論変換・無料＆即時）

### ステップ 1：キャラ枠を用意して有効化する
`TTL_HOME/characters/<char_id>/` に `character.json` と `00_AGENT/` 等を用意したあと、TTL 側で有効化する（既存キャラや `ttl char new` で作ったキャラでも可）。

```powershell
# 例: aneki（姉貴）を有効化して確認する
$env:PYTHONPATH = "backend"
python -m ttl.cli char enable aneki
python -m ttl.cli eval aneki
```

### ステップ 2：`transcript_full.jsonl` を変換する（`convert`）

```powershell
python tools/antigravity_to_ttl.py convert `
  --input "$env:USERPROFILE\.gemini\antigravity\brain\<CONV_ID>\.system_generated\logs\transcript_full.jsonl" `
  --char-id aneki `
  --char-name 姉貴 `
  --strip-file-uris
```

* `<USER_REQUEST>` や `<ADDITIONAL_METADATA>` 等のシステムラッパを剥がし、`USER_INPUT` 〜 次の `USER_INPUT` までを 1 ターンに束ねる。
* `corpus/<char_id>/YYYY-MM.jsonl` に暫定 `meta`（`inner`, `gate`, `mode`, `voice`）付きで書き出す。
* `long_term_memory/episodes/YYYY-MM.md` と `focus_cache/associative_routes.json`（`episode_YYYY_MM` ルート）を自動生成・更新する。

---

## 3. 持ち出し用サニタイズ（`--redact` / `--redact-file`）

業務固有の顧客名・案件名・社内パスを持ち出し先に出したくない場合は、`SRC=DST` 形式のテキストファイルを用意して `convert` に渡す（長い語句から優先置換される）。

```text
# redact_rules.txt 例（1行1ルール、# はコメント）
AcmeCorp=[CLIENT]
SecretProject=[PROJECT]
C:\work\internal_docs=[WORK_DOCS]
```

```powershell
python tools/antigravity_to_ttl.py convert `
  --input "<transcript_full.jsonl>" `
  --char-id aneki `
  --char-name 姉貴 `
  --redact-file redact_rules.txt `
  --strip-file-uris
```

> 自宅 PC 等へ持ち出す場合は、サニタイズ後に `%APPDATA%\Tusk_ToxicLove\characters\<char_id>\` と（学習に使うなら）`%APPDATA%\Tusk_ToxicLove\runtime\corpus\<char_id>\` をアーカイブ化して持っていく（またはキャラ専用非公開リポジトリで `tools/memory_sync/ttl_memory_sync.py` 同期を設定する）。

---

## 4. Stage 2：`Thinking ➔ キャラ日本語 inner` 翻訳パイプライン

Antigravity の `raw_thinking` には英語思考やツール操作手順が混ざるため、**Gemini Batch API**（`gemini-4-hydrogen` 等）を通してキャラクター自身の一人称本音 `inner`・`gate`・`mode`・`voice`・`tone_note` へ翻訳し直すと、TTL の `<turn_meta>` と完全同質のコーパスになる。

### 4.1 Batch リクエスト JSONL の生成（`emit-batch`）

```powershell
python tools/antigravity_to_ttl.py emit-batch `
  --raw-turns "$env:APPDATA\Tusk_ToxicLove\runtime\corpus\aneki\antigravity_turns_raw.jsonl" `
  --out "$env:APPDATA\Tusk_ToxicLove\runtime\corpus\aneki\thinking_to_inner_batch.jsonl" `
  --char-name 姉貴 `
  --user-label 大将
```

### 4.2 Batch 投入・結果の書き戻し（`apply-batch`）
1. 生成した `thinking_to_inner_batch.jsonl` を Google Gemini Batch API（例：`gemini-4-hydrogen`）へ投入し、結果 JSONL（例：`batch_output.jsonl`）を取得する。
2. `apply-batch` で `runtime/corpus/<char_id>/YYYY-MM.jsonl` の `meta`（`inner`, `gate`, `mode`, `voice`, `tone_note`）を一括更新する：

```powershell
python tools/antigravity_to_ttl.py apply-batch `
  --batch-output "path\to\batch_output.jsonl" `
  --corpus-dir "$env:APPDATA\Tusk_ToxicLove\runtime\corpus\aneki"
```

---

## 5. 会話時の使われ方とトラブルシュート

* **しおり・意味検索の更新確認**：
  ```powershell
  $env:PYTHONPATH = "backend"
  python -m ttl.cli hints aneki "調べたい過去の話題キーワード"
  ```
* **`ttl char list` / `ttl eval` に出ないとき**：
  * `characters/<char_id>/` 配下に TTL 必須 5 フォルダ（`00_AGENT`, `10_SOURCE`, `20_INTERPRETATION`, `focus_cache`, `long_term_memory`）と `character.json` があるか確認する（`antigravity_to_ttl.py convert` はフォルダ不足を自動作成する）。
  * `ttl char enable <char_id>` を実行して `settings.json` の `characters.enabled` に登録されているか確認する。
* **単体テスト**：
  ```powershell
  python -c "import importlib.util; s=importlib.util.spec_from_file_location('t','tests/test_antigravity_to_ttl.py'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); m.test_convert_emit_and_apply_batch_roundtrip(); print('OK')"
  ```
