# 02. プロバイダーアダプタ・キャラ定義・セッション・Tools

## 1. 方針

* カーネルは「キャラに発言を頼み、文字の断片とツール呼び出しを順に返してもらう」口だけを持つ。
* 各社の API/SDK はその口に差す **アダプタ** として実装する。新しい会社を足す時はアダプタを1つ書けば済む `[A3]`。
* v1.0 で用意するアダプタは `gemini`（`google-genai` SDK、主力）と `anthropic`（Claude 本物の API） `[C2]`。Codex（OpenAI）は切る。
* 非APIの外部エージェント・Muse 等と繋ぐ経路として、`webhook` アダプタ（`backend/ttl/adapters/webhook.py`）を用意する。TTL の `127.0.0.1` 閉域を守ったまま「発信 `POST endpoint` ＋ 確認 `GET status_url`（同期 `200` / 非同期 `202` 両対応）＋ 中断 `POST cancel_url` ＋ 疎通 `GET health_url`」で接続し、署名シークレットは `options.secret_env` で環境変数名だけ指定する。

## 2. アダプタ仕様

```python
class ProviderAdapter(Protocol):
    adapter_id: str                       # "gemini" / "anthropic" / …

    def open_session(self, spec: SessionSpec) -> "ProviderSession": ...

class ProviderSession(Protocol):
    async def send(self, message: UserTurn, tools: list[ToolSpec]) -> AsyncIterator[Delta]: ...
    def count_tokens(self) -> int: ...      # 現在の文脈の推定トークン数
    def context_limit(self) -> int: ...     # モデルの上限
    async def cancel(self) -> None: ...     # 生成の中断（割り込み用）
    async def close(self) -> None: ...
```

| 型 | 中身 |
| :--- | :--- |
| `SessionSpec` | `model`、`system_context`（ペルソナ等を結合した初期文脈）、`history`（引き継ぐ直近ターン）、`cache_key`（ペルソナのキャッシュ用） |
| `UserTurn` | 送る本文、添付（選択範囲メンション・画像）。実装では `send(text, tools, force_tool?, images?)` |
| `Delta` | `text`（生テキストの断片）/ `tool_call`（名前と引数）/ `usage` / `done` のどれか |

* アダプタは **生テキストを返すだけ**。整形・20文字分割・感情付与はカーネルの表面ログ書き出しが行う（`05_surface_log.md`）。
* アダプタは `adapters/<adapter_id>/` に置き、使う時だけ読み込む。有効なアダプタは設定で列挙する（フォルダがあるだけでは読み込まない。Tusk_core `EXTENSION_POLICY` 準拠）。
* 失敗は `F600-F619` / `M600-M619` で返す（例：認証失敗、レート制限→リトライ予定、上限超過）。

## 3. キャラ定義

### 3.1 フォルダ

`characters/<char_id>/` は既存の5フォルダ構成（`00_AGENT/`、`10_SOURCE/`、`20_INTERPRETATION/`、`focus_cache/`、`long_term_memory/`、`ARCHITECTURE_MAP.md`）のまま。これに **`character.json`** を1つ足す。

```json
{
  "schema_version": 1,
  "character_id": "nanakiba_iroha",
  "display_name": "虹牙 いろは",
  "icon": "assets/icon.png",
  "provider": {
    "adapter": "gemini",
    "model_chat": "<3.5 Flash-lite のモデルID>",
    "model_work": "<4-hydrogen のモデルID>"
  },
  "talk_screen": "talk_screens/iroha.css",
  "sleep_words": ["おやすみ", "おやすみー", "寝る"],
  "routes_file": "focus_cache/associative_routes.json"
}
```

* `model_chat` / `model_work` の既定値は、対話が「3.5 Flash-lite」、実作業が「4-hydrogen」 `[C1]`。正式なモデルIDは実装時に埋める。キャラごとに上書きできる。
* Claude で動かすキャラは `"adapter": "anthropic"` にする。キャラ追加エディタで選べるようにする `[C2]`。
* Chat と Work で別の API にもできる：`"adapter_work": "anthropic"` を足すと Work だけ Claude（`adapter_chat` があれば Chat はそっち、無ければ `adapter`）。`model_work` が無ければ Work も Chat と同じモデル・API。蒸留は Work の側を使う。
* キャラの設定画面（キャラ一覧で名前を押す）か `ttl char model <キャラ> chat|work <モデル>` で変える。選べる一覧は `models.list`（`ttl models`）が各 API から取る（Gemini は generateContent が使えるもの、Claude は models.list。取れなければ M750 で、今のモデルだけ出す）。変えると今のセッションは閉じて次の発言から新しいモデル。
* `"workspace": "<ワークスペース名>"` はキャラの既定の場所（01 §4、03 §1）。

