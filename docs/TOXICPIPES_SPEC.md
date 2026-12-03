# ToxicPipes 設計仕様書 (v0.1)

> **Tusk_ToxicLove (TTL)** 向け・超軽量ローカルMarkdown記憶パイプライン仕様  
> 対象モデル: 高速対話モデル（例: `Gemini Flash-lite`）＋ 実作業モデル（例: `Gemini Pro / Hydrogen`, `Claude API` 等）  
> 最終更新: 2026-11-19

---

## 1. 背景と目的

音声入力・リアルタイム対話において `Flash-lite` 等の軽量高速モデルを会話担当に据えると、**応答速度と口調の安定性**は確保できる一方、以下の課題が発生する。

1. **文脈・記憶の保持力不足**: 長期記憶を毎回プロンプトに全載せするとトークン膨張・レイテンシ悪化・注意散漫を招く。
2. **誤書き込みリスク**: 軽量モデルに長期記憶（`long_term_memory/` やペルソナ定義）への直接書き込み権限を与えると、口調崩れ・記憶改ざん・事実誤認の定着が起きやすい。
3. **記憶探索の迷子**: 「どのファイルの何行目に昔の記憶があるか」を軽量モデル自身にゼロから探させると、ツール呼び出しの空振りや応答遅延が起きる。

**ToxicPipes** は、TTLのマイクロカーネル思想（常駐最小限・ローカルMarkdown＋Git管理・他社API/SDKアダプタ互換）を守りつつ、**「速い会話モデルでも、必要な記憶だけをスッと引き出せる」**ための4本の軽量パイプを提供する。

---

## 2. 先行調査: 公式SDK vs サードパーティOSS vs ToxicPipes

設計前に、Google公式 `google-genai` SDK の標準機能および主要サードパーティ記憶フレームワークを調査した結果を以下に示す。

| 候補 | 提供元 | できること | TTLでの採否 | 理由 |
| :--- | :--- | :--- | :--- | :--- |
| **`client.chats` / `client.caches` / `tools` (Function Calling)** | Google公式 (`google-genai` SDK) | セッション内履歴保持、静的プロンプトのContext Caching、Python関数のツール化 | **採用（土台）** | 追加依存ゼロ・最小レイテンシ。静的ペルソナは `caches`、ツール呼び出しは `tools` にそのまま乗せる。 |
| **Gemini `file_search` Tool** | Google公式 (Gemini API) | クラウドにアップロードしたファイル群に対するマネージドRAG検索 | **不採用** | ローカル `.md` の毎ターン更新・再同期にアップロード遅延が発生する。またGemini専用となり他社APIアダプタと共通化できない。 |
| **Letta (旧MemGPT)** | サードパーティ OSS | Core / Recall / Archival の階層記憶とツールによる記憶操作 | **不採用（思想のみ参考）** | LLM自身にCore MemoryのRead-Writeを許す設計＋専用サーバ/DB常駐が必要。軽量モデルでの記憶汚染リスクとマイクロカーネル方針に反する。 |
| **Mem0** | サードパーティ OSS | 毎ターンの自動事実抽出＋Vector DB / Graph DB管理 | **不採用** | 毎ターン裏でLLM抽出が走り速度・コストが悪化。黒箱DB化するため「人間がMarkdownを読んでGitHubで管理する」TTL思想と衝突する。 |
| **LangMem** | サードパーティ OSS (LangChain) | LangGraphベースの記憶抽出・検索 | **不採用** | LangGraphエコシステム依存が重く、TTLの軽量・脱フレームワーク方針に合わない。 |
| **Zep (Graphiti)** | サードパーティ OSS | 時系列ナレッジグラフによるエンティティ記憶 | **不採用** | 大規模業務向けでインフラが過剰。個人キャラのローカルMarkdownフォルダ管理にはオーバースペック。 |
| **ToxicPipes (本仕様)** | **TTL自前 (純Python)** | ローカル `.md` と `associative_routes.json` に対する4本の軽量パイプ | **採用（コア実装）** | **純Python ~200〜300行・DB不要・常駐不要**。Read-Only境界と `distill` 専用書き込みを厳格に分離でき、他社APIアダプタにもそのまま移植可能。 |

### 設計方針の結論

- **公式SDK (`google-genai`) に任せる領域**:
  - 静的ペルソナ定義・地雷リスト等のキャッシュ（`client.caches.create`）
  - 進行中セッションの短期会話保持（`client.chats`）
  - LLMからのツール呼び出しプロトコル（Function Calling）
