# 05. 表面ログ（Surface Speech Stream）

## 1. 方針

* 表面ログは **整形済みの発言だけ** を置く場所。生トークンは置かない `[E4]`。
* 画面（トーク画面）、ボイス、立ち絵、外部の読み上げは **全部ここだけ** を読む。同じ文字を見るので、画面に出た字と読み上げる字がずれない。
* 速さより「キャラっぽくない文字を出さない」ことを優先する。

## 2. 生テキスト → 表面ログの流れ

```mermaid
flowchart LR
    Raw["アダプタの生テキスト"] --> San["① 整形・フィルタ"]
    San --> Sli["② 20文字分割"]
    Sli --> Emo["③ 感情付与"]
    Emo --> Out["④ 書き出し<br/>JSONL + WebSocket"]
    San -. "コード・表" .-> Att["添付として別レコード"]
```

### ① 整形・フィルタ

| 生テキストに出るもの | 扱い |
| :--- | :--- |
| Markdown 記号（`**`、`#`、`- `、`>` など） | 記号を消して中身だけ残す |
| `[EMO: …]` などの感情タグ | 本文から消し、③の感情付与に回す |
| コードブロック・表 | 本文から抜き、`attachment` レコードにする（画面にはカードで出す。読み上げない） |
| ツール呼び出しの前置き・英語のメタ発言（「I'll call the tool…」等） | 捨てる。捨てた件数は `M240`（filtered_text）で記録 |
| URL | 本文から抜いて `attachment`（`kind: link`）にする |
| 文頭・句点直後の `……` | キャラの地雷（`landmine.md`）なので消す |

* フィルタの規則はキャラごとに足せる（`character.json` の `surface_filters`）。共通規則はカーネルが持つ。
* 整形は文が区切れるまで少し溜めてから行う。そのぶん最初の発声は遅くなるが許容する `[E4]`。

### ② 20文字分割 `[E2]`

* 目標20文字、許容15〜25文字。
* 区切りの優先順：`。` `！` `？` `♡` `……` → `、` → 25文字で強制分割。
* **最初の1チャンクだけ** は10文字以上で区切りがあれば出す（初回発声を早くする）。
* ターンの最後のチャンクに `is_final: true` を付ける。

### ③ 感情付与 `[E1]`

* いろは仕様の `VoiceEmotion4`（`joy` / `anger` / `sorrow` / `fun`、すべて 0〜1）に合わせる。
* 値の決め方：その時のモード（`state.json` の `current_mode`）のベース値 → ①で拾った感情タグで補正 → 0〜1 に収める。
* 感情タグの文字列（`SWEET_COQUET` 等）も `emotion_tag` に残す。立ち絵側で使いやすいほうを使えばよい。

### ④ 書き出し

* ファイル：`runtime/surface_speech_stream.jsonl`（ユーザーデータ配下）。全ルーム・全キャラで1本。
* 1レコード1行、書いたらすぐ flush。
* 同じ内容を WebSocket の `speech.chunk` イベントでも流す（トーク画面はこっちを読む）。

## 3. レコード形式

共通フィールド：`schema`（`1`）、`seq`（ファイル全体で単調増加）、`type`、`ts`（UNIX 秒）。

### `speech`（発言チャンク）

```json
{"schema":1,"seq":42,"type":"speech","ts":1794965000.12,
 "room_id":"dm:nanakiba_iroha","turn_id":"20261118-0012","speaker":"nanakiba_iroha","speaker_name":"虹牙 いろは",
 "text":"おはきば〜！ 今日も来たんだ、","is_final":false,"breath_after":true,
 "mode":"pamper_tease_stream","emotion_tag":"SWEET_COQUET",
 "voice_emotion":{"joy":0.65,"anger":0.0,"sorrow":0.0,"fun":0.85}}
```

### そのほかの `type`

| `type` | いつ | 主なフィールド |
| :--- | :--- | :--- |
| `turn_start` | キャラが話し始める時 | `room_id`, `turn_id`, `speaker` |
| `turn_end` | 話し終えた時 | `turn_id`, `reason`（`done` / `cancel` / `error`） |
| `cancel` | 割り込みで止めた時 `[B7]` | `room_id`, `turn_id`。ボイス拡張は再生中の音を止める |
| `attachment` | コード・表・URL を抜いた時 | `turn_id`, `kind`（`code` / `table` / `link`）, `path?`, `preview` |
| `room_change` | ユーザーが表示ルームを切り替えた時（画面が `room.focus` を送る） | `room_id`, `members[]`。立ち絵の出し入れ用 |
| `cut` | 蒸留でログを切る直前 | `reason: "distilled"` |
| `turn_state` | `<turn_meta>` を読めた瞬間（そのターンの最初の `speech` より前） | `turn_id`, `speaker`, `mode`, `voice_emotion`。立ち絵・読み上げ拡張はここで声色を替えてよい。本心（`inner`）・判定（`gate`）・メモ（`tone_note`）は入れない |

### `<turn_meta>` の抜き取り（v4.1、`backend/ttl/turn_meta.py`）

モデルは話す前に `<turn_meta>{inner, gate, mode, delta, voice, t13, tone_note}</turn_meta>` を出す（ON のキャラだけ規約を入れる）。
カーネルは ① の前で **ON/OFF に関わらず必ず** これを抜き取り、残りの言葉だけを ①〜④ に流す。拡張の `on_raw_text` にも抜いた後の言葉しか渡さない。

* チャンク境界で割れていても、``` で囲まれていても、前に一言ある（「はい！<turn_meta>…」）・ツールの後にもう一度出る、のどれでも中身は出ない。
* 言葉は待たずに流す。`<` や ``` で終わる時だけ、タグの書きかけかもしれない分（最大で「```lang\n<turn_meta」）を次まで待つ。
* 閉じタグ抜けは JSON の終わりで閉じたことにする。JSON が読めない時は meta らしい行を全部捨てて言葉だけ拾う（`M243`）。meta が無ければ言葉はそのまま、状態もいまのまま（`M242`）。
* 読めた meta の `mode` / `voice` は、そのターンの最初の `speech` から付く（PUBLIC_SAFE の安全弁を通した値）。
* `turn_meta.debug_log`（既定 false）を ON にした時だけ、meta をまるごと `runtime/turn_meta_debug.jsonl` に残す。

## 4. ログの寿命 `[E3]`

* 蒸留が終わったら `cut` レコードを書き、ファイルを空にして `seq` を 0 から振り直す。ほかのルームで喋っている途中なら、そのターンの `turn_end` まで待ってから切る。
* 切る前の中身（`cut` の行まで）は `surface_speech_stream.prev.jsonl` に移して残す。
* 拡張機能は `cut` を見たら、ファイルを先頭から読み直す。`cut` を読む前にファイルが縮んでいたら、`.prev.jsonl` の読んだ続きから `cut` までを読んでから、先頭に戻る。
* 表示用の会話履歴はルーム履歴（カーネル側）に別にあるので、表面ログを切っても画面の会話は消えない。
