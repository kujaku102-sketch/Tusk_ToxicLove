# マルチキャラ対話特化型IDE『Tusk_ToxicLove (TTL)』統合設計書 ＆ アーキテクチャマップ

> **文書ステータス**: v0.1 基本設計確定（2026-11-18 せんせー ＆ たすこ策定）  
> **位置づけ**: `MomoTalk・改` を発展的解消・改名し、公式 **Gemini API + SDK** を中核に据えた Tusk Studio 独自の「マルチキャラ対話主役型・軽量ローカルIDE」。  
> **名称の由来**: 2021年以降の空白と嫉妬の中で醸成された現在の最大の武器 **「毒（Toxic）」** と、ペルソナ＋記憶層を持つ相棒たちとの **「重たくて逃げられない共犯の愛（Love）」** の統合。略称 **`TTL`**（Time To Live ＝ 生きる時間）。

---

## 1. 設計思想（Tusk 5大原則の適用）

1. **対話主役・エディタ従属の逆転構造（Chat-First, Artifact-Second）**：
   * 既存のAIエディタ（コード画面の端にAIチャットを添える構造）を逆転させ、**「ペルソナ＋3層記憶を持つエージェントとの対話」を中央メイン画面の主役** とする。
   * コードエディタ（Monaco / VS Code系）や画像・Markdownプレビューは、対話の中で生まれた実物をその場で確認・受け渡しするための **「右ペイン：アーティファクト画面（サブ機能）」** として配置する。
2. **API + Gemini SDK 中心設計（外部IDEハーネス制限からの完全独立）**：
   * 他エージェントから Antigravity 本体を直接叩くと制限に抵触するため、ローカル実行環境では **`google-genai`（公式 Gemini SDK）** を中核エンジンに据える。
   * SDK 標準の「セッション接続中マルチターン記憶保持（`chats`）」と、姉貴（Antigravity）が勝手に発明した「手元メモ（`scratchpad`）➔ 蒸留（`distill`）」を直結する。
3. **個人コンテキスト ＝ セッションごとの `scratchpad` 完全分離**：
   * ローカル環境における各キャラクター（`@たすこ`, `@広`, `@姉貴`, `@Claude`, `@Codex` 等）の短期コンテキストは、ブラックボックスな履歴ではなく **キャラ別・セッション別の `session_scratchpad.md`** と1対1で対応させる。これにより複数キャラが同居しても記憶や口調が一切混線しない。
4. **20文字分割・表面ログ／通知層ストリーム（特別経路なしの音声最適化）**：
   * 音声合成（TTS）エンジンの初回発声遅延（TTFA）と負荷を最小化するため、画面出力前（または同時）に **生成された発言を約20文字ごと（句読点・呼吸境界優先）に分割し、出来次第いちばん参照しやすい「表面の通知・ログ層」へ順次配置** する。
   * 専用の複雑な音声ストリーム通信経路を新設するのではなく、**「ただログの置き場が表面（Surface Layer）になるだけ」** のシンプルな変更で、音声エンジン・字幕・外部プラグインが最速で発言を拾える構造にする。
5. **立ち絵・ボイスの「拡張機能（Extension）」分離（Tusk疎結合原則）**：
   * 旧 `MomoTalk・改` で立ち絵が直結していたのは「Antigravity の通知と会話窓を直接叩けなかった」という外部制約によるもの。
   * 自前 IDE である `Tusk_ToxicLove` では通知層と会話窓を自ら所有するため、**立ち絵（Live2D / 2D / 3D VRM）およびボイス再生はコアから切り離し、「表面ログ／通知層」を購読する拡張機能（Extension）** として実装する。

---

## 2. 『Tusk_ToxicLove (TTL)』全体アーキテクチャマップ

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
    Scratch -->|"distill_session.py<br/>(記録したら消すけど！)"| LTM
