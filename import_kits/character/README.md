# キャラフォルダ 説明書

このフォルダ（`new_char/`）を書き換えて、フォルダごと TTL の画面に落とすとキャラが増える。
CUI なら `ttl import <このフォルダ>`。

## 形

```
new_char/                      ← フォルダ名はキャラID（英小文字・数字・_・-）
├─ character.json              ★ 要る
├─ 00_AGENT/
│   └─ 00_PERSONA_<名前>.md    ★ 要る（1つ以上）
├─ icon.png                    任意（png / jpg / webp / gif、2MB まで。無ければ頭文字）
├─ focus_cache/
│   ├─ landmine.md             任意：言ってはいけないこと
│   ├─ current_focus.md        任意：今気にしていること
│   └─ state.json など         任意：無ければ空で作る
├─ 10_SOURCE/                  任意：元資料
├─ 20_INTERPRETATION/          任意：解釈メモ
└─ long_term_memory/           任意：長期記憶
```

空のフォルダは無くていい（取り込む時に作る）。

## character.json

| 項目 | 要る？ | 中身 |
| :--- | :---: | :--- |
| `character_id` | 任意 | 無ければフォルダ名。英小文字・数字・`_`・`-` |
| `display_name` | ★ | 画面に出る名前。「姓 名」なら名が呼び名になる |
| `provider.adapter` | ★ | `gemini` か `anthropic` |
| `provider.model_chat` / `model_work` | 任意 | 雑談用・作業用のモデル。無ければ既定 |
| `aliases` | 任意 | @ で呼べる別名 |
| `talk_screen` | 任意 | トーク画面の名前（`vanilla` など） |
| `sleep_words` | 任意 | 蒸留のきっかけになる言葉 |
| `icon` | 任意 | アイコン画像のファイル名（`icon.png` を置くなら書かなくていい） |
| `affection` | 任意 | 好感度の段階。下を見て |

## 好感度の段階（character.json の `affection`）

話すほど距離が縮むキャラにしたい時に使う。雛形では OFF（`"enabled": false`）。キャラの一覧の ♡ でも切り替えられる。

```json
"affection": {
  "enabled": true,
  "initial": 0.12,
  "levels": [
    {"min": 0.0,  "label": "Lv.1 はじめまして", "tone": "まだ距離を置いて、なれなれしくしない。"},
    {"min": 0.35, "label": "Lv.2 話し慣れてきた", "tone": "軽い冗談を少し足してよい。"},
    {"min": 0.7,  "label": "Lv.3 気心の知れた仲", "tone": "くだけた言い方を自然に足してよい。"}
  ],
  "growth": {"per_message": 0.01, "per_day_max": 0.05},
  "cheats": {}
}
```

| 項目 | 中身 |
| :--- | :--- |
| `enabled` | ON/OFF |
| `initial` | 好感度の初期値（0〜1）。最初に話しかけた時にここから始まる |
| `levels[].min` | その段階に入る好感度（閾値） |
| `levels[].label` | 段階の名前（キャラは口に出さない） |
| `levels[].tone` | その段階の口調・距離感。毎ターン発言の前に添わる |
| `levels[].mode` | 任意：その段階の基本の話し方モード（`emotion_modes` の名前） |
| `levels[].heartbeat_directives` | 任意：その段階だけ、放っておかれた時の話しかけ方を上書き（`{"1": "…", "2": "…"}`） |
| `growth.per_message` / `per_day_max` | 話しかけるたびに上がる量と、1日に上がる上限 |
| `cheats` | 任意：合言葉 → 好感度。チャットにその言葉だけ打つとその値になる |

`levels` を書かずに `enabled` だけ true にすると、控えめな共通の3段階を使う。

## ペルソナ（00_AGENT/00_PERSONA_*.md）

口調・一人称・ユーザーの呼び方・してはいけないことを書く。中身の作り方は `INSTRUCTIONS.md`。

## 取り込めない時

画面に足りない物が ✕ で出る。よくあるのは：

* `character.json` が無い、JSON として壊れている
* `display_name` か `provider.adapter` が無い
* `00_AGENT/00_PERSONA_*.md` が無い
* 同じIDのキャラがもういる（フォルダ名か `character_id` を変える）
