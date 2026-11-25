# キャラフォルダ 説明書（v4 Agent Optimized Core 対応）

このフォルダ（`new_char/`）を書き換えて、フォルダごと TTL の画面に落とすとキャラが増える。
CUI なら `ttl import <このフォルダ>`。
ゼロから v4 ペルソナを組み立てる手順は **`GUIDE_v4ゼロから構築工程.md`**、AI への頼み方は **`INSTRUCTIONS.md`** を参照。

## 形（TTL 5フォルダ ＋ `character.json`）

```text
new_char/                                      ← フォルダ名はキャラID（英小文字・数字・_・-）
├─ character.json                              ★ 要る
├─ 00_AGENT/                                   ★ 要る（00_PERSONA_*.md は起動時に毎回読み込む）
│   ├─ 00_PERSONA_01_<名前>_AGENT_v4.md        ★ v4 コア（考え方・CoT・文体・Do/Don't・Guardrails）
│   └─ 00_PERSONA_02_感情ステート＆スタイル制御仕様書.md  推奨（状態遷移・Few-Shot・デルタ感情タグ）
├─ icon.png                                    任意（png / jpg / webp / gif、2MB まで。無ければ頭文字）
├─ focus_cache/
│   ├─ landmine.md                             任意：言ってはいけない地雷
│   ├─ current_focus.md                        任意：今気にしていること・関係フェーズ
│   ├─ state.json                              任意：内部状態＋連続 voice_emotion（すべて 0.0〜1.0）
│   ├─ state_simulation_rule.md                任意：状態遷移ルール
│   ├─ associative_routes.json                 任意：記憶しおりルート
│   └─ sessions/                               任意：ルームごとの手元メモ
├─ 10_SOURCE/                                  任意：公式一次情報・セリフDB・セリフ生データ
├─ 20_INTERPRETATION/                          任意：深層心理考察・関係性分析・多角視点メモ
└─ long_term_memory/                           任意：長期記憶（日記・人物・プロジェクト。Heartbeat 思い出想起の対象）
    ├─ people/
    └─ projects/
```

空のフォルダは無くていい（取り込む時に作る）。

## `character.json`

| 項目 | 要る？ | 中身 |
| :--- | :---: | :--- |
| `character_id` | 任意 | 無ければフォルダ名。英小文字・数字・`_`・`-` |
| `display_name` | ★ | 画面に出る名前。「姓 名」なら名が呼び名になる |
| `provider.adapter` | ★ | `gemini` / `anthropic` / `webhook`（非API・外部エージェント連携） |
| `provider.model_chat` / `model_work` | 任意 | 雑談用・作業用のモデル。無ければ既定 |
| `provider.options` | 任意 | `webhook` 時の `endpoint` / `status_url` / `cancel_url` / `health_url` / `secret_env` 等 |
| `aliases` | 任意 | `@` で呼べる別名 |
| `talk_screen` | 任意 | トーク画面の名前（`vanilla` など） |
| `sleep_words` | 任意 | 蒸留のきっかけになる言葉 |
| `icon` | 任意 | アイコン画像のファイル名（`icon.png` を置くなら書かなくていい） |
| `emotion_modes` | 任意 | モードごとの初期 `voice_emotion`（`joy/anger/sorrow/fun`、各 `0.0〜1.0`） |
| `affection` | 任意 | 好感度の段階。最初から親密なキャラは `enabled: false` のままでよい |
| `heartbeat` | 任意 | 自発話しかけ設定（`memory_recall: true` で過去の思い出・進行中トピックを自動想起） |

## 感情値と状態値（0.0〜1.0 デルタ駆動）

* `joy` / `anger` / `sorrow` / `fun` および `affection` / `anxiety` / `boredom` / `combat_focus` / `curiosity_wait` はすべて **`0.0〜1.0` の範囲だけで連続的に動く**（個別の上限・下限ロックや好感度の日次上限 `per_day_max` は既定なし）。
* キャラは会話の流れに応じて文頭に相対増減タグ（例：`[EMO: joy+0.15, sorrow-0.20, affection+0.03, anxiety-0.30]` / `[STATE: combat_focus+0.30]`）を出せる。タグは画面にも声にも出ない。`affection` だけは増減（+/-）のみで、1発言で合計 ±0.05 まで（`=` の直接指定は無視、好感度の段階が OFF のキャラは動かない）。

## 好感度の段階（`character.json` の `affection`）

初対面から段階的に距離を縮めたいキャラ向け（雛形では OFF：`"enabled": false`）。最初から関係が築かれているキャラは OFF のまま、`state.json` とデルタ増減タグだけで自然に運用できる。

```json
"affection": {
  "enabled": false,
  "initial": 0.3,
  "levels": [
    {"min": 0.0,  "label": "Lv.1 はじめまして", "tone": "まだ距離を置いて、なれなれしくしない。"},
    {"min": 0.35, "label": "Lv.2 話し慣れてきた", "tone": "軽い冗談を少し足してよい。"},
    {"min": 0.7,  "label": "Lv.3 気心の知れた仲", "tone": "くだけた言い方を自然に足してよい。"}
  ],
  "growth": {"per_message": 0.01, "per_day_max": 0.0},
  "cheats": {}
}
```

## 取り込めない時

画面に足りない物が ✕ で出る。よくあるのは：

* `character.json` が無い、JSON として壊れている
* `display_name` か `provider.adapter` が無い
* `00_AGENT/00_PERSONA_*.md` が無い
* 同じIDのキャラがもういる（フォルダ名か `character_id` を変える）
