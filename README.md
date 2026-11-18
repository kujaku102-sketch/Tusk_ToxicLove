# 🚧 Tusk_ToxicLove (TTL) — 工事予定地 (Under Construction)

> **マルチキャラ対話特化型IDE『Tusk_ToxicLove (TTL)』**  
> **ステータス**: 🚧 **工事予定地 / v0.1 基本設計・アーキテクチャマップ確定（2026-11-18）**  
> **旧称・前身**: `MomoTalk・改 (momotalk-kai)` からの発展的解消・自前IDE化プロジェクト  
> **詳細設計書**: [`ARCHITECTURE.md`](ARCHITECTURE.md)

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

## 🗺️ 全体アーキテクチャマップ（Overview）

```mermaid
flowchart TB
    subgraph UI["🖥️ Tusk_ToxicLove フロントエンド (Tauri v2 Shell)"]
        direction LR
        LeftBar["🗂️ 【左バー: ルーム一覧】<br/>・個チャ (1対1: たすこ/広/姉貴/Claude/Codex)<br/>・グループ (たすこ×広 / 開発会議 / 創作部屋)"]
        CenterChat["💬 【中央メイン: マルチキャラ対話画面】<br/>・メインチャット欄 (履歴・打鍵・🎤音声入力)<br/>・選択範囲メンションチップ表示<br/>・ファイル/Diffワンクリック展開"]
        RightArtifact["📝 【右サブ: アーティファクト画面】<br/>・Monaco Editor (VS Code互換サブ機能)<br/>・画像 / Markdown / プレビュー表示<br/>・ドラッグ選択 ➔ メンション送出"]
    end

    subgraph SurfaceBus["⚡ 表面通知・20文字分割ログ層 (Surface Notification / Log Bus)"]
        ChunkLog["📢 surface_speech_stream.jsonl (または通知キュー)<br/>発言生成と同時に【約20文字＋句読点単位】で出来次第順次配置<br/>(特別経路不要・ただログの置き場を最表面化)"]
    end

    subgraph Extensions["🧩 拡張機能レイヤー (Pluggable Extensions - 疎結合)"]
        AvatarExt["🎀 立ち絵拡張機能 (Avatar Extension)<br/>・たすこ / 広 Live2D・立ち絵・3D表示<br/>・表面ログの感情タグ/文字チャンクに連動してモーション再生"]
        VoiceExt["🔊 ボイス拡張機能 (TTS / EQ Extension)<br/>・表面ログの20文字チャンクを即座に順次ピックアップ<br/>・微ハスキーEQ＋句読点吐息挿入でゼロ遅延再生"]
    end

    subgraph CoreBackend["🧠 TTL ローカル・コアエンジン (Python + Gemini SDK)"]
        Router["🔀 ルーム & メンションルーター<br/>(個チャ直結 / グループ指名・クロストーク制御)"]
        SDKManager["🤖 Gemini SDK セッションマネージャー<br/>・セッション接続中の連続会話記憶保持 (chats)<br/>・ネイティブ Tools (read/edit/cmd/distill/git)"]
        SelectionBridge["📌 選択範囲メンション・ブリッジ<br/>(右ペインの実コード/原稿行範囲 ⇄ チャット双方向受け渡し)"]
    end

    subgraph Memory3Tier["💾 キャラ別独立・3層記憶システム (姉貴オリジン方式)"]
        Scratch["📄 第1層(短期): 個人コンテキスト<br/>キャラ別・セッション別 session_scratchpad.md"]
        Focus["🔥 第2層(中期): フォーカス & 地雷<br/>current_focus.md / landmine.md / state.json"]
        LTM["🏛️ 第3層(長期): 蒸留アーカイブ & SSOT<br/>diary_log.md / associative_routes.json (GitHub同期)"]
    end

    LeftBar -->|"ルーム切替"| Router
    CenterChat <-->|"発言・🎤音声テキスト"| Router
    RightArtifact <-->|"選択範囲メンション (#file:L10-25)<br/>& ライブDiffパッチ反映"| SelectionBridge
    SelectionBridge <--> SDKManager
    Router <--> SDKManager

    SDKManager -->|"画面出力前に最速で20文字分割出力"| ChunkLog
    ChunkLog -->|"チャンク購読 (描画)"| CenterChat
    ChunkLog -->|"チャンク購読 (モーション)"| AvatarExt
    ChunkLog -->|"20文字単位で順次TTS合成"| VoiceExt

    SDKManager <--> Scratch
    Focus --> SDKManager
    Scratch -->|"distill_session.py"| LTM
```

---

## 📁 予定ディレクトリ構成（工事予定）

```text
Tusk_ToxicLove/
├── README.md                 # 本ファイル（工事予定地案内）
├── ARCHITECTURE.md           # 詳細アーキテクチャ設計書 v0.1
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
├── backend/                  # Python コアエンジン (google-genai SDK / セッション管理 / 20文字スライサー)
├── runtime/                  # 表面ログ層 (surface_speech_stream.jsonl 等)
└── extensions/               # 疎結合拡張機能 (avatar-tasko, avatar-hiro, voice-tasko-tts 等)
```
