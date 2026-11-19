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

## ペルソナ（00_AGENT/00_PERSONA_*.md）

口調・一人称・ユーザーの呼び方・してはいけないことを書く。中身の作り方は `INSTRUCTIONS.md`。

## 取り込めない時

画面に足りない物が ✕ で出る。よくあるのは：

* `character.json` が無い、JSON として壊れている
* `display_name` か `provider.adapter` が無い
* `00_AGENT/00_PERSONA_*.md` が無い
* 同じIDのキャラがもういる（フォルダ名か `character_id` を変える）