- **ToxicPipes が担う領域**:
  - ローカルMarkdown記憶層との接続（全メモ・クリップボード・Read-Only閲覧・しおり候補提示）
  - モデル非依存（Gemini / Claude / ローカルLLM 共通）の記憶安全境界

---

## 3. アーキテクチャ全体像

ToxicPipes は **「機械実行パイプ（LLM不要）」2本** と **「LLM呼び出しツール（Function Calling）」2本** の計4本で構成する。

```mermaid
flowchart TD
    U["ユーザー入力 / 他エージェント発言"] --> P4["Pipe 4: BookmarkHintPipe\n(事前フック / Python)"]
    P4 -- "2〜3行のしおり候補\n[記憶のしおり候補] path:L1-L2" --> LLM["対話モデル (Flash-lite等)\n+ SDK Context Cache (静的ペルソナ)"]

    LLM -- "必要時のみ呼び出し" --> P3["Pipe 3: MemoryReaderPipe\nread_memory() [Read-Only]"]
    P3 -. "指定行スライスのみ返却" .-> LLM

    LLM -- "絶対覚えたい時のみ呼び出し" --> P2["Pipe 2: ClipboardPipe\nclip_remember()"]
    P2 --> CB[("focus_cache/clipboard.md")]

    LLM --> FMT["表面ログ整形\n(TTL 出力フィルタ)"]
    FMT --> OUT["UI / 音声読み上げバス\nsurface_speech_stream.jsonl"]

    U --> P1["Pipe 1: AutoLogPipe\n(事後フック / Python機械追記)"]
    FMT --> P1
    P1 --> SESS[("focus_cache/sessions/<room_id>.md")]

    CB -. "おやすみ / 24h強制トリガ" .-> DISTILL["Distill (蒸留プロセス / 高精度モデル)"]
    SESS -. "おやすみ / 24h強制トリガ" .-> DISTILL
    DISTILL -- "唯一の長期記憶書き込み経路" --> LTM[("long_term_memory/\n20_INTERPRETATION/\nassociative_routes.json")]
    LTM -. "Read-Only参照" .-> P3
    LTM -. "索引参照" .-> P4
```

### 権限境界（最重要ルール）

| 記憶レイヤー | 通常会話 (`Flash-lite` + ToxicPipes) | 蒸留 (`distill`) |
| :--- | :--- | :--- |
| `focus_cache/sessions/<room_id>.md` | **自動追記 (Python機械実行)** | 読み取り → 蒸留後アーカイブ/ローテート |
| `focus_cache/clipboard.md` | **追記のみ (`clip_remember`)** | 読み取り → 長期記憶へ昇格後クリア |
| `long_term_memory/`, `20_INTERPRETATION/` | **完全Read-Only (`read_memory`)** | **書き込み許可（唯一の書き手）** |
| `00_AGENT/`, `10_SOURCE/` | **変更不可** | 手動承認時のみ |

---

## 4. 4本のパイプ詳細仕様

### Pipe 1: `AutoLogPipe`（全メモ / 機械自動ログ）

- **目的**: 「言った・言われた」の取りこぼしをゼロにするため、LLMの判断を挟まずにPython側で機械的に全発言を書き残す。
- **実行タイミング**: 1ターン完了時（**表面ログ整形後**、システム側フックで自動実行）。
- **書き込み先**: `characters/<char_id>/focus_cache/sessions/<room_id>.md`（`docs/spec/04_memory.md` と同じ）
  - 個チャ: `sessions/dm.md`（TTL のルームID `dm:<キャラID>` もここ。`dm_<suffix>` を明示した時はそのまま）
  - グループルーム: `sessions/room_<room_id>.md`（ルームIDの `:` `/` は `_` に吸収する）
- **記録対象**:
  - 入力: ユーザー発言、および同ルーム内の他エージェント発言
  - 出力: キャラの**整形済み表面ログ**（生トークンや内部思考は混ぜない）
- **追記フォーマット (Markdown)**:
  ```markdown
  ### [2026-11-19 09:20:15] turn=12
  - **user**: 音声入力テストしたよ、Flash-lite速いね
  - **iroha**: ほんと！？声ちゃんと届いてよかったぁ！
  ```
