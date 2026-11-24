# TTL 裏のIDE機能・起動／動作最適化メモ

> **作成日**: 2026-11-24  
> **対象**: `Tusk_ToxicLove (TTL)` (`796a095` 時点の実装精査に基づく差分バックログ)  
> **目的**: 対話ハーネスとして先行進化している TTL に対し、「裏のIDE」としての最低限の開発基盤と、起動・毎ターンの軽快さを底上げするための改善ポイントを整理する。

---

## 1. 現状の強み（すでに揃っている要素）

- **発言単位の変更追跡と巻き戻し**: `backend/ttl/changes.py` ＋ `src/js/changes.js`（`write_artifact` / `edit_artifact` / `run_cmd` の前後スナップショット比較、Monaco Diff、1ファイル単位・ターン単位のリバート）。
- **選択範囲メンションと自動リロード**: `src/js/editor.js` / `src/js/side.js`（`Ctrl+L` 選択チップ、画像・Markdown プレビュー、`turn.end` での自動再読込）。
- **意味検索の遅延＆非同期設計**: `backend/ttl/toxic_pipes/semantic.py`（SDK / `fastembed` の遅延インポートとバックグラウンドスレッド更新）。

---

## 2. 不足している「裏のIDE」基本機能（優先度順）

### P0: 最優先（これがないと実作業で詰まりやすい）

1. **`_ws_list` のビルド成果物・仮想環境除外漏れ**
   - **現状**: `backend/ttl/server.py` の `_ws_list` が `.git` のみ除外して `root.rglob("*")` を実行している（`backend/ttl/changes.py` の `SKIP_DIRS` と未統一）。
   - **問題**: Rust (`target/`) や Python (`.venv/`, `__pycache__/`) や JS (`node_modules/`) を含むワークスペースを開くと、生成物だけで `WORKSPACE_LIST_MAX` に到達し、肝心のソースファイルがツリーから溢れる。
   - **対応**: `changes.py` の `SKIP_DIRS` を共有し、`os.walk` / `os.scandir` でディレクトリ単位に枝刈りする。

2. **GUI からのファイル作成・リネーム・削除・フォルダ作成**
   - **現状**: `server.py` には `workspace.list` / `workspace.read` / `workspace.write` のみ存在し、作成（空ファイル/フォルダ）・リネーム・削除の RPC がない。`src/js/side.js` の `#file-list` にも該当 UI がない。
   - **対応**: `workspace.create` / `workspace.mkdir` / `workspace.rename` / `workspace.delete`（削除時は安全確認 or ゴミ箱/控え）を追加し、右ペインのファイル操作口を揃える。

3. **エディタの複数タブ（開いているファイル保持）**
   - **現状**: `src/js/editor.js` が単一の `this.path` のみを保持しており、別ファイルを開くたびに未保存ダイアログ（`askUnsaved`）を挟んで前ファイルを閉じる作りになっている。
   - **対応**: 開いたファイルごとに Monaco の `ITextModel`（またはテキスト状態）とダーティ状態をタブ配列で保持し、2〜3ファイル間の往復をワンクリック／ショートカットで行えるようにする。

4. **実行出力／簡易コンソールタブ**
   - **現状**: エージェントが `run_cmd` を実行した標準出力・標準エラーはモデルへの戻り値にのみ渡され、右ペインに実行履歴やビルドログを落ち着いて読む場所がない。人間が手動でテストを1回叩く口もない。
   - **対応**: 右ペインのタブ（現在 `アーティファクト` / `表面ログ` の2つ）に3つ目「出力 / コンソール」を追加し、`run_cmd` 出力のストリーミング表示＋簡易コマンド実行口を提供する。

### P1: あると実作業が一気に快適になる機能

5. **ワークスペース横断の全文検索（Grep UI）**
   - **現状**: エージェント側には `search_files` ツールがあるが、画面側の `#file-filter` はファイル名フィルタのみ。
   - **対応**: 文字列検索モード切替を追加し、ヒットしたファイル＋行番号クリックでそのまま該当行へジャンプできるようにする。

6. **エージェント側ツールの `delete_artifact` / `move_artifact` 追加**
   - **現状**: `backend/ttl/tools.py` に作成・編集はあるが削除・移動がなく、整理のたびに `run_cmd`（確認ダイアログ待ち）を経由する必要がある。
   - **対応**: `changes.py` のスナップショット記録と連動する安全な削除・移動ツールを追加する。

7. **ワークスペース全体の `git status` / 変更一覧**
   - **現状**: ターン単位の差分（`changes.py`）は見られるが、ワークスペース全体で今どのファイルが未コミットなのかを俯瞰するビューがない。

---

## 3. 動作の重さ・起動の最適化ポイント

1. **`_ws_list` の枝刈り走査化（`rglob` → `os.walk` / `scandir`）**
   - `rglob("*")` は除外ディレクトリの中まで走査してからフィルタするため遅い。`dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]` による事前枝刈りに変更する。

2. **`turn.end` ごとの無条件リフレッシュ削減**（`src/js/main.js`）
   - **現状**: 通常の雑談ターン終了時でも毎回 `renderHistory()` ＋ `refreshRooms()` ＋ `refreshFilesSoon()` ＋ `reloadOpenFile()` ＋ `refreshReminders()` をすべて呼んでいる。
   - **改善**: ファイル一覧の更新（`refreshFilesSoon`）は、`write_artifact` / `edit_artifact` / `run_cmd` 等で実際にファイル変更が発生したターンだけカーネルからイベント（例: `workspace.changed`）を出して実行する。また履歴描画も差分追記に寄せる余地がある。

3. **フロントエンド起動直後の直列 `await` 並列化＆遅延初期化**（`src/js/main.js`）
   - **現状**: `Core.onOpen` で `gui.config` → `character.list` → `loadGui()` → `refreshRooms()` → `selectRoom()` → `refreshFiles()` を直列で待っている。
   - **改善**: 依存のない初期化呼び出しを `Promise.all` で並列化し、さらに右ペインが閉じている（`no-side`）間は `refreshFiles()` と Monaco 初期化（`startEditor`）を「右ペインまたはファイルを開いた瞬間」まで遅延させる。

4. **Python カーネルのコールドスタート短縮（アダプタの Lazy Import）**（`backend/ttl/kernel.py`, `backend/ttl/adapters/`）
   - **現状**: 起動時の `AdapterRegistry` 初期化で有効アダプタ（`google-genai` / `anthropic` 等）を読み込むため、`ttl-core serve --attach` がポートを出すまでに SDK の重いインポート時間が乗る。
   - **改善**: `semantic.py` と同様に、各プロバイダ SDK の `import` を最初の発話リクエスト時まで遅延させる。

5. **オフライン時の Monaco CDN タイムアウト待ち回避**（`src/js/editor.js`）
   - 同梱 Monaco（`./vendor/monaco/vs` や `/vendor/monaco/vs`）が見つからないオフライン環境では、`CDN_BASES` 2箇所に対して最大 `8000ms` のタイムアウト待ちが発生する可能性がある。設定または高速フォールバックで待ち時間を最小化する。
