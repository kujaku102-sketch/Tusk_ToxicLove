# 拡張フォルダ 説明書

このフォルダ（`sample_ext/`）を書き換えて、フォルダごと TTL の画面に落とすと拡張が入る。
入れただけでは動かない。設定 › 拡張 で自分で有効にする（他人のコードが動くので）。
CUI なら `ttl import <このフォルダ>`。仕様は docs/spec/06。

## 形

```
sample_ext/            ← フォルダ名は extension_id と同じにする
├─ extension.json      ★ 要る
└─ main.py             module の時だけ要る（entry に書いた .py）
```

## extension.json

| 項目 | 要る？ | 中身 |
| :--- | :---: | :--- |
| `extension_id` | ★ | 英数字・`_`・`-`。フォルダ名と同じ |
| `kind` | ★ | `log_reader`（TTL の外で表面ログを読む）か `module`（TTL の中で動く） |
| `entry` | module なら ★ | 読み込む `.py` のファイル名 |
| `sends_events` | 任意 | 入力を返すなら `touch` / `voice_text` |
| `capabilities` | 任意 | 入力を返すなら `post_ext_event` |
| `speakers` | 任意 | 担当するキャラID |
| `core_compatibility.ttl_surface_schema` | 任意 | 書くなら `1` |

## module の .py

関数を書いた分だけ呼ばれる。例外を出すとその拡張だけ止まる（M660）。

```python
def on_raw_text(ctx, text):          # 整形の前。文字を返すと差し替わる
    return text

def on_speech_chunk(ctx, record):    # 表面ログに書く前。dict を返すと差し替わる
    return record

def on_room_change(ctx, room_id, members):
    pass
```

## 取り込めない時

画面に足りない物が ✕ で出る。よくあるのは `kind` の書き間違い、module なのに `entry` の .py が無い、同じIDの拡張がもうある。
