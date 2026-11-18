# TTL モックGUI（使い捨て）

機能を目で見るための仮の画面。見た目は momotalk-kai から流用した（色・アイコン・レイアウト）。
本番 GUI は文豪の素材が届いたら作り直すので、ここは捨てる前提。

* HTML / CSS / 素の JavaScript だけ。ビルドなし、TypeScript なし、外部ライブラリなし。
* **CUI が本体、GUI は殻**：`ttl serve` の `/ws` にコマンド（`room.list` / `room.history` / `room.post` / `room.cancel` / `distill.run` / `character.list`）を投げて、返ってくるイベントを描くだけ。誰が答えるか・割り込み・整形・感情は全部カーネルが決める。Python 側は1行も変えていない。

## 見られるもの

| 機能 | 画面での見え方 |
| :--- | :--- |
| 個チャ | 左の「個チャ」からキャラを選ぶ。右上の「蒸留」で `distill.run` |
| グループ | 左の「グループ」。下のメンバーを押すと `@名前` が入る（指名）。指名なしは全員が答える |
| 割り込み | 返事の途中で送ると、カーネルが止めて先にそっちを処理する。「止める」ボタンは `room.cancel`。止まった発言は点線と「✂ 途中で止まった」 |
| 表面ログ | 右の黒い欄。`speech.chunk` の本文・mode・感情タグ・VoiceEmotion4（joy/anger/sorrow/fun）のバー、`turn.start/end`、`surface.cancel` など。「このルームだけ」を外すと全ルーム |

吹き出しは `speech.chunk` が来るたびに1つずつ増える（＝表面ログから描いている）。発言が終わったら履歴（`room.history`）から描き直す。

## 動かし方

```bat
ttl serve
gui\mock\open_mock.bat
```

`index.html` をブラウザで直接開いてもいい。ポートは 8765〜8774 を順に探す。別のポートなら `index.html?port=8800`。

API キーなしで試す時は mock アダプタと台本（`demo_script.json`）を使う：

```bash
export TTL_HOME=/tmp/ttl-demo TTL_WORKSPACE=/tmp/ttl-demo-ws
# settings.json の adapters.enabled に "mock" を足し、キャラの provider.adapter を "mock" にする（tests/conftest.py と同じ）
TTL_MOCK_SCRIPT=gui/mock/demo_script.json TTL_MOCK_DELAY=0.15 ttl serve
```

## スクショ

`screens/` に置いた（mock アダプタ＋台本で撮影）。

* `01_dm.png` 個チャ
* `02_streaming.png` 返事が流れている途中（入力中・止めるボタン）
* `03_interrupt.png` 割り込み（止まった発言と、次の返事）
* `04_group.png` グループ（全員応答 → @Claude 指名）
* `05_surface_all.png` 表面ログを全ルーム表示

## やっていないこと

ルームの新規作成・キャラ追加・設定画面・トーク画面の差し替え・選択範囲メンションのチップ・キャラの立ち絵アイコン。必要なら CUI（`ttl room new` など）で。
