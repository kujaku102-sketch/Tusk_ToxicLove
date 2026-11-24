# TTL 外部記憶同期ツール（GitHub / Google Drive）

TTL のキャラ個別記憶（`%APPDATA%/Tusk_ToxicLove/characters/<id>/`）を、キャラ専用の **GitHub 非公開リポジトリ**（例：`Nanakiba-Tasko`）や **Google Drive フォルダ**（例：篠澤広 `HIRO`、Google Docs 形式対応）と非破壊同期する独立ツール。

## 原則（安全設計）
- **極小コア分離**：TTL コア（`ttl-core.exe`）へ Google API 等を同梱せず、外部ツール＋エージェント Skill として分離。
- **非破壊・削除なし**：`diary_log.md` は `## ` 見出し単位のユニオンマージ、`state.json` はタイムスタンプ比較＋累積フラグ保護。上書き前には必ず `.sync_backups/<日時>/` へローカルバックアップを作成。
- **パス限定**：GitHub 同期は `long_term_memory/` や `focus_cache/` の指定ファイルのみ同期し、リポ側の開発資産（`scripts/`, `3d/` 等）や端末固有の `focus_cache/sessions/` は触らない。
- **秘密・ID 分離**：個人のリポジトリ名や Drive ファイル ID はリポジトリに書かず、ユーザーデータ直下の `memory_sync.json` にのみ置く。

## 使い方
```powershell
python tools/memory_sync/ttl_memory_sync.py status
python tools/memory_sync/ttl_memory_sync.py sync --char nanakiba_tasko --dry-run
python tools/memory_sync/ttl_memory_sync.py sync --char hiro_personal --dry-run
python tools/memory_sync/ttl_memory_sync.py sync --char all
```