### 3.2 有効化と新規作成 `[F3]`

* 読み込むのは `settings.json` の `characters.enabled` に書いたキャラだけ。読み込み時に5フォルダ構成と `character.json` を検証し、欠けていれば `M040`（input_warning）で知らせて読み込まない。
* 外部から持ち込む場合：フォルダをユーザーデータの `characters/` に置き、有効化する。
* 新規作成：GUI のキャラ追加エディタ（または `ttl char new <id>`）が5フォルダの雛形と `character.json` を作る。育成キットは別配布 `[D6]`。

### 3.3 対話モデルと作業モデルの切替

ルーム設定の **部屋の種類**（`purpose`）で決める。使うモデルIDは各キャラの `character.json` の値。

| 部屋の種類 | `purpose` | 使うモデル |
| :--- | :--- | :--- |
| 雑談部屋 | `chat` | いつも `model_chat` |
| 作業部屋 | `work` | いつも `model_work` |
| カスタム | `custom` | ルームごとに `model` を `chat` / `work` / `auto` から選ぶ |

* 新しく作るルームの既定は雑談部屋。個チャもグループもあとから変えられる。
* 発言の頭に `/work` を付けると、**どの部屋でもその発言だけ**作業モデル（全ツール）で動く。次の発言からは部屋の設定に戻る（2026-11-19）。
* **雑談と作業の違いはモデルの強さ（`model_chat` / `model_work`）だけ**。ツール（書き込み・コマンド・git・web・アーティファクト）はどちらにも同じものを渡す（2026-11-19 文豪、前の「雑談は書き込み・web を外す」はやめた）。破壊的なコマンドの確認（`tools.run_cmd.policy = ask`）と ■ の中断はどちらでも効く。
* 1回の発言でツールを呼べる往復は `agent.max_steps.chat` / `.work`（どちらも既定24）。上限に着いたら、それ以上の呼び出しは実行せず「上限」と返して言葉で答えさせる（M682）。
* カスタムで `auto` を選んだ時は、次の条件で切り替える。
    1. ユーザー発言に選択範囲メンションやファイル添付がある → 作業モデル。
    2. ユーザーが発言の頭に `/work` を付けた → 作業モデル（これは auto 以外の部屋でも効く。上を参照）。
    3. 対話モデルで生成中にキャラが `write_artifact` / `edit_artifact` / `run_cmd` を呼んだ → そのツール実行以降のやり取りを作業モデルへ引き継ぐ。
    4. どれにも当たらない → 対話モデル。

## 4. セッション

### 4.1 寿命

* **ルーム × キャラごとに1つ** `[C3]`。個チャ `dm:<char_id>` と、グループ `room:<room_id>` 内の各キャラで別セッション。
* 作り直すのは「蒸留した時」と「文脈が上限の7割を超えた時」 `[C4]`。作り直しても **画面の会話は途切れない** `[C3]`。履歴表示はカーネルのルーム履歴から出しており、セッションとは別に持っている。

### 4.2 初期文脈の組み立て

セッションを開く時、次の順に結合して `system_context` にする（`associative_routes.json` の `always_loaded` と同じ並び）。

1. `00_AGENT/00_PERSONA_*.md`（ペルソナ憲法）
2. `focus_cache/landmine.md`
3. `focus_cache/current_focus.md`
4. `focus_cache/state.json`（状態値を文章化したもの）
5. そのルームの手元メモ `focus_cache/sessions/<room_key>.md`（`04_memory.md`）
6. グループの場合：ルームの直近の会話（既定20発言）

1〜3 は変化が少ないので、プロバイダーの文脈キャッシュに載せて使い回す。

* `SessionSpec.cache_prefix` に 1〜3 を入れる（`system_context` の頭と同じ文字）。
* Claude：`system` に `cache_control` を付ける（プロンプトキャッシュ）。
* Gemini：1〜3 とツールの定義を `cachedContents` に載せ、同じキャラ・モデル・ツールのセッションで使い回す（`adapters.cache_ttl_sec`、既定1時間）。残り（4 以降）はセッション最初の発言の頭に「前提」として付ける。作れない時（短すぎる・対応していないモデル・期限切れ）は M602 を記録して今までどおり `system_instruction` で送る。キャッシュと `tool_config` は一緒に使えないので、ツールを必ず呼ばせる発言だけはキャッシュなしで送る。`adapters.context_cache = false` で切れる。

