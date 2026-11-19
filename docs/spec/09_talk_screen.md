# 09. トーク画面

## 1. トーク画面とは `[F6]`

チャット画面の見た目（色・フォント・角の丸み・影・背景など）を1ファイルにまとめたもの。ファイルを差し替えると、トーク画面全体の見た目が変わる。

* 実体は **CSS 変数だけを書いた1つの `.css` ファイル**。せんせーが直接書いて叩ける形にする（ARCHITECTURE.md §3.7）。
* 置き場：ユーザーデータの `talk_screens/<name>.css`。配布物には `vanilla.css` と初期キャラ分（`iroha.css`）を入れる。
* 配布物はリポジトリの `talk_screens/`。初回起動時（`Paths.ensure()`）にユーザーデータへ無いものだけ写す（編集したものは上書きしない）。
* カーネルが `/api/talk_screens/<name>.css` で配る（ユーザーデータ → 配布物の順。名前は英数字・`_`・`-` だけ）。`character.json` の `"talk_screens/iroha.css"` のような書き方も `iroha` として読む。
* 画面はルームを開くたびに `<link>` を差し替える。ファイルは `:root` に変数を書くだけで、画面側がそれを中央のチャット欄と左バーの強調色に使う。

## 2. どれが使われるか

| ルーム | 初期値 |
| :--- | :--- |
| 個チャ | そのキャラのトーク画面（`character.json` の `talk_screen`） |
| グループ | `vanilla`（素の初期設定） |

* どちらもルーム設定から別のトーク画面に選び直せる。
* 新しいトーク画面を足す・今あるものを編集する口を作る（GUI の編集画面と、ファイルを直接編集する経路の両方）。
    * GUI：設定 → トーク画面。色見本から選んで変数を色と文字で直す（編集中は画面全体にそのまま当てて見せる）。複製ボタンで名前を付けて新しく作る。保存はユーザーデータの `talk_screens/<名前>.css` にだけ書く（配布物は書き換えない）。
    * `@import`・`</`・外への `url(http…)` は断る（トーク画面は CSS 変数だけ。背景画像は data: か相対パスで）。
    * ルームで使うトーク画面は、ルーム設定の色見本で選ぶ（`room.update` の `talk_screen`）。

## 3. 変数（初期セット）

足りなければ増やす。UI を作り直す時に見直す。

| 変数 | 意味 |
| :--- | :--- |
| `--talk-bg` / `--talk-bg-image` | 背景色・背景画像 |
| `--talk-text` | 本文の文字色 |
| `--talk-accent` | 強調色（選択中のルーム、送信ボタンなど） |
| `--talk-bubble-user-bg` / `--talk-bubble-user-text` | ユーザーの吹き出し |
| `--talk-bubble-char-bg` / `--talk-bubble-char-text` | キャラの吹き出し |
| `--talk-bubble-radius` / `--talk-bubble-shadow` | 吹き出しの角丸・影 |
| `--talk-font-body` / `--talk-font-name` | 本文・名前のフォント |
| `--talk-name-color` | 発言者名の色 |
| `--talk-time-color` | 時刻の色 |
| `--talk-chip-bg` | 選択範囲メンションのチップ |
| `--talk-head-bg` / `--talk-head-text` | トーク欄のヘッダー（既定は `--talk-accent` と白） |
| `--talk-input-bar` / `--talk-input-bg` / `--talk-input-text` / `--talk-input-border` / `--talk-input-focus` / `--talk-send-bg` | 入力バー・入力欄・送信ボタン |
| `--ui-rail` / `--ui-rail-icon` | 左端のバーとそのアイコン |
| `--ui-list` / `--ui-list-active` / `--ui-list-text` | ルーム一覧（地・選択中・文字） |
| `--ui-panel` / `--ui-sub` / `--ui-text` / `--ui-dim` / `--ui-line` / `--ui-focus` | 右画面とダイアログ（地・面・文字・薄い文字・線・強調） |
| `--ui-log-bg` / `--ui-log-text` | 表面ログ |

`--ui-*`（枠）は書かなければ既定のまま。書けば、そのトーク画面を使うルームを開いている間だけ枠の色も変わる（個チャならキャラごと、グループなら部屋ごと）。

```css
/* talk_screens/iroha.css（例：白×虹×灰青色×オレンジ〜レッド） */
:root {
  --talk-bg: #f7f7fa;
  --talk-accent: #ff6a3d;
  --talk-bubble-char-bg: #ffffff;
  --talk-bubble-char-text: #3a4250;
  --talk-name-color: #6c7a8f;
}
```

* トーク画面が変えるのは中央のチャット欄と左バーの強調色まで。右のアーティファクト画面（Monaco）は自分のテーマのまま。
* フォントはせんせーの美学に反する書体を既定に入れない（ARCHITECTURE.md §3.7）。
