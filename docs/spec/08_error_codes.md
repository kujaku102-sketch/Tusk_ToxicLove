# 08. TTL 固有エラーコード（`program_id=TTL`）

Tusk_core `ERROR_POLICY.md` / `ERROR_CODES.md` に従う `[A5]`。共通コード（`F000-F199` / `M000-M199`）は Tusk_core のものをそのまま使う。ここに書くのは TTL 固有のものだけ。番号を足す時はこの表に追記する。`F300` 以降も必要に応じて使う。

## 使う共通コード（抜粋）

| Code | 使う場面 |
| :--- | :--- |
| `F042` | Tools のパスが許可された場所の外に出た（ワークスペースの外でユーザーが断った・聞けない、`read_memory` の許可一覧の外） |
| `F182` | ユーザーが CUI で止めた（外側の実行機構だけが出す） |
| `M021` | リトライを予定した（レート制限など） |
| `M040` | キャラ定義・拡張宣言に不足がある |
| `M180` | ユーザーに見てほしいが止めない |

## 強制停止（F）

| Code | Name | 条件 |
| :--- | :--- | :--- |
| `F200` | adapter_auth_failed | API キーがない・無効（環境変数を確認） |
| `F201` | adapter_unavailable | アダプタが読み込めない・未有効化 |
| `F202` | model_not_found | 指定したモデルIDが使えない |
| `F203` | provider_fatal | リトライしても LLM 呼び出しが失敗した |
| `F204` | daily_token_limit | 今日使ったトークンが `limits.daily_tokens` を超えたので、発言を受けない（0 なら上限なし） |
| `F220` | memory_layout_invalid | キャラの記憶フォルダ構成が壊れている |
| `F221` | distill_failed | 蒸留が途中で失敗した（手元メモは消さない） |
| `F222` | memory_sync_failed | 記憶の commit・fetch・push が失敗した（ぶつかりは自動で合流するので、ここには来ない） |
| `F223` | memory_sync_setup_failed | 記憶の同期先を決められない（公開リポ・配布物のリポ・gh が無い・リポが無い・フォルダが無い・TTL の中のフォルダ など） |
| `F240` | surface_log_write_failed | 表面ログに書けない |
| `F260` | api_bind_failed | ローカル API のポートを開けない |
| `F280` | room_invalid | ルーム定義が壊れている |
| `F281` | turn_failed_unexpected | 発言の処理中に想定していない例外が出た（ネット切れなど）。その部屋の発言だけ止めて、画面に知らせる |
| `F300` | secret_path_denied | AI のツールがワークスペース内の秘密の場所（`.env`・`.git`・`secrets`・`*.pem` など）を読み書きしようとしたので止めた。そのツール呼び出しだけ止まり、会話は続く |

## 軽度問題（M）

