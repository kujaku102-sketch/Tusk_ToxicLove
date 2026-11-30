# Tusk_ToxicLove (TTL)

> **ペルソナ育成ハーネス ＆ 対話主役型軽量ローカル IDE**  
> Tauri v2 + Python (`ttl-core`) + 3層記憶 + サバスちゃん中立ハブ + MCP 対応

**「ペルソナ＋3層記憶を持つエージェントとの『対話』が主役。エディタ・プレビュー・内蔵ブラウザは実物をその場で確認するアーティファクト画面」** という思想で作られた、ローカル完結型マルチキャラ対話ツール＆軽量 IDE です。

---

## 主な特徴

- **3ペイン対話主役レイアウト**（左：個チャ＆グループ / 中央：トーク・音声・立ち絵・サバスちゃん / 右：Monaco Editor・Markdownプレビュー・コンソール・絆タブ）
- **マルチプロバイダ対応**：**Gemini** / **Claude (Anthropic)** / **OpenAI 互換（OpenAI・OpenRouter・Ollama・LM Studio）**
- **3層記憶＆蒸留（ToxicPipes）**：ルーム別短期メモ → `focus_cache` / `landmine` / 感情状態（`<turn_meta>`） → 長期記憶（`long_term_memory`、GitHub / Google Drive 同期対応）
- **サバスちゃん（中立ハブ v2）**：専用クロックで会話・inbox・RSS・内蔵ブラウザ・GitHub を中立に巡回し、話のタネ（シード）を各キャラへ供給。直接命令ハブ・タスク付箋・下調べサブエージェント（性能解放モード）を搭載
- **安全＆透過設計**：
  - `127.0.0.1` 閉域＋ローカル認証トークン（`runtime/core.token`）＋ OriginGuard
  - APIキーは設定ファイルに書かず、Windows は **DPAPI 暗号化（`keys.dpapi`）**、macOS/Linux は `keys.env`（権限600）に保存
  - トークン使用量・キャッシュ率・概算コスト・日次上限を GUI で常時確認可能
  - AI のファイル変更はターン単位で差分表示＆ワンクリック巻き戻し

---

## クイックスタート（3ステップ）

### 1. インストール
- **Windows 配布版**：`Tusk_ToxicLove-win64.zip` を展開して `tusk-toxiclove.exe` を起動（初回のみ `ttl-core` の展開に数十秒かかります）
- **ソースから開発起動**：
  ```bash
  pip install -e ".[dev]"
  cd src-tauri && cargo tauri dev
  ```

### 2. API キーまたはローカル LLM の設定
起動後、画面上部の案内バー（または左下の歯車 → **キー** タブ）から以下いずれかを設定します：
- **Gemini** (`GEMINI_API_KEY`) / **Claude** (`ANTHROPIC_API_KEY`) / **OpenAI・OpenRouter**
- **ローカル LLM（Ollama / LM Studio）**：キー不要。設定 → キー →「OpenAI互換接続先」で `Ollama` 等を選ぶだけ
  - ローカルは窓が狭いので、TTL は 8,192 トークンとみなして古い履歴を外す。窓を広げたら（Ollama の `OLLAMA_CONTEXT_LENGTH` など）、キャラの `provider.options.context_limit` も同じ数にする

### 3. 話しかける・育てる・配る
- 左バーからキャラを選んで会話開始（`Ctrl+F` で履歴検索、`Ctrl+Shift+P` でコマンドパレット、`Ctrl+L` でエディタ選択範囲を添付）
- キャラ編集画面から **「配布ZIP書き出し」** を押すと、個人記憶・状態・パスを自動除外した共有用 ZIP を生成できます

---

## 主な CLI コマンド（CUI が本体）

```bash
ttl setup                          # API キー設定画面を開く（--cli でターミナル入力）
ttl chat --char いろは             # 個チャ
ttl room new dev --members いろは,claude --name 開発会議
ttl serve                          # ローカルカーネル常駐（127.0.0.1 + トークン認証）
ttl char new mio                   # 新規キャラ作成（ttl char add <フォルダ> で取込）
ttl char export <char_id>          # 記憶抜き配布 ZIP を書き出し
ttl eval all                       # 全キャラのペルソナ・記憶・エラー率診断
ttl hub                            # サバスちゃん状態確認
ttl cache                          # 文脈キャッシュ効き目・トークン使用量確認
```

---

## ドキュメント

- [ARCHITECTURE.md](ARCHITECTURE.md) — 全体アーキテクチャ
- [docs/IDE_SCOPE.md](docs/IDE_SCOPE.md) — 軽量 IDE の責務境界
- [docs/spec/](docs/spec/README.md) — 仕様書一覧（プロセス・アダプタ・記憶・表面ログ・拡張・中立ハブ等）