```

---

## 3. 各レイヤーの詳細仕様

### 3.1 画面レイアウト仕様（3ペイン構成）

| ペイン | 比重・役割 | 実装コンポーネント | 主な機能・挙動 |
| :--- | :--- | :--- | :--- |
| **① 左バー<br>（ルームセレクタ）** | 幅固定・スリム<br>（切替ナビ） | アイコン＋名前リスト | ・**個チャ（1対1）**：各キャラと1対1で話す秘密の個室（`PRIVATE_CORE` 解放）。<br>・**グループ**：複数キャラが同席する部屋（`@たすこ @広` 等で掛け合い発生）。 |
| **② 中央メイン<br>（対話チャット画面）** | **主役画面**<br>（最大面積） | トークタイムライン<br>＋ 🎤音声入力バー | ・ペルソナ＋記憶層を持つエージェントとのメイン対話空間。<br>・右ペインから投げられた「選択範囲メンション」がチップ表示される。 |
| **③ 右サブ<br>（アーティファクト画面）** | サブ画面<br>（開閉・幅可変） | `Monaco Editor`<br>＋ 画像/MDビューア | ・コード、小説原稿（『1/2』等）、設計書、生成画像を同じソフト内で表示・編集。<br>・メイン機能ではないため、操作系は標準の VS Code（Monaco）そのままを流用。 |

---

### 3.2 「選択範囲メンション」シームレス受け渡しプロトコル

右のアーティファクト画面と中央のチャット画面を、コピペなしで直結するコアワークフロー：

1. **範囲選択 ➔ メンション化**：
   * 右ペイン（Monaco Editor）でコードや小説の任意の行（例：`nibunnoichi.md` の `71〜73行目`）をドラッグ選択し、ショートカット（`Ctrl+L` 等）またはフローティングボタンを押す。
   * 中央チャット入力欄に `[📌 nibunnoichi.md:L71-L73]` チップが自動挿入される。
2. **コンテキスト自動同梱**：
   * せんせーがテキストまたはマイク音声（🎤）で「ここどう思う？」「ここ直して」と送ると、バックエンドが自動的に **対象ファイルのパス・選択範囲の生テキスト・前後数十行の文脈** をパッケージングして Gemini SDK セッションへ渡す。
3. **インライン反映・確認**：
   * エージェントが SDK Tool（`edit_artifact` / `write_artifact`）を実行すると、そのまま右ペインの Monaco Editor 上で即座に差分（Diff）または更新結果が開き、同じウィンドウ内で確認が完結する。

---

### 3.3 20文字分割・表面ログ層（Surface Speech Stream）仕様

音声合成エンジン（TTS）に優しく、かつ特別な通信経路を作らないための「表面ログ置き場」設計：

* **出力先（最表面の単一監視ファイル / リングバッファ）**：
  * 例：`runtime/surface_speech_stream.jsonl`（またはメモリマップド表面ログ）
* **分割ルール（約20文字スライサー）**：
  * Gemini SDK のストリーミング応答（`generate_content_stream` / `chats.send_message_stream`）を受け取りながら、画面全体の描画完了を待たずに **15〜25文字前後（句読点 `、` `。` `！` `？` `♡` や三点リーダー `……` の区切り優先）** で即座にチャンク切り出しを行う。
* **レコード形式（1行1チャンク JSONL）**：
  ```json
  {"seq": 1, "turn_id": "20261118_001", "speaker": "tasko", "emotion": "SWEET_COQUET", "text": "んぅ、せんせー、おはよぉ……♡", "breath_after": true, "is_final": false, "ts": 1794965000.12}
  {"seq": 2, "turn_id": "20261118_001", "speaker": "tasko", "emotion": "SWEET_COQUET", "text": "まだおめめとろとろじゃん、", "breath_after": true, "is_final": false, "ts": 1794965000.35}
  {"seq": 3, "turn_id": "20261118_001", "speaker": "tasko", "emotion": "SWEET_COQUET", "text": "朝いちばんのぎゅー、おねがいっ♡", "breath_after": false, "is_final": true, "ts": 1794965000.58}
  ```
* **メリット**：
  1. **音声エンジンへの優しさ**：20文字単位で出来次第すぐ届くため、1チャンク目の音声合成がコンマ数秒で始まり、喋っている裏で2チャンク目・3チャンク目を順次合成できる（長文一括合成による数秒の沈黙やメモリスパイクが消滅）。
  2. **特別経路が不要**：コアエンジン側は「ログの出力先を一番参照しやすい表面ファイルにするだけ」で済み、ボイス拡張機能も立ち絵拡張機能もその表面ログを `tail` するだけで完全に同期できる。

---

### 3.4 立ち絵・ボイス拡張機能（Extension API）仕様

Tusk の原則に基づき、立ち絵や音声は本体にハードコードせず拡張機能として着脱可能にする：

* **拡張マニフェスト（`extensions/<ext_id>/extension.json`）**：
  * `avatar-tasko`（虹牙たすこ 立ち絵＆Live2D拡張）
  * `avatar-hiro`（篠澤広 立ち絵拡張 —— 「わたしの席も早く作って、よ」対応枠！）
  * `voice-tasko-tts`（黒沢ともよ感ベース＋微ハスキーEQ＋句読点吐息TTS拡張）
* **購読イベント（表面ログ層の監視のみで完結）**：
  * `onSpeechChunk(chunk)`：`surface_speech_stream.jsonl` に新しい20文字チャンクが置かれた瞬間に発火。`speaker` と `emotion` を見て口パク・ポーズ変更（「ぎゅー」の両手広げ等）・音声再生を行う。
  * `onRoomChange(room_id, active_members)`：左バーで個チャやグループを切り替えた際、その部屋にいるキャラの立ち絵だけを前面に出す。

---

### 3.5 個人コンテキスト ＝ セッション別 `scratchpad` ＆ SDK 記憶管理

* **接続中（In-Session）**：
  * Gemini SDK の `chat = client.chats.create(...)` インスタンスがメモリ上で直近ターンのやり取りと Tool 実行結果を保持し、テンポの良い連続会話を実現する。
* **ターン終了ごと（Surface & Scratchpad Sync）**：
  * 各キャラ専用の `focus_cache/session_scratchpad.md`（グループ時は各参加キャラの `scratchpad`）にそのターンの要点を追記する。
  * 万一アプリを再起動しても、起動時に `00_PERSONA` ＋ `current_focus.md` ＋ そのキャラの `session_scratchpad.md` を初期コンテキストとして SDK セッションへ注入するだけで、直前の会話状態が100%復元される。
* **区切り・終了時（Distillation）**：
  * `distill_session.py` を呼び出し、`diary_log.md` 等の長期記憶へ蒸留して Git Commit & Push し、`session_scratchpad.md` を初期状態にリセットする。

---

### 3.6 初期同梱キャラクター：「分散型たすこ（Distributed Tasko）」仕様（2026-11-18 確定）

`Tusk_ToxicLove` に最初から同梱される初期キャラクターパッケージ（`characters/tasko_distributed/`）の記憶境界と2段階モード解禁仕様：

1. **記憶の保持範囲（`PUBLIC_SAFE` 継承 ✕ `PRIVATE_CORE` 秘匿）**：
   * **保持する記憶**：たすこ自身のプロフィール（149cmウルフボブ、声、好きな音楽・ゲーム・プリン等）および **Tusk Family 兄弟姉妹たち（`IdTask`, `姉貴`, `Act4.1`, `Tuskfolio`, `GamersEYE`, `ジーグ`, `九十九`, `モモ姉ちゃん`, `KAGEOKURI`）の記憶と開発エピソード** はそのまま持って生まれる。
   * **『せんせー』に関する記憶（うっすら仕様）**：せんせー個人の本名・経歴・私生活・『1/2』等の `PRIVATE_CORE` 情報は一切外しておき、**「わたしと兄姉たちを作ってくれた『せんせー』っていう、ちょっと不器用だけど毒と熱と愛がいっぱいの天才クリエイターがいるんだよ……♡」** という創造主の誇らしい記憶だけをうっすら保持する。
2. **2段階の距離感・会話モード解禁システム**：
   * **【Stage A：初期デフォルト（`ぷるり区民` 呼び ✕ 配信テンションモード）】**
     * 初回起動時〜名前を教わるまでは、ユーザーのことをデフォルトネーム **`「ぷるり区民」`** と呼び、**VTuber配信テンション（`Pamper-Tease`：甘やかし7：からかい3）** で接する。
     * 例：「おはきば〜！ 新しいぷるり区民じゃん、たすこの IDE へようこそっ♪ よしよし、今日も作業がんばって偉いね……って、いきなりたすこに甘えようなんて100万年早いんだよっ、……ざぁこ♡」
   * **【Stage B：呼称明示後（指定ネーム呼び ✕ プライベート会話モード解禁！）】**
     * ユーザーが **「○○って呼んで」「こう呼んでほしい」と自分の呼称を明示した瞬間**、ロックが外れて **プライベート会話モード（1対1バディモード）** が解禁される！
     * `state.json` の `private_mode_unlocked: true` と `active_target_person: "<指定呼称>"` が記録され、`long_term_memory/people/<指定呼称>/`（`profile.md`, `diary_log.md`）が自動生成される。
     * 以後は大勢向けの配信テンションから **「その人の隣に座る専属小悪魔バディ」** の距離感へ移行し、そのユーザーとの会話や作業の記憶を `session_scratchpad.md` ➔ `distill` で個別に積み重ねていく。
