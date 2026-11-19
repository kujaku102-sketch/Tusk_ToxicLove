# トーク画面 説明書

`.css` を並べたフォルダを TTL の画面に落とすと、トーク画面が増える（同じ名前なら上書き）。
ルーム設定の色見本で選ぶ。設定 › トーク画面 で色を選びながら作ることもできる。仕様は docs/spec/09。

## 形

```
my_screens/
├─ my_screen.css      ← ファイル名がトーク画面の名前（英数字・_・-）
└─ another.css
```

## 書き方

`:root { ... }` に CSS 変数を並べるだけ。書かなかった変数は既定のまま。
`@import`、`</`、外部の `url(http...)` は使えない（背景画像は `data:` で）。

### トーク欄

| 変数 | 場所 |
| :--- | :--- |
| `--talk-bg` / `--talk-bg-image` | 背景 |
| `--talk-text` | 本文の文字 |
| `--talk-accent` | 強調色（ヘッダーの既定、ロゴ、未読） |
| `--talk-head-bg` / `--talk-head-text` | ヘッダー |
| `--talk-bubble-user-bg` / `--talk-bubble-user-text` | 自分の吹き出し |
| `--talk-bubble-char-bg` / `--talk-bubble-char-text` | キャラの吹き出し |
| `--talk-bubble-radius` / `--talk-bubble-shadow` | 吹き出しの角丸・影 |
| `--talk-name-color` / `--talk-time-color` | 名前・時刻 |
| `--talk-chip-bg` | 添付のチップ |
| `--talk-input-bar` / `--talk-input-bg` / `--talk-input-text` / `--talk-input-border` / `--talk-input-focus` | 入力バーと入力欄 |
| `--talk-send-bg` | 送信ボタン |
| `--talk-font-body` / `--talk-font-name` | フォント |

### 枠（書くと、このトーク画面を開いている間だけ変わる）

| 変数 | 場所 |
| :--- | :--- |
| `--ui-rail` / `--ui-rail-icon` | 左端のバー |
| `--ui-list` / `--ui-list-active` / `--ui-list-text` | ルーム一覧 |
| `--ui-panel` / `--ui-sub` / `--ui-text` / `--ui-dim` / `--ui-line` / `--ui-focus` | 右画面・ダイアログ |
| `--ui-log-bg` / `--ui-log-text` | 表面ログ |

同封の `my_screen.css` は今の vanilla の写し。これを書き換えて名前を変えるのが早い。
