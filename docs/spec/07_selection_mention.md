# 07. 選択範囲メンション

## 1. 流れ

1. アーティファクト画面でテキストを選び、ショートカット（既定 `Ctrl+L`）かフローティングボタンを押す。
2. 入力欄にチップ `[📌 story_draft.md:L71-L73]` が入る。1発言に複数入れてよい。
3. 送信すると、チップごとに下のペイロードが `room.post` の `attachments` に入る。

## 2. ペイロード `[E8]`

**選択範囲と場所だけ** を渡す。前後の文脈は付けない。足りなければキャラが `read_artifact` で自分で読む。

```json
{
  "kind": "selection",
  "path": "drafts/story_draft.md",
  "start_line": 71,
  "end_line": 73,
  "language": "markdown",
  "text": "（選択した生テキスト）"
}
```

* `path` はワークスペースからの相対パス。
* ワークスペースの外のファイルを選んだ場合は `path` を絶対パスのまま入れ、`outside_workspace: true` を付ける。キャラは `text` だけ読めて、`read_artifact` では読めない（`02` §5.2）。
* カスタム部屋で `model: auto` の時は、選択範囲メンションがある発言は作業モデルで処理する（`02` §3.3）。

## 2.1 ほかの添付

選択範囲のほかに、`room.post` の `attachments` には次も入れられる。

| `kind` | 中身 | キャラへの渡し方 |
| :--- | :--- | :--- |
| `file` | `path`（ワークスペースからの相対）, `outside_workspace?` | 本文に `[📎 path]（中身は read_artifact で読める）` を添えるだけ。中身は渡さない |
| `image` | `path`（ワークスペースの画像）か、`data`（data: URL か base64）＋ `mime`、`name?` | png / jpg / gif / webp、5MB まで。各社のアダプタに画像として渡す（Gemini は本文の後ろ、Claude は本文の前に画像ブロック）。グループでは、その発言をまだ受け取っていないキャラにだけ付ける。本文には `[🖼 名前]` |

* 画面では、右のファイル一覧から入力欄へ落とすと `file`（画像なら `image`）、画像を貼り付け・落とし込みすると `image`（`data`）になる。
* `file` / `image` がある発言も、カスタム部屋の `auto` では作業モデルで処理する。

## 3. キャラ側の扱い

* プロンプトには `[📌 drafts/story_draft.md:L71-L73]` の見出しの下に `text` を入れて渡す。
* キャラがそのファイルを書き換えた時は、Diff 画面を出さない `[C8]`。ユーザーが「見る」操作をした時、またはキャラが `open_in_artifact` を呼んだ時だけ開く。