### 4.3 ターンごとの流れ

```mermaid
sequenceDiagram
    participant U as ユーザー
    participant R as ルーター
    participant S as セッション管理
    participant A as アダプタ
    participant L as 表面ログ書き出し
    U->>R: room.post
    R->>S: 応答するキャラを順に依頼
    S->>S: 記憶のしおり候補を引く（ToxicPipes）
    S->>A: send(しおり + 本文)
    loop 生成中
        A-->>S: Delta(text)
        S->>L: 生テキスト
        L-->>U: speech.chunk（整形済み）
        A-->>S: Delta(tool_call)
        S->>S: Tools を実行して結果を返す
    end
    S->>S: 全メモ（手元メモ）へ機械追記・state.json 更新
    S->>R: 完了
    R->>R: 掛け合いが続くなら次のキャラへ
```

* 連想ルーティング（しおり）：発言のキーワード・別名で `associative_routes.json` のルートを引き、当たったファイルの**場所（パスと行範囲）だけ**を最大3件、発言の前に添える。中身はキャラが要ると判断した時に `read_memory` で読む。ファイルを丸ごと入れるのはやめた（ToxicPipes、`docs/TOXICPIPES_SPEC.md`）。グループと解禁前の個チャでは `PRIVATE_CORE` のルートを出さない。辞書で当たらない分は全文検索（FTS5）、まだ残れば埋め込みの意味検索で埋める `[D7]`。

## 5. Tools

### 5.1 一覧

| Tool | 状態 | 引数 | 説明 |
| :--- | :--- | :--- | :--- |
| `read_artifact` | 確定 | `path`, `start_line?`, `end_line?` | ワークスペース内のファイルを読む |
| `write_artifact` | 確定 | `path`, `content` | 新規作成・全体上書き |
| `edit_artifact` | 確定 | `path`, `old`, `new` | 部分置換 |
| `run_cmd` | 確定 | `command`, `cwd?`, `timeout_sec?` | コマンド実行（cwd はワークスペース内） |
| `distill` | 確定 | — | 自分の手元メモを蒸留する |
| `git_commit` | 確定 | `message`, `paths?` | ワークスペースが git 管理下の時だけ |
| `list_files` / `search_files` | 確定 | `glob` / `query` | 一覧と全文検索 |
| `generate_image` | 確定（2026-11-19） | `prompt` / `path` / `aspect_ratio` / `source` | 絵を描く。会話モデルとは別の画像専用モデル（Gemini、`tools.image.model`）を呼び、ワークスペースに保存して右の画面に開く |
| `web_search` / `web_fetch` | 確定（v1.1） | `query` / `url` | 調べ物。検索は Gemini（Google 検索）か Claude（web_search）に頼む。web_fetch はローカル・社内向けのアドレスを読まない |
| `view_image` | 確定（v1.1） | `path` | ワークスペース内の画像を見る |
| `open_in_artifact` | 確定 | `path`, `range?` | ユーザーにファイルを見せる |
| `remember` | 確定 | `text`, `tag?`, `priority?` | 「これ覚えて」をクリップボード（`focus_cache/clipboard.md`）にピン留め。次の蒸留で長期記憶へ移して空にする（ToxicPipes の `clip_remember`） |
| `read_memory` | 確定（ToxicPipes） | `path`, `start_line?`, `end_line?` | 自分の記憶ファイルの指定行を読む（読むだけ、1回80行・2500字まで）。キャラフォルダの外とペルソナは F042 |
| `set_reminder` | 確定（v1.1） | `at`, `text` | 時間でキャラから話しかける。TTL を閉じていても OS の通知で出す（キャラの返事は次に開いた時） |

* v1.0 で後回しにした3つ（`web_search` / `web_fetch`、`view_image`、`set_reminder`）は v1.1 で入れた `[C5]`。

### 5.2 権限

* ファイル操作は **ワークスペースの中だけ**。外へ出るパスは `F042`（path_safety_failure）で止める。キャラ自身の記憶フォルダは Tools からは触らせず、記憶は手元メモ・蒸留の経路でだけ更新する。
* `run_cmd` は開発中は全部許可 `[C7]`。配布時の既定は `settings.json` の `tools.run_cmd.policy` で決める（v1.0 範囲決定時に確定）。
* 変更した結果の Diff は出さない。ユーザーが「見る」操作をした時（または `open_in_artifact`）だけアーティファクト画面に出す `[C8]`。