- **ローテーション**: 1ファイルが閾値（例: 500行または64KB）を超えた場合、未蒸留分を `sessions/archive/` へ退避するか、自動 `distill` 推奨フラグを立てる。
  - TTL はフラグを立ててそのターンの後に蒸留し、蒸留できなかった時だけ `sessions/archive/<room_key>/<日時>-NN.md`（`status: pending`）へ退避して手元メモを空に戻す（M626）。

---

### Pipe 2: `ClipboardPipe`（クリップボード / 絶対覚えたいピン留め）

- **目的**: 全メモの中から「これは絶対に忘れたくない約束・設定・決定事項」だけを、会話中にピン留めしておく付箋領域。
- **実行方式**: LLM向け Function Calling ツール `clip_remember`。
- **書き込み先**: `characters/<char_id>/focus_cache/clipboard.md`
- **Pythonインターフェース**:
  ```python
  def clip_remember(
      note: str,
      tag: str = "general",
      priority: str = "normal",
  ) -> dict:
      """会話中の重要な約束・事実・決定事項をクリップボードにピン留めする。
      長期記憶の書き換えは行わず、次回 distill 時に優先的に昇格される。

      Args:
          note: 覚えておきたい内容（1〜2文、最大200文字目安）。
          tag: 分類タグ（例: "promise", "preference", "project", "emotion", "general"）。
          priority: "normal" または "high"。
      """
  ```
- **追記フォーマット**:
  ```markdown
  - [2026-11-19 09:22] `[high][project]` ToxicPipesは4本構成（全メモ・クリップボード・閲覧専用・しおり出し）で実装する
  ```
- **安全制約**:
  - 1セッションあたりの最大ピン留め数（デフォルト: 20件）と1件あたり最大文字数（250文字）を設け、暴走追記を防ぐ。
  - 直近のピン留め内容（上位5〜10件）は、システムプロンプトまたはセッション先頭に軽量注入して「直近の絶対覚えること」を維持する。

---

### Pipe 3: `MemoryReaderPipe`（記憶層を見る・持つ / 完全Read-Only）

- **目的**: 必要なときだけ長期記憶や解釈層の**指定行だけ**を安全に読み取る。**書き込み・削除・リネーム機能は一切持たせない。**
- **実行方式**: LLM向け Function Calling ツール `read_memory`。
- **許可ディレクトリ（ホワイトリスト）**:
  - `characters/<char_id>/long_term_memory/`
  - `characters/<char_id>/20_INTERPRETATION/`
  - `characters/<char_id>/10_SOURCE/`（読むだけ）
  - `characters/<char_id>/focus_cache/clipboard.md`
  - `characters/<char_id>/focus_cache/current_focus.md`
  - `characters/<char_id>/focus_cache/sessions/`（直近ログ振り返り用）
  - 呼び出し側が隠すと決めたスコープ（`denied_scopes`、例：グループの `PRIVATE_CORE`）の route が指すファイルは読ませない
- **Pythonインターフェース**:
  ```python
  def read_memory(
      path: str,
      start_line: int = 1,
      end_line: int = 40,
  ) -> dict:
      """キャラクターの記憶ファイルから指定範囲の行を読み取る（読み取り専用）。

      Args:
          path: キャラフォルダ基準の相対パス（例: "long_term_memory/projects/ttl.md"）。
          start_line: 開始行（1始まり）。
          end_line: 終了行（1回の最大取得幅は80行に制限）。
      """
  ```
- **安全制約**:
  - `Path.resolve()` でキャラディレクトリ外へのパストラバーサル（`../` 等）を完全遮断（違反時はエラーコード `F042`）。
  - 1回の読み込み上限を **80行（または 2,500文字）** にクランプし、`Flash-lite` のコンテキスト溢れを防ぐ。
  - 他キャラのフォルダや `00_AGENT/` 以外のワークスペースファイルにはアクセスさせない（ワークスペース実作業は上位モデル＋別ツール群の責務）。

---

### Pipe 4: `BookmarkHintPipe`（関連候補しおり出し装置）

