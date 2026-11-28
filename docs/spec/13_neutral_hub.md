# 13. 中立ハブとサバスちゃん

たすこの設計書（Nanakiba-Tasko `long_term_memory/projects/Tusk_ToxicLove_設計書.md` §3.8）の第1段。

## 何をするか

サバスちゃん（安いモデル。既定は `claude-haiku-5-5`、Anthropic のキーが無ければ `gemini-3.5-flash-lite`）が
`neutral_hub.interval_min`（60分）ごとに材料を見回って、キャラの解釈を混ぜない「事実と1〜3行の要点カード（シード）」を
ユーザーデータの `neutral_hub/seeds.json` に貯める。新しい材料が無ければモデルは呼ばない。

Heartbeat でキャラが鳴る時、そのキャラがまだ使っていないシードを `neutral_hub.inject_prob`（0.6）の確率で1枚だけ
ping に添える（無ければ今までどおり自分の思い出）。使ったら `consumed_by` にキャラ ID を書く。

## 材料（第1段）

| source | 中身 | scope |
| :--- | :--- | :--- |
| `chat` | TTL の会話のうち、せんせーが打った文だけ。部屋・相手のキャラ・@宛先は渡さない | PRIVATE_CORE |
| `inbox` | `neutral_hub/inbox/` に置いた .txt / .md / .json / .eml。読んだら `inbox/done/` へ。メールは件名と本文だけ（From / To / Cc は渡さない） | PRIVATE_CORE |
| `trend` | `neutral_hub.feeds` の RSS / Atom の新しい記事（初めてのフィードは5本だけ） | PUBLIC_SAFE |

scope はコードが決める。PRIVATE_CORE のシードは個チャ解禁済み（`private_mode_unlocked`）のキャラにだけ渡す。

モデルに渡す前に `mask()` でメール・電話・郵便番号・長い番号・@宛先・宛先ヘッダ・URL のクエリ・API キーを伏せる。
モデルの返事のカードにも同じ伏せをもう一度かける。

## 画面

トーク画面の右下にサバスちゃん（`src/img/sabbath/` の6種）。`sabbath.status` イベント（state と20字の text）で絵と吹き出しが変わる。
peek＝巡回中、sparkle＝シードができた、happy＝キャラにネタを渡した、sleep＝OFF・キーなし、powerup＝押した時。
押すとシードの一覧（✕で消す、↻でいま見回る）。設定の「部屋の既定」に ON/OFF・間隔・RSS。

## 口

- WS：`hub.status` / `hub.crawl` / `hub.remove {seed_id}`。イベント `sabbath.status` / `hub.seeds`
- CUI：`ttl hub [status|crawl|seeds|rm ID|on|off|feed add URL|feed rm URL]`

## まだ（第2段以降）

- メール・買い物・クラウドを直接取りに行く口（いまは inbox に書き出して置く）、デスクトップ活動ログ
- 性能解放モード（キャラ直属のサブエージェント：内蔵ブラウザでデータ集め・タスク付箋）
- 会話が一段落したタイミングでの注入（いまは Heartbeat だけ）
- キャラ別スキン（ブラック・サバス／白いモサモササバス）・ToxicWaifu の撫で
