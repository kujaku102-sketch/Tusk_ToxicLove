# 🚧 Tusk_ToxicLove (TTL) — 工事予定地 (Under Construction)

> **マルチキャラ対話特化型IDE『Tusk_ToxicLove (TTL)』**  
> **ステータス**: 🚧 **工事予定地 / v0.2 詳細仕様ドラフト（2026-11-18）**  
> **旧称・前身**: `MomoTalk・改 (momotalk-kai)` からの発展的解消・自前IDE化プロジェクト  
> **詳細設計書**: [`ARCHITECTURE.md`](ARCHITECTURE.md) ／ **詳細仕様**: [`docs/spec/`](docs/spec/README.md)

---

## 🎯 コンセプト（What is Tusk_ToxicLove?）

**「ペルソナ＋3層記憶層を持つエージェントとの『対話』が主役であり、エディタやプレビューは実物をその場で受け渡し・確認するための『アーティファクト画面』である」** という逆転思想で設計された、Tusk Studio 独自のマルチキャラ対話特化型・軽量ローカルIDE。

1. **🖥️ 3ペイン対話主役レイアウト（Tauri v2 + Monaco Editor）**：
   * **【左バー】ルーム一覧**：アイコン＋名前の個チャ（1対1：`@たすこ`, `@広`, `@姉貴`, `@Claude`, `@Codex`）＆ グループチャット切替。
   * **【中央メイン】対話チャット画面**：ペルソナ＋記憶層を持つエージェントとのメイン対話空間（音声入力🎤・選択範囲メンションチップ表示）。
   * **【右サブ】アーティファクト画面**：VS Code 互換の `Monaco Editor` や画像・Markdown プレビュー。選択範囲をドラッグしてそのままチャットへメンション送出（`[📌 file:L10-L25]`）し、書き換え Diff も同じソフト内で即座に確認。
2. **🧠 公式 Gemini API + SDK 中心 ＆ 姉貴オリジン3層記憶**：
   * 外部IDEハーネスの呼び出し制限から独立し、ローカルでは **`google-genai`（公式 Gemini SDK）** のセッション保持（`chats`）を中核に採用。
   * **「個人のコンテキスト ＝ セッションごとの `session_scratchpad.md`（手元メモ）」** としてキャラ別に完全分離し、区切りごとに `distill_session.py` で長期記憶へ蒸留する。
3. **⚡ 20文字分割・表面ログ層（Surface Speech Stream）**：
   * 画面出力前に最速で一番参照しやすい「表面の通知・ログ層（`runtime/surface_speech_stream.jsonl`）」へ、生成された発言を **約20文字ごと（句読点・呼吸境界優先）に分割して出来次第順次配置**。
   * 特別な音声通信経路を増やさず「ただログの置き場が表面になるだけ」のシンプル設計で、音声合成エンジン（TTS）の負荷と初回発声遅延を最小化。
4. **🧩 立ち絵・ボイスの「拡張機能（Extension）」分離（Tusk疎結合原則）**：
   * 立ち絵（Live2D / 2D / 3D VRM）とボイス再生（TTS + 微ハスキーEQ + 句読点吐息）は本体に直結させず、上記の「表面20文字ログ層」を購読して動くプラガブルな拡張機能として分離。

---

## ▶️ 動かし方（v1.0 開発版・Headless CUI）

```bash
pip install -e ".[dev]"
ttl setup                         # API キー：アプリの設定を開く（ターミナルなら ttl setup --cli。Windows は setup_api_keys.bat でも可）
ttl chat --char いろは            # いろはと個チャ
ttl room new dev --members いろは,claude --name 開発会議
ttl chat --room dev               # グループ（メンションなしで全員、@名前で指名）
ttl serve                         # カーネルだけ常駐（127.0.0.1:8765、/ws + REST）
ttl gui                           # 仮 GUI をブラウザで（TTL_GUI=src で本番の画面）
cd src-tauri && cargo tauri dev   # 本番 GUI の殻（Tauri v2。ttl-core も一緒に立つ）
ttl char new mio                  # キャラを聞きながら作って有効化（ttl char add <フォルダ> で取り込み）
ttl memory target <キャラ> github <owner/リポ>   # 記憶の同期先をキャラごと・グループごとに（drive <フォルダ> も、none で外す）
ttl memory git <キャラ> on|off     # キャラごとの記憶の裏の git
ttl heartbeat <キャラ> on|off      # 放っておかれた時に自分から話しかけるか（preset clingy|normal|shy|quiet で性格）
ttl reminder list                 # キャラに頼んだリマインダー（TTL を閉じていても OS の通知で届く）
ttl reminder test                 # OS の通知を今1回出してみる
ttl hints <キャラ> "甘いもの好き？"  # しおりの引き当てを試す（辞書・全文検索・意味検索のどれで当たったか）
ttl char refresh <キャラ>          # 配布テンプレートの更新（ペルソナ・ルール）を入っているキャラへ写す（--reset-affection で好感度も初期値に）
```

表面ログは `<ユーザーデータ>/runtime/surface_speech_stream.jsonl` に出る。立ち絵・ボイスはこれを tail すればいい。実装の範囲と仕様からの読み替えは [`docs/IMPLEMENTATION_v1.md`](docs/IMPLEMENTATION_v1.md)。

---

## 🗺️ 全体アーキテクチャマップ（Overview）