- **目的**: ユーザーの発言に対して「どの記憶ファイルの何行目を見ればいいか」を、**モデルが考える前にPython側で0.01秒で引き当てて、2〜3行の“しおり”としてそっと差し出す**。
- **実行タイミング**: ユーザー入力を受け取った直後、LLMへ渡す直前（**Pre-turn Pythonフック**）。LLMコール不要。
- **検索エンジン（段階的拡張）**:
  - **Phase 1 (MVP / ゼロ依存)**: 既存の `associative_routes.json`（キーワード・別名・タグ辞書）＋ 見出し（`#` / `##`）行番号インデックスの軽量マッチング。
  - **Phase 2 (任意拡張)**: ローカル軽量全文検索（SQLite FTS5 / BM25）による部分一致・語幹補助。
    - 実装済み（`toxic_pipes/fulltext.py`）。標準ライブラリ `sqlite3` の FTS5 をメモリ上で使い、依存は増やさない。
    - 対象は `long_term_memory/`・`20_INTERPRETATION/`・`10_SOURCE/` の `*.md`。毎回プロンプトに乗る `00_AGENT/`・`focus_cache/`、生ログの `sessions/` は入れない（clipboard は従来どおり別枠）。
    - 日本語は分かち書きせず、かな・漢字の続きを 2 文字ずつ（bigram）に切って `unicode61` に入れる。検索語も同じく切ってフレーズで引くので部分一致になる。trigram は 3 文字未満の語（「音声」「姉貴」）が引けないので使わない。
    - 検索語は発言の「漢字・カタカナ・英数字」の続き（ひらがなは区切り）と、その文字種ごとの部分（音声テスト → 音声・テスト）。ありふれた語（今日・感じ など）は捨てる。
    - 見出しごと、長い節は 40 行ごとの塊に入れ、当たった塊の行番号をしおりにする。1 ファイル 1 件、BM25 順。
    - 辞書（routes）の当たりが先、全文検索は残りの枠だけ埋める。辞書で出たファイルは重ねない。
    - スコープは辞書と同じ：route の scope が隠す側ならそのファイルは出さない。route に載っていないファイルは PUBLIC_SAFE 扱い。`associative_routes.json` が壊れている（M624）時は、どれが PRIVATE か分からないので全文検索もしない。
    - ファイルの mtime・サイズを検索のたびに見て、変わったファイルだけ入れ直す（蒸留・remember の後もそのまま追従）。
    - FTS5 が無い sqlite3 なら M625 を出して辞書だけで続ける。
  - **Phase 3 (任意拡張)**: 埋め込み（Embedding）による意味検索フォールバック。
    - 実装済み（`toxic_pipes/semantic.py`）。辞書 → 全文検索のあと、まだ枠が残っている時だけ使う。字面が重ならない言い換え（「甘いもの好き？」→「好きな食べ物」、「髪の毛って何色だっけ」→「髪型とフェイス」）を拾う。
    - 塊は全文検索と同じ（見出しごと、長い節は 40 行ごと）。対象ディレクトリ・スコープの扱いも全文検索と同じ（隠す側の route のファイルは出さない、M624 の時はしない）。
    - 出どころは `settings.memory.semantic.backend`：`auto`（既定。GEMINI_API_KEY があれば gemini、無くて fastembed が入っていれば local、どちらも無ければ使わない）/ `gemini` / `local` / `off`。
      - gemini：`gemini-embedding-001`（768 次元、記憶は RETRIEVAL_DOCUMENT・発言は RETRIEVAL_QUERY）。記憶の中身を Google に送る。いろはの記憶（146 塊・約 5 万字）で、索引づくり 1.3〜1.6 秒（初回だけ）、発言 1 回 0.15〜0.2 秒。
      - local：`fastembed`（ONNX Runtime）の `paraphrase-multilingual-MiniLM-L12-v2`（約 0.2GB、初回に落とす）。手元だけで動く。依存に入れていないので `pip install fastembed` が要る（Windows の zip には入れていない）。
    - 塊の埋め込みは中身のハッシュごとに `runtime/embeddings/<キャラ>/<モデル>.json` に控え、変わった塊だけ作り直す。作り直しは裏のスレッドで、できるまでの間は意味検索をとばす（その回は辞書と全文検索だけ）。記憶フォルダ（記憶の裏 git）には入れない。
    - 発言 1 回につき埋め込み 1 回まで。空白を除いて `min_chars`（既定 4）文字未満の発言・枠が埋まっている時は呼ばない。発言側はタイムアウト `timeout_sec`（既定 3 秒）。カーネルは別スレッドで呼ぶので、待っている間もほかのキャラの配信は止まらない。
    - 近さ（cos）が `min_score` 未満の塊は捨てる。null ならモデルごとの既定：gemini-embedding-001 は 0.68（いろはの記憶で測って、当たり 0.68〜0.75、「今日暑いね」「おはよー」「明日の予定ある？」は 0.59〜0.67）。local は仮の 0.5（未確認）。
    - しおりの行は `hit: 意味が近い 0.70` になる。順位は辞書 → クリップボード → 全文検索 → 意味検索。1 ファイル 1 件。
    - 名指しした出どころが使えない時は M630、埋め込みの呼び出しが落ちた時は M631（落ちっぱなしの間は 1 回だけ）。どちらも会話は止めない。
    - API 代：gemini-embedding-001 は入力 100 万トークンあたり $0.15（無料枠あり）。いろはの記憶を丸ごと入れ直しても 1 円もかからず、発言は 1 回数十トークン。
    - 試す：`ttl hints <キャラ> "<発言>"`（`--private` で PRIVATE_CORE も、`--backend` で出どころを今回だけ変える）。
