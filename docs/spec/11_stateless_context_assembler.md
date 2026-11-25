# 11. 手元記憶の脱ブラックボックス化（Stateless + ContextAssembler）

## 1. 背景と課題（Before）
Gemini アダプタで SDK の `client.chats` に進行中の会話履歴を委ねていた場合、以下の課題が生じる。
- **ブラックボックス化**：SDK 内部の履歴配列に、過去の `read_memory` 生出力・古いしおり候補・失敗したツール往復が蓄積し、実際に何を何トークン渡しているか外から見えない。
- **途中編集・鮮度維持ができない**：2〜3ターン前の重いツール結果を要約へ畳んだり、最新の `state.json` / `clipboard.md` / `current_focus.md` を新鮮な位置へ差し替えるハーネス制御ができない。
- **モデル・プロバイダ横断の分断**：会話途中で `Flash-lite` ⇄ `4-hydrogen` ⇄ `Claude` を切り替える際、SDK 依存の `chat` オブジェクトが障壁になる。

## 2. 変更方針（After）
- **`client.chats` を廃止**し、全アダプタを **ステートレス呼び出し**（Gemini: `client.aio.models.generate_content_stream(contents=...)`、Anthropic: `client.beta.messages.stream(messages=...)`）へ統一する。
- 手元履歴の正本を **TTL カーネル側（`SessionStore`）が100%所有**し、毎ターン `ContextAssembler` が透明な 4層コンテキスト（`AssembledContext`）を組み立ててアダプタへ渡す。
- 同一ターン内のツール往復中だけ、アダプタはプロバイダ固有の生パーツ（Gemini の `function_call` / `thought_signature`、Anthropic の `thinking` / `tool_use`）を一時保持し、ターン完了後は `SessionStore` に中立形式で確定保存する。

## 3. `ContextAssembler` の4層組み立て構造（毎ターン生成）

| 層 | 内容 | 更新頻度・扱い |
| :--- | :--- | :--- |
| **Layer A: 静的ペルソナ** | `00_PERSONA_*.md`、`landmine.md` | 固定（Gemini は `client.aio.caches`、Anthropic は `ephemeral` キャッシュ） |
| **Layer B: 動的スナップショット** | 最新の `state.json`、`current_focus.md`、直近 `clipboard.md`、距離感・イベントプロット・運用ルール | **毎ターン最新値で差し替え**（古い状態が履歴に残らない） |
| **Layer C: 短期会話履歴** | 直近 N ターンの `user` / `assistant` / `tool` 履歴（TTL 自前配列 `SessionStore`） | **自動掃除（Compaction）**を適用 |
| **Layer D: 今回ターン** | 今回の `BookmarkHintPipe` しおり（0〜3行）＋ ユーザー発言 ＋ 音声メモ | 今回のみ注入（次ターンでは履歴からしおりブロックを剥がす） |

### Layer C の自動掃除ルール（Flash-lite 記憶ボケ防止）
1. **古いしおりの剥離**：過去ターンに注入した `[記憶のしおり候補]` ブロックは、次ターン以降の履歴には残さない。
2. **ツール生出力の畳み込み**：2ターン以上前の `read_memory` / `run_cmd` / `read_artifact` / `web_fetch` 等の生テキストは、本文を捨てて1行サマリ（例：`[過去ツール参照済: read_memory (long_term_memory/...)]`）へ圧縮する。
3. **上限超過時の蒸留トリガ**：組み立て後／応答後のトークンが上限の7割を超えたら、従来通り `distill` を走らせて `SessionStore`（Layer C）をリセットする。

## 4. デバッグ可視化
- 送信直前の `AssembledContext` と層別推定トークン数（`layer_a`, `layer_b`, `layer_c`, `layer_d`, `total`）をカーネルが保持する（`kernel.last_assembled[(room_id, char_id)]`）。
- `settings.json` の `context.debug_dump: true` で `runtime/context_debug.jsonl` へ送信直前の全層スナップショットを出力できる。

## 5. 手元メモ v2.0 と、空の SessionStore の組み直し
- 手元メモ（`focus_cache/sessions/<room>.md`）は Nanakiba-Tasko の scratchpad v2.0 と同じ3つに分ける。
  - `## ホット記憶索引（蒸留しても残る）`：`read_memory` で読んだ場所と1行。新しい順に12件（同じファイルは繰り上げ）。
  - `## 本音ログ（蒸留しても残る）`：`[EV: raw_spillover]`（または `T13`）を付けた発言を、索引・きっかけ・中身ごと。新しい順に5件。`character.json` の `memory.spillover_log: true` のキャラだけ。
  - `## バッファログ（未蒸留）`：毎ターンの全メモ。蒸留で消すのはここだけ。
- Layer B には①②を毎ターン入れる。③の末尾は Layer C と重なるので、SessionStore が空の時だけ入れる。
- SessionStore が空（起動直後・蒸留の後・呼び方の解禁の後）なら、ルーム履歴の直近 `context.recent_messages` 件をターンに組み直して入れてから組み立てる。2ターン目以降も直近の会話が抜けない。
- ルーム履歴の既読位置は「ルーム×キャラ」で1本（`kernel.seen`）。`/work` の1発言で作業モデルを使っても、次の雑談でその発言を新しい発言として聞き直さない。