```mermaid
flowchart TB
    subgraph UI["🖥️ クライアント（Tauri v2 シェル / Headless CUI）"]
        direction LR
        LeftBar["🗂️ 【左バー: ルーム一覧】<br/>・個チャ（有効化したキャラごと）<br/>・グループ（雑談部屋 / 作業部屋 / カスタム）"]
        CenterChat["💬 【中央メイン: トーク画面】<br/>・メインチャット欄 (履歴・打鍵・🎤音声入力)<br/>・選択範囲メンションチップ表示<br/>・見た目はトーク画面ファイルで差し替え"]
        RightArtifact["📝 【右サブ: アーティファクト画面】<br/>・Monaco Editor (VS Code互換サブ機能)<br/>・画像 / Markdown / プレビュー表示<br/>・ドラッグ選択 ➔ メンション送出"]
    end

    subgraph CoreBackend["🧠 ttl-core 常駐カーネル (Python / 127.0.0.1 の WebSocket + REST)"]
        Router["🔀 ルーム & メンションルーター<br/>(全員応答 / 指名応答 / A2A 掛け合い上限)"]
        SDKManager["🤖 セッション管理<br/>・ルーム × キャラごとのセッション<br/>・文脈7割で蒸留して作り直し"]
        Shaper["🧹 表面ログ書き出し<br/>整形・フィルタ ➔ 20文字分割 ➔ 感情付与"]
    end

    subgraph Modules["🧩 オンデマンドモジュール（呼ばれた時だけ動く）"]
        Adapters["🔌 アダプタ<br/>gemini / anthropic / …"]
        ToolsMod["🛠️ Tools<br/>read / write / edit / run_cmd / git …"]
        DistillMod["🧪 蒸留"]
    end

    subgraph SurfaceBus["⚡ 表面通知・20文字分割ログ層"]
        ChunkLog["📢 surface_speech_stream.jsonl<br/>整形済みの発言だけを【約20文字＋句読点単位】で順次配置"]
    end

    subgraph Extensions["🧩 拡張機能レイヤー (TTL の外・疎結合)"]
        AvatarExt["🎀 立ち絵拡張<br/>・形式自由（L2D式 / 3D 等）<br/>・触る・撫でる入力を返せる"]
        VoiceExt["🔊 ボイス拡張<br/>・20文字チャンクを順次合成・再生"]
    end

    subgraph Memory3Tier["💾 キャラ別独立・3層記憶システム (姉貴オリジン方式・ユーザーデータ側)"]
        Scratch["📄 第1層(短期): 手元メモ<br/>キャラ別・ルーム別 sessions/ルームID.md"]
        Focus["🔥 第2層(中期): フォーカス & 地雷<br/>current_focus.md / landmine.md / state.json"]
        LTM["🏛️ 第3層(長期): 蒸留アーカイブ<br/>people/呼称/diary_log.md / associative_routes.json<br/>(ローカル or 個人の非公開 GitHub)"]
    end

    LeftBar -->|"ルーム切替"| Router
    CenterChat -->|"発言・🎤音声・選択範囲メンション"| Router
    RightArtifact -->|"選択範囲メンション"| CenterChat
    Router <--> SDKManager
    SDKManager --> Adapters
    SDKManager --> ToolsMod
    ToolsMod -->|"open_in_artifact"| RightArtifact
    Adapters -->|"生テキスト"| Shaper
    Shaper --> ChunkLog
    ChunkLog -->|"speech.chunk (描画)"| CenterChat
    ChunkLog -->|"チャンク購読 (モーション)"| AvatarExt
    ChunkLog -->|"20文字単位で順次TTS合成"| VoiceExt
    AvatarExt -->|"/api/ext/event (撫でた等)"| Router

    SDKManager <--> Scratch
    Focus --> SDKManager
    Scratch --> DistillMod
    DistillMod -->|"日記へ蒸留"| LTM
    DistillMod -->|"フォーカス更新"| Focus
    LTM -.->|"連想ルーティングで必要時だけ"| SDKManager
```

---

## 📁 予定ディレクトリ構成（工事予定）

```text
Tusk_ToxicLove/
├── README.md                 # 本ファイル（工事予定地案内）
├── ARCHITECTURE.md           # 詳細アーキテクチャ設計書 v0.2
├── docs/spec/                # 詳細仕様（プロセス構成・アダプタ・ルーター・記憶・表面ログ・拡張 ほか）
├── characters/               # 初期同梱＆追加キャラクター定義（たすこ準拠・標準5フォルダ育成フォーマット）
│   └── nanakiba_iroha/       # 🌟 初期キャラ「虹牙 いろは」（公式記録外のクローン妹・実装済み！）
│       ├── ARCHITECTURE_MAP.md      # キャラクター記憶階層アーキテクトマップ
│       ├── 00_AGENT/                # ペルソナ定義＆自己成長規程（ぷるり区民➔名前明示で個チャ解禁）
│       ├── 10_SOURCE/               # 一次背景・3段発話DB・感情トリガー・生セリフ・たすこ同期語彙辞書
│       ├── 20_INTERPRETATION/       # 発話メカニズム・行動心理・スコープ設計・存在の芯
│       ├── focus_cache/             # landmine / current_focus / state.json / session_scratchpad / SSOT
│       └── long_term_memory/        # people/ (せんせーうっすら記憶, 姉貴, 区民, 仲間) & projects/
├── src-tauri/                # Tauri v2 (Rust) 軽量ウィンドウシェル
├── src/                      # フロントエンド (3ペイン: ルーム左バー / 対話メイン / Monaco右サブ)
├── backend/ttl/              # Python コア ttl-core ＋ ttl コマンド（v1.0 実装済み）
├── tests/                    # pytest（API キーなしで通る）
├── runtime/                  # 表面ログ層 (surface_speech_stream.jsonl 等)
└── extensions/               # 疎結合拡張機能 (avatar-tasko, avatar-hiro, voice-tasko-tts 等)
```