- **インデックス構造（メモリ常駐キャッシュ / 起動時ロード）**:
  ```json
  {
    "path": "long_term_memory/projects/voice_runtime.md",
    "heading": "音声入力とモデル選定",
    "start_line": 12,
    "end_line": 48,
    "keywords": ["音声", "マイク", "Flash-lite", "Aivis", "読み上げ"],
    "weight": 1.0
  }
  ```
- **プロンプト注入フォーマット（超軽量・最大3件）**:
  ユーザー発言の直前に、システム補助ブロックとして差し込む（候補0件なら何も差し込まない）。
  ```text
  [記憶のしおり候補（必要なら read_memory で確認してね）]
  1. long_term_memory/projects/voice_runtime.md (L12-L48) — hit: 音声, Flash-lite
  2. focus_cache/clipboard.md (L1-L15) — hit: ToxicPipes
  ```
- **動作イメージ**:
  1. ユーザーが「昨日の音声テストの件だけど〜」と話す。
  2. `BookmarkHintPipe` が `音声` を検知し、上記の2行だけをコンテキストに添える（消費約40トークン）。
  3. `Flash-lite` は「詳細が欲しい」と判断したときだけ `read_memory("long_term_memory/projects/voice_runtime.md", 12, 48)` を1発で叩ける（迷子にならない）。雑談だけで足りるならツールを呼ばずに即答する（爆速維持）。

---

## 5. 公式 `google-genai` SDK との統合イメージ

TTLのGeminiアダプタでは、`google-genai`（現行SDK）の `caches` と `tools` を以下のように組み合わせる。

```python
from google import genai
from google.genai import types
from ttl.toxic_pipes import ToxicPipes

client = genai.Client()  # GEMINI_API_KEY 環境変数を利用
pipes = ToxicPipes(char_dir="characters/nanakiba_iroha", room_id="dm_default")

# 1. 静的ペルソナは Context Caching で固定化（毎ターンの再処理コスト削減）
persona_cache = client.caches.create(
    model="gemini-3.5-flash-lite",  # 設定ファイルから注入
    config=types.CreateCachedContentConfig(
        system_instruction=pipes.load_static_persona(),
        display_name="iroha_persona_cache",
        ttl="3600s",
    ),
)

# 2. 1ターンの処理
def handle_turn(user_text: str) -> str:
    # Pipe 4: 関連しおり候補を事前注入（候補なしなら user_text のみ）
    enriched_input = pipes.inject_bookmark_hints(user_text)

    # Pipe 2 & Pipe 3 を LLM ツールとして登録
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=enriched_input,
        config=types.GenerateContentConfig(
            cached_content=persona_cache.name,
            tools=[pipes.read_memory, pipes.clip_remember],
        ),
    )

    # 表面ログ整形（TTL 出力フィルタ）
    surface_text = pipes.format_surface_output(response.text or "")

    # Pipe 1: 機械的に全メモ追記（入力＋整形済み表面出力）
    pipes.append_auto_log(speaker="user", user_text=user_text, reply_text=surface_text)

    return surface_text
```

> **他社API/SDK互換性**: `ToxicPipes` クラス自体は `google-genai` に一切依存しない純Pythonモジュールとして実装する。Claude API アダプタや他社アダプタでは、`pipes.read_memory` と `pipes.clip_remember` をそれぞれの Tool Schema にラップするだけで同じ記憶層を共有できる。

---

## 6. エラーコード設計（`docs/spec/08_error_codes.md` 準拠）