| Code | Name | 条件 |
| :--- | :--- | :--- |
| `M200` | rate_limited | レート制限。リトライする |
| `M201` | context_rotated | 文脈が上限の7割を超えたので蒸留してセッションを作り直した |
| `M202` | context_cache_unavailable | Gemini の文脈キャッシュを作れない・期限が切れた。キャッシュなし（今までどおり）で送る |
| `M203` | context_precheck_distilled | 送る前に組んだ文脈の推定トークンが上限の7割を超えそうなので、送る前に蒸留して組み直した |
| `M204` | context_precheck_trimmed | 蒸留しても7割に収まらないので、古い履歴（Layer C）を外した・今回の発言の途中を省いて送った |
| `M205` | session_store_rebuilt | 履歴の控え（SessionStore）が正本の手元メモ③とずれていたので、手元メモから組み直した |
| `M206` | auto_token_limit | 今日使ったトークンが `limits.auto_daily_tokens` を超えたので、Heartbeat と放っておいた時の蒸留を止めた（その日1回だけ記録） |
| `M220` | distill_scheduled | 24時間経過で蒸留を予約した |
| `M221` | pipe_log_write_failed | ToxicPipes: `sessions/<room_key>.md` / `clipboard.md` への追記失敗（会話は継続） |
| `M222` | pipe_clip_limit_exceeded | ToxicPipes: クリップボードの1セッション上限超過 |
| `M223` | pipe_memory_not_found | ToxicPipes: `read_memory` の指定記憶ファイルが存在しない |
| `M224` | pipe_bookmark_index_broken | ToxicPipes: `associative_routes.json` の読み込み失敗（しおり注入をスキップ） |
| `M225` | pipe_fulltext_unavailable | ToxicPipes: sqlite3 に FTS5 が無く、しおりの全文検索を使えない（辞書のしおりだけで続ける） |
| `M226` | scratchpad_archived | 全メモが閾値を超えたのに蒸留できなかったので、未蒸留分を `sessions/archive/` へ退避した（次の蒸留で拾う） |
| `M227` | scratchpad_archive_failed | 全メモの退避を書けなかった（手元メモは消さずに続ける） |
| `M228` | memory_auto_merged | 別の端末の記憶とぶつかったので、git の履歴で自動で合流させた（合わせたファイルを記録） |
| `M229` | memory_git_unavailable | git が入っていないので、裏の git が ON のキャラも git 無しで続ける |
| `M230` | pipe_semantic_unavailable | ToxicPipes: しおりの意味検索を名指しで選んだのに使えない（`gemini` で GEMINI_API_KEY が無い・`local` で fastembed が入っていない）。辞書と全文検索だけで続ける |
| `M231` | pipe_semantic_failed | ToxicPipes: 埋め込みの呼び出しに失敗した（タイムアウト・API エラー・モデルが落とせない）。その回は意味検索なしで続ける。落ちっぱなしの間は 1 回だけ記録 |
| `M232` | memory_sync_skipped | 記憶の同期先：両方で同じ長さの別の中身になっていたので手元を送った（向こうの版はぶつかり画面に残る）、または外部ツール（gdrive）の担当なので本体では送らなかった |
| `M233` | memory_pull_slow | 記憶の同期先からの取り込みが、文脈を組む前の待ち時間（`memory.pull_wait_sec`）に間に合わなかった。会話は先に進み、取り込みは裏で続く |
| `M240` | filtered_text | 整形でキャラっぽくない文字を捨てた |
| `M241` | forced_split | 句読点がなく25文字で強制分割した |
| `M242` | turn_meta_missing | `<turn_meta>` が ON のキャラが meta を出さずに話した。言葉はそのまま流し、状態値はいまのまま |
| `M243` | turn_meta_repaired | `<turn_meta>` が壊れていた（閉じタグ抜け `no_close`・JSON が読めない `bad_json`・長すぎ `overflow`）ので、中身を捨てて言葉だけ拾った。状態の書き込みに失敗した時も（`turn_meta_state`） |
| `M260` | extension_error | 拡張機能が例外を出したので、その拡張だけ止めた |
| `M261` | api_origin_refused | ローカル API に別のサイト（許可していない Origin / Host）から来たので断った |
| `M262` | api_token_refused | ローカル API にトークン（runtime/core.token）が無い・違う接続が来たので断った |
| `M270` | keys_store_unreadable | keys.dpapi が読めない（壊れた・別の Windows ユーザーで作った）。消さずに `keys.dpapi.unreadable-<日時>` へ退けてから新しく保存した |
| `M280` | a2a_hop_limit | 掛け合いが上限に達して打ち切った |
| `M281` | turn_cancelled | 割り込みで生成を止めた |
| `M282` | tool_step_limit | 1回の発言でツールを呼べる回数（`agent.max_steps`）に達したので、言葉で答えさせた |
| `M300` | web_fetch_blocked | web_fetch がローカル・社内向けのアドレスを読もうとしたので断った |
| `M301` | web_search_failed | web_search の検索元が使えなかった（キーが無い・失敗した） |
| `M302` | image_generate_failed | generate_image で描けなかった（GEMINI_API_KEY が無い・モデルが断った・画像が返ってこない） |
| `M303` | secret_path_refused | 秘密の場所へのツール呼び出しを止めた（F300）、または秘密の場所が出てくる run_cmd を確認に回した |
| `M304` | secret_redacted | ツールの結果に API キーなどの値が混ざっていたので伏せ字にした（値は記録しない） |
| `M320` | reminder_fired_late | カーネルが止まっていた間にリマインダーの時刻が過ぎたので、遅れて話しかけた |
| `M321` | reminder_os_schedule_failed | リマインダーを OS のスケジューラ（Windows はタスク スケジューラ）に予約できなかった。その分は TTL が動いている間だけ届く |
| `M322` | reminder_os_notify_failed | OS の通知（トースト・notify-send）を出せなかった。チャットには今までどおり出す |
| `M330` | voice_transcribe_failed | 🎤 の文字起こしに失敗した（GEMINI_API_KEY が無い・読めない音声など） |

