# 06. 拡張機能

## 1. 方針

* 拡張機能は **表面ログを読むだけ** か、**カーネルに差すモジュール** のどちらか `[E5]`。
* TTL 本体は立ち絵やボイスの形式を決めない。今の立ち絵（Three.js 上の L2D 式）も、音声ランタイム（.bat で起動）も、TTL の外で動いたままでよい `[E6][E7]`。
* 本体の仕事は「表面ログを拡張機能が読みやすい形で流すこと」だけ。

## 2. 2つの形

| 形 | 動く場所 | 向いているもの | 例 |
| :--- | :--- | :--- | :--- |
| **ログ読み型**（推奨） | TTL の外の別プロセス。言語自由 | 立ち絵、ボイス、外部読み上げ、配信オーバーレイ | せんせーの立ち絵＋音声ランタイム |
| **モジュール型** | カーネルの中（Python） | 整形規則の追加、独自の分割器、通知の転送など、カーネルの処理に割り込む必要があるもの | キャラ専用の読み上げ辞書 |

### 2.1 ログ読み型

* `runtime/surface_speech_stream.jsonl` を tail するだけで動く（形式は `05_surface_log.md`）。
* WebSocket（`/ws`）の `speech.chunk` イベントを購読してもよい。
* TTL はこの形の拡張を起動しない。ユーザー側で起動する。

### 2.2 入力を返す口（立ち絵が入力端末を兼ねる場合）

せんせーの立ち絵は「頭を撫でる・触ると反応する」入力端末も兼ねている `[E6]`。そのため、拡張からカーネルへ入力を返す口を用意する。

```http
POST http://127.0.0.1:<port>/api/ext/event
Authorization: Bearer <runtime/core.token の中身>
{"extension_id":"avatar-iroha","type":"touch","character_id":"nanakiba_iroha","part":"head","gesture":"pat"}
```

* ポートは `runtime/core.port`、トークンは `runtime/core.token`（カーネルの起動ごとに変わる）を読む。トークンが無い・違うと 401 `{"error":"M662"}`（01 §2.1）。
* カーネルはこれを、そのキャラ宛ての「文字ではないユーザー行動」として扱う（例：「（頭を撫でられた）」を添えて発言を依頼する）。
* `type` は当面 `touch` と `voice_text`（拡張側で文字起こしした音声）の2つ。足す時は本書に追記する。

### 2.3 モジュール型

```python
class SurfaceModule(Protocol):
    def on_raw_text(self, ctx, text: str) -> str: ...          # ①整形の前に呼ばれる
    def on_speech_chunk(self, ctx, record: dict) -> dict: ...  # ④書き出しの前に呼ばれる
    def on_room_change(self, ctx, room_id: str, members: list[str]) -> None: ...
```

* 例外を投げたら、その拡張だけ止めて `M660` を記録し、発言は止めない。

## 3. 宣言（`extension.json`）

Tusk_core `EXTENSION_POLICY.md` の形式に合わせる。

```json
{
  "schema_version": 1,
  "extension_id": "avatar-iroha",
  "version": "0.1.0",
  "kind": "log_reader",
  "core_compatibility": { "ttl_surface_schema": 1 },
  "entry": "README.md",
  "subscribes": ["speech", "cancel", "room_change", "cut"],
  "speakers": ["nanakiba_iroha"],
  "sends_events": ["touch"],
  "capabilities": ["read_surface_log", "post_ext_event"]
}
```

* 置き場はユーザーデータの `extensions/<extension_id>/extension.json`。
* 有効にするのは `settings.json` の `extensions.enabled` に書いたものだけ。フォルダがあるだけでは読まない（Tusk_core 準拠）。
* ログ読み型は宣言がなくても動く（ファイルを読むだけなので）。ただし `/api/ext/event` に入力を送るには、宣言して有効化しておく必要がある。受け取るのは、`sends_events` にその `type` があり、`capabilities` に `post_ext_event` がある時だけ（無ければ M660 を記録して 403）。
* 読み込む時に宣言を確かめる：`extension_id` がフォルダ名と同じ、`kind` が `log_reader` / `module`、`core_compatibility.ttl_surface_schema` が 1、`sends_events` が `touch` / `voice_text` のどれか、`module` なら `entry` の `.py` がある。おかしい宣言は読まずに M040（設定画面の拡張の一覧に理由が出る）。
* モジュール型は `entry` の `.py` を読み、`create_module()` があればその戻り値、無ければモジュールそのものの `on_raw_text` / `on_speech_chunk` / `on_room_change` を呼ぶ。`on_speech_chunk` が返したレコードの `seq` / `schema` / `ts` / `type` / `turn_id` / `room_id` / `speaker` はカーネルが上書きする（順番と宛先は拡張に変えさせない）。