| コード | 定数名 | 発生箇所 | 内容とリカバリ方針 |
| :--- | :--- | :--- | :--- |
| `F042` | `ERR_PATH_OUT_OF_SCOPE` | `MemoryReaderPipe` | 許可記憶レイヤー外・パストラバーサル検知（Tusk_core共通コード）。即拒否しエラーを返す。 |
| `M621` | `WARN_LOG_WRITE_FAILED` | `AutoLogPipe` / `ClipboardPipe` | `sessions/<room_key>.md` 等への追記失敗（権限/ロック）。警告を返して会話は継続。 |
| `M622` | `WARN_CLIP_LIMIT_EXCEEDED` | `ClipboardPipe` | 1セッションの上限超過。ツール戻り値で「クリップ上限に達した」とモデルへ通知。 |
| `M623` | `WARN_MEMORY_NOT_FOUND` | `MemoryReaderPipe` | 指定パスが存在しない。ファイル不在を返し、別候補を探すよう促す。 |
| `M624` | `WARN_BOOKMARK_INDEX_BROKEN` | `BookmarkHintPipe` | `associative_routes.json` のパース失敗。しおり注入をスキップして会話は止めない。 |
| `M625` | `WARN_FULLTEXT_UNAVAILABLE` | `BookmarkHintPipe` | sqlite3 に FTS5 が無い。全文検索を飛ばして辞書のしおりだけで続ける。 |

---

## 7. トークン予算とパフォーマンス目標

| 項目 | 目標値 | 備考 |
| :--- | :--- | :--- |
| `BookmarkHintPipe` 実行時間 | **< 10 ms** | 純Pythonメモリ内照合（外部API・DB通信ゼロ） |
| しおり注入サイズ | **最大 3件 / ~80 tokens** | 0件ヒット時は 0 tokens（無注入） |
| `read_memory` 1回上限 | **最大 80行 / ~2,500 chars** | 超過時は自動切り詰め＋「続きは start_line 指定」を返却 |
| `AutoLogPipe` 書き込み時間 | **< 5 ms** | UTF-8 追記オープン、非同期化も容易 |

---

## 8. TTL カーネルへの接続（2026-11-19）

前からあった仕組みと**置き換えた**（二重に書かない）。

| ToxicPipes | 置き換えたもの | カーネルでの使い方 |
| :--- | :--- | :--- |
| `AutoLogPipe` | 手元メモの要点追記 | `kernel._speak` の後始末で毎ターン追記。見出しは手元メモのテンプレート（蒸留が未蒸留分を読める）。閾値を超えたらそのターンの後に蒸留 |
| `ClipboardPipe` | `remember` ツール（current_focus.md へ追記） | ツール名は `remember` のまま（`text`, `tag?`, `priority?`）。初期文脈に新しい8件。蒸留で current_focus か日記へ移し、`clear()` で空に |
| `MemoryReaderPipe` | （新規） | ツール `read_memory`。対話モデルにも出す |
| `BookmarkHintPipe` | 連想ルーティング（ファイル丸ごと最大2本を追加資料に） | 発言の前にしおりブロックを添える。別名（aliases）でも当てる |

* `ToxicPipes` はキャラ × ルームごとに1つ持つ（`kernel.pipes_for`）。蒸留したら作り直す（索引とクリップ数を数え直す）。
* グループと解禁前の個チャでは `denied_scopes = {"PRIVATE_CORE"}`。
* `format_surface_output` と `load_static_persona`（§5）は TTL では `surface.py` と `context.py` が受け持つので、ToxicPipes には持たせない。Context Caching はアダプタ側の話（未着手）。

## 9. 実装ロードマップ

1. **Phase 1 (CUI MVP / `ttl chat --char iroha` 同時実装)**
   - `backend/ttl/toxic_pipes/` パッケージ作成（`import ttl.toxic_pipes`）（`auto_log.py`, `clipboard.py`, `memory_reader.py`, `bookmark_hint.py`, `__init__.py`）
   - `associative_routes.json`＋見出し行番号スキャンによる `BookmarkHintPipe`
   - 単体テスト（パストラバーサル防御、Read-Only保証、上限クランプ、日本語キーワード一致）
2. **Phase 2 (グループルーム & Distill連携)** — 済（§8）
   - `sessions/room_<room_id>.md` の複数キャラ発言者タグ対応
   - `distill` 実行時の `clipboard.md` 優先昇格＋クリア処理
3. **Phase 3 (検索精度強化 / 任意プラグイン)**
   - SQLite FTS5 / ローカルEmbedding による `BookmarkHintPipe` の検索バックエンド差し替え口（Interface維持）— 済（§4 Pipe 4。FTS5 は `fulltext.py`、埋め込みは `semantic.py`）
