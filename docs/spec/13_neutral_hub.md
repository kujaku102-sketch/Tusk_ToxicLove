# 13. 中立ハブとサバスちゃん（v2）

たすこの設計書（Nanakiba-Tasko `long_term_memory/projects/Tusk_ToxicLove_設計書.md` §3.8）および 2026-11-29 改定仕様。

## 何をするか

サバスちゃん（安いモデル。既定は `claude-haiku-5-5`、Anthropic のキーが無ければ `gemini-3.5-flash-lite`）が
**専用の独立クロック（`_sabbath_loop` / `neutral_hub.clock_sec`）** で `neutral_hub.interval_min`（既定60分）ごとに材料を見回り、
キャラの解釈・呼称を一切混ぜない完全中立（「ユーザー」表記）の「事実と1〜3行の要点カード（シード）」を
`neutral_hub/seeds.json` に貯める。新しい材料が無ければモデルは呼ばない（0円）。

シードは **Heartbeat 発火時** に加え、**久々の会話（コールドスタート：`chat_idle_min` 分以上空き）** にも裏から1枚添えるため、
Heartbeat が OFF のキャラにも自然にネタが届く。直前の同室オウム返しは `origin_room` で回避する。

## 材料（クローラー）

| source | 中身 | scope |
| :--- | :--- | :--- |
| `browser` | `neutral_hub.browser_urls` の公開ページ（X 話題・検索ランキング・明示ログイン済みページ）。内蔵ブラウザが接続中かつ `hands_off` でない時だけ読み取り専用で流し読み | 公開 URL は `PUBLIC_SAFE` / `private: true` 指定は `PRIVATE_CORE` |
| `github` | `neutral_hub.github_repos`（＋`github_from_memory_sync: true` なら `memory_sync.json` 登録済みリポ）の直近コミット・PR 変更を `gh api` で流し見 | `PRIVATE_CORE` |
| `chat` | TTL の会話のうち、ユーザーが打った文だけ。部屋・相手・@宛先は渡さない | `PRIVATE_CORE` |
| `inbox` | `neutral_hub/inbox/` に置いた `.txt` / `.md` / `.json` / `.eml`。読んだら `inbox/done/` へ | `PRIVATE_CORE` |
| `trend` | `neutral_hub.feeds` の RSS / Atom の新着記事 | `PUBLIC_SAFE` |

scope はコードが決める。`PRIVATE_CORE` のシードは個チャ解禁済み（`private_mode_unlocked`）のキャラにだけ渡す。
送信前・生成後の二重マスキング（`mask()`）で連絡先・番号・@宛先・URL クエリ・API キーを伏せる。

## 性能解放モード（`powerup`）＆ 命令ハブ

`powerup` はダミーのクリック演出ではなく、**実際のサブエージェント任務の稼働中** だけ発光する：

- **メインキャラ用ツール**：
  - `sabbath_sticky`：画面上のタスク付箋（`neutral_hub/stickies.json`）を追加・完了・一覧
  - `sabbath_research`：内蔵ブラウザ／Web で下調べし、軽量モデルで要点レポートを返す
- **サバスちゃん命令ハブ（UI）**：
  - 右下のサバスちゃんを押すと命令ハブ（直接命令バー＋返答ログ＋アクティブ付箋＋シード一覧）が開く。
  - 「`付箋: ○○`」「`調べて ○○`」「`巡回`」「`リポ追加 owner/repo`」「`URL追加 https://...`」や自由文で直接命令できる（`hub.command`）。

## 口

- WS：`hub.status` / `hub.crawl` / `hub.remove` / `hub.command` / `hub.sticky_add` / `hub.sticky_done` / `hub.sticky_rm`
- イベント：`sabbath.status` / `hub.seeds` / `hub.stickies`
- CUI：`ttl hub [status|crawl|seeds|rm ID|on|off|feed add URL|feed rm URL]`

## 画面ウォッチ（`screen` 材料・`hub.watch`・`sabbath_watch`）

- 材料 `screen`：設定 `neutral_hub.screen_windows`（タイトルの部分一致・正規表現、または `{title, pid}`）の窓を、巡回のたびに GamersEYE で撮る（API 0円）。前回とハッシュが同じなら捨てる。変わった時だけ `PRIVATE_CORE` のシードにする。
- `neutral_hub.screen_open_artifact`（既定 `false`）：巡回で撮った画像を右の画面に開くか。既定では開かない（ユーザーの編集中に画面を奪わない）。
- 命令ハブ：`画面: <窓>`（静止画）・`動画: <窓>`（5FPS 連射）・`画面追加: <窓>`。区切りはコロン（`:` / `：`）だけ。「画面 きれいだね」のような会話は命令にしない。
- WS：`hub.watch`（ユーザーが押した時の撮影）。
- キャラのツール `sabbath_watch`：既定では渡さない（`neutral_hub.watch_tool`、既定 `false`）。ON でも、開発者モード以外は撮る前に毎回 `approval.request`（`tool: "sabbath_watch"`）で聞く。
- GamersEYE の場所：`neutral_hub.gamerseye.python` / `.dir`、無ければ環境変数 `GAMERSEYE_PYTHON` / `GAMERSEYE_DIR`、最後に `~/.claude/skills/gamerseye`。ワークスペースの中は探さない（AI が書ける場所のコードを実行しないため）。
- 撮った画像は `default` ワークスペースの `images/sabbath_watch/` に置き、`SCREEN_MAX_KEEP` 枚を超えた古いものから消す。
