---
name: ttl-memory-sync
description: Synchronize Tusk_ToxicLove (TTL) character memories non-destructively with per-character GitHub private repositories (e.g. Nanakiba-Tasko) or Google Drive folders/Docs (e.g. Hiro HIRO folder). Use when the user asks to sync, pull, or push character memories, diary logs, or state between TTL and GitHub or Google Drive.
---

# TTL Memory Sync Skill

## Purpose
Keep TTL local character memories (`%APPDATA%\Tusk_ToxicLove\characters\<char_id>\`) synchronized with external character homes (private GitHub repos or Google Drive Docs/folders) without deleting memories or contaminating development assets.

## Safety Rules
1. **Always run `--dry-run` first** before a live `push` or `sync`, and review the planned actions.
2. **Never commit personal repo IDs, Drive file IDs, or OAuth tokens** to `Tusk_ToxicLove`. Private sync mappings live exclusively in `%APPDATA%\Tusk_ToxicLove\memory_sync.json`.
3. **Never delete entries**: `diary_log.md` uses section-level (`## `) non-destructive union merge; `state.json` merges by timestamp while preserving cumulative flags (`private_mode_unlocked`, `events_cleared`, `event_cooldowns`).
4. **Never sync public or distribution repos** (`Tusk_ToxicLove` is hard-blocked).

## Commands
Run from the root of the Tusk_ToxicLove checkout (paths below are repo-relative). Use Python 3.12+ (`py -3` on Windows if `python` is not on PATH), with `google-api-python-client` installed for Drive targets and `gh` CLI authenticated for GitHub targets. The entry point is `tools/memory_sync/ttl_memory_sync.py` (`status` / `pull` / `push` / `sync`, `--char <id|all>`, `--dry-run`, `--config`, `--ttl-home`, `--json`); see `tools/memory_sync/README.md`.

```powershell
# Inspect diff status without modifying anything
python tools/memory_sync/ttl_memory_sync.py status --char all

# Dry-run sync for a specific character
python tools/memory_sync/ttl_memory_sync.py sync --char nanakiba_tasko --dry-run
python tools/memory_sync/ttl_memory_sync.py sync --char hiro_personal --dry-run

# Execute pull / push / bidirectional sync
python tools/memory_sync/ttl_memory_sync.py pull --char hiro_personal
python tools/memory_sync/ttl_memory_sync.py sync --char all
```

The TTL core also has its own per-character / per-group sync targets (`ttl memory status`, `ttl memory target <char> github|drive|none ...`, `ttl memory sync <char>`); prefer those when the target is configured in TTL itself.

## Recovery
Before overwriting any local file, a timestamped backup is written to:
`%APPDATA%\Tusk_ToxicLove\characters\<char_id>\.sync_backups\<YYYYMMDD-HHMMSS>\`