## 書き換えの控え（changes.py）

| Code | Name | 条件 |
| :--- | :--- | :--- |
| `F340` | change_revert_failed | 戻そうとした発言の控えが無い・控えの中身が消えている |
| `M340` | change_not_kept | ファイルが大きすぎて（`changes.max_file_kb` 超え）控えを取らなかった。差分は出せず、戻せない |
| `M341` | change_revert_conflict | 戻そうとしたファイルが、その発言のあとで変わっていたので戻さなかった（上書きしていいなら force で戻す） |
| `M350` | model_list_failed | API からモデルの一覧を取れなかった（キーが無い・通信できない）。一覧は今キャラが使っているモデルだけになる。手で ID を入れれば選べる |

## 内蔵ブラウザ（browser.py）

| Code | Name | 条件 |
| :--- | :--- | :--- |
| `M360` | browser_unavailable | ブラウザを持つ画面（TTL のアプリ）がつながっていない。CUI だけ・普通のブラウザで開いた画面では browser_* ツールは出ない |
| `M361` | browser_op_failed | ブラウザの操作が失敗した・返事が来なかった（窓を閉じた・ページが変わった・「触らないで」中など） |
| `M362` | browser_write_refused | 普通のリンク以外を押す・文字を入れるのを、ユーザーが断った／時間切れ／`browser.write_policy` が deny |

## 中立ハブ（neutral_hub.py）

| Code | Name | 条件 |
| :--- | :--- | :--- |
| `M370` | hub_model_unavailable | サバスちゃんが使うモデルが無い（Anthropic / Gemini のキーが無い・アダプタが使えない）。材料は読んだ位置を進めずに残し、次の巡回で読み直す |
| `M371` | hub_crawl_failed | 巡回の途中で失敗した（フィードが読めない・モデルの返事が JSON じゃない・inbox のファイルを動かせない）。その回は飛ばす |

## 許可（permissions.py）

| Code | Name | 条件 |
| :--- | :--- | :--- |
| `M380` | always_allow_added | 承認画面の「〜を常に許可」で、プログラム・サイト・フォルダを白リストに足した（記録だけ） |

## MCP クライアント（mcp_client.py）

| Code | Name | 条件 |
| :--- | :--- | :--- |
| `M390` | mcp_server_failed | mcp.json の MCP サーバーの設定が読めない・起動や接続に失敗した（そのサーバーだけ外して続行） |

## 着脱可能モジュール（module_host.py）

| Code | Name | 条件 |
| :--- | :--- | :--- |
| `F395` | module_disabled | `settings.json` の `modules.enabled` で無効化されている機能モジュールの RPC コマンドが呼ばれた |
| `M394` | module_lifecycle_failed | 機能モジュールの読み込み・起動・停止に失敗した（そのモジュールだけスキップしてコアは続行） |
