"""settings.json（ユーザーデータ直下）。GUI も CUI も同じファイルを読み書きする。

API キーはここに書かない。環境変数だけ [A8]。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "schema_version": 2,
    "characters": {"enabled": ["nanakiba_iroha", "claude"]},
    "adapters": {
        "enabled": ["gemini", "anthropic", "deepseek", "openai_compat"],
        "cache_disabled_models": [],
        "deepseek": {
            "base_url": "https://api.deepseek.com/v1",
        },
        "openai_compat": {
            "preset": "openai",
            "base_url": "https://api.openai.com/v1",
            "api_key_env": "OPENAI_API_KEY",
        },
    },
    "extensions": {"enabled": []},
    # 着脱可能モジュール（Tusk_core 準拠）。空配列 [] にすると極小コア（対話＋3層記憶＋表面ログ＋認証）だけで動く
    "modules": {
        "enabled": [
            "ide_workspace",
            "neutral_hub",
            "autonomy",
            "browser_agent",
            "memory_sync",
            "mcp_bridge",
            "media_web",
        ],
    },
    "mcp": {"enabled": True, "allow_servers": []},
    "router": {
        "a2a": {"enabled": True, "max_hops": 4},
        "order": "member_order",
    },
    "context": {
        "recent_messages": 20,
        "rotate_ratio": 0.7,
        # 7割判定を送る前（組んだ文脈の推定トークン）でも見る。後（モデルが返した実測）は常に見る
        "precheck": True,
        "tool_compress_age": 2,
        "debug_dump": False,
    },
    # 返事を短い吹き出しに分けて連投する（split_reply.py、TTL だけ）。max_bubbles：1発言の吹き出しの上限、
    # sentences：空行が無くてもこの数の文で次の吹き出しへ。off_characters：分けないキャラ。グループは部屋の設定が勝つ
    "chat": {"split_reply": {"enabled": True, "max_bubbles": 4, "sentences": 2, "off_characters": []}},
    # 1回の発言でツールを呼べる往復の数。雑談も作業も同じ（違いはモデルの強さだけ）
    "agent": {"max_steps": {"chat": 24, "work": 24}},
    "tools": {
        # policy：ask（既定。聞いてから走らせる）/ allowlist / allow_all。
        # read_only_auto：policy が ask の時、読むだけのコマンド（ls、cat、git status など）は聞かずに通す。
        # .env・.git などが出てくるコマンドはどの policy でも聞く。
        # pass_env：キーらしい名前でも子プロセスに渡す環境変数（既定では API キー・トークンなどは抜いて渡す）
        "run_cmd": {"policy": "ask", "allowlist": [], "read_only_auto": True, "timeout_sec": 120,
                    "ask_timeout_sec": 300, "pass_env": []},
        # AI のファイル書き換え（write/edit/delete/move）。auto：そのまま書いて後で戻せる（既定）/ ask：書く前に差分を見せて聞く
        "write": {"policy": "auto"},
        # search: auto（Gemini のキーがあれば Google 検索、無ければ Claude の web_search）/ gemini / anthropic / off
        "web": {"enabled": True, "search": "auto", "search_model": None, "fetch_max_chars": 20000},
        # generate_image（Gemini の画像モデル。GEMINI_API_KEY が要る）
        "image": {"enabled": True, "model": "gemini-3.1-flash-image"},
        # ファイルのツールはワークスペースの中だけ。外は毎回聞く。allow_dirs：聞かずに触っていい外のフォルダ
        # （承認画面の「このフォルダを常に許可」で足される。permissions.py）
        "files": {"allow_dirs": []},
    },
    # developer_mode：コマンド・ブラウザ・ワークスペースの外を聞かずに全部通す。秘密の場所（.env・鍵・TTL の記憶）だけは守る
    "permissions": {"developer_mode": False},
    # 内蔵ブラウザ（browser.py / src-tauri/src/browser.rs）。ブラウザを持つ画面（TTL のアプリ）がつながっている時だけ使える。
    # write_policy：ask（既定。普通のリンク以外を押す・文字を入れる前に毎回聞く）/ deny（読むだけ）
    # allow_sites：押す・入れる前に聞かないサイト（承認画面の「〜を常に許可」で足される。example.com でサブドメインも）
    "browser": {"enabled": True, "write_policy": "ask", "allow_sites": []},
    # os_notify：OS の通知でも出す。Windows はタスク スケジューラに予約するので TTL を閉じていても届く（os_notify.py）
    "reminders": {"enabled": True, "check_interval_sec": 20, "os_notify": True},
    # 放っておかれたキャラが個チャで自分から話しかける（backend/ttl/heartbeat.py）。
    # キャラごとの ON/OFF と性格は character.json の heartbeat。characters は「書いてなければ ON にする」キャラ
    "heartbeat": {"enabled": True, "tick_sec": 60, "characters": [],
                  "recent_input_guard_sec": 180, "global_cooldown_sec": 300,
                  "os_notify": True,
                  # 全キャラ共通の上限・間隔。null は性格（preset）のまま。max_pings 0 は上限なし
                  "limits": {"max_pings": None, "min_gap_min": None, "min_idle_min": None}},
    # 中立ハブ（neutral_hub.py）：サバスちゃんが専用クロック（clock_sec / interval_min）で材料を見回って、
    # 話のタネ（seeds.json）とタスク付箋（stickies.json）を管理する。新しい材料が無ければモデルは呼ばない。
    # adapter：auto（Anthropic のキーがあれば claude-haiku-5-5、無ければ Gemini の Flash-Lite）/ anthropic / gemini / off。
    # sources：chat（ユーザー発言）・inbox（inbox/ のファイル）・trend（feeds の RSS）・browser（browser_urls）・github（github_repos）。
    # inject_on_chat：久々の会話（chat_idle_min 分以上空き）にも未消費シードを1枚添える（Heartbeat OFF キャラにも届く）
    "neutral_hub": {"enabled": True, "clock_sec": 60, "interval_min": 60, "adapter": "auto", "model": None,
                    "sources": {"chat": True, "inbox": True, "trend": True, "browser": True, "github": True},
                    "feeds": [], "browser_urls": [], "github_repos": [], "github_from_memory_sync": True,
                    "inject_prob": 0.6, "inject_on_chat": True, "chat_idle_min": 30,
                    "max_per_crawl": 5, "max_seeds": 500},
    # 同期先はキャラ・グループごと（ユーザーデータの memory_sync.json、memtargets.py）。ここには持たない
    "memory": {"git_interval_sec": 600,
               # 同期先からの取り込み：起動時・文脈を組む前・見回りで、キャラごとに pull_interval_sec に1回まで（0 で止める）。
               # 文脈を組む前は pull_wait_sec だけ待つ（間に合わなければ裏で続けて、会話は先に進む）
               "pull_interval_sec": 600, "pull_wait_sec": 5,
               # しおりの意味検索（埋め込み）。backend: auto（GEMINI_API_KEY があれば gemini、無くて fastembed が
               # 入っていれば local）/ gemini / local / off。min_score は null ならモデルごとの既定。
               # min_chars より短い発言（「うん」など）では埋め込みを呼ばない
               "semantic": {"backend": "auto", "model": None, "min_score": None, "min_chars": 4,
                            "timeout_sec": 3}},
    # keep_raw：蒸留し終えた全メモの生ログを sessions/archive/ に残す（false なら捨てる）
    "distill": {"idle_hours": 24, "check_interval_sec": 3600, "keep_raw": True},
    # AI が書き換えたファイルの控え（changes.py）。keep_turns：何発言分残すか。max_file_kb より大きいファイルは控えない
    "changes": {"enabled": True, "keep_turns": 300, "max_file_kb": 2048},
    # 画面だけの設定。theme：全体のトーク画面（null なら部屋ごとのまま。部屋で別のを選んだらそっちが勝つ）。
    # danmaku：チャットを見ていない時（右画面を触っている時）、キャラの発言を画面に流す。fx：toxic の画面効果。
    # portrait：本体トーク画面の軽量立ち絵。syntax：文字の配色（src/js/syntax.js）。preset は dark_plus / monokai など
    # （null はトーク画面の形に合わせる）、colors は役ごとの上書き {"link": "#rrggbb", …}
    "gui": {"theme": None, "danmaku": True, "portrait": True, "fx": {"crt": True, "tint": True, "bubbles": True},
            "syntax": {"preset": None, "colors": {}}},
    "server": {"host": "127.0.0.1", "port": 8765, "allowed_origins": [], "require_token": True},
    # 使いすぎの上限（1日のトークン数、0 で無し）。auto_daily_tokens を超えたら Heartbeat と放っておいた時の蒸留を止める。
    # daily_tokens を超えたら発言も受けない（F604）。数えるのは会話の応答だけ（埋め込み・検索・画像は入らない）
    "limits": {"auto_daily_tokens": 1_000_000, "daily_tokens": 0},
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _coerce(value: str) -> Any:
    """CUI の `ttl config set` で渡された文字列を JSON として読めれば読む。"""
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value


class Settings:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self._stamp: Any = None  # 最後に読んだ・書いた時のファイルの (mtime_ns, size)
        self.load()

    def _file_stamp(self) -> Any:
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def refresh(self) -> None:
        """ほかのプロセス（カーネルが動いている間の `ttl config set` など）がファイルを書き換えていたら読み直す。
        読み直さないと、古い中身のまま保存して相手の変更を消してしまう。"""
        stamp = self._file_stamp()
        if stamp is not None and stamp != self._stamp:
            try:
                self.load()
            except (OSError, ValueError):
                self._stamp = None  # 書きかけを読んだ時などは次の機会に読み直す

    def load(self) -> None:
        self._stamp = self._file_stamp()
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8") or "{}")
            self.data = _merge(DEFAULTS, raw)
            # 前の既定（雑談3／作業24）のまま保存されていたら、今の既定（どちらも24）に読み替える
            steps = (self.data.get("agent") or {}).get("max_steps") or {}
            if steps.get("chat") == 3 and steps.get("work") == 24:
                steps["chat"] = 24
            # schema 1 は run_cmd の既定が allow_all で、保存するとそのまま書き残っていた。2 で既定が ask に
            # なったので、1 のまま allow_all が残っていたら一度だけ ask に戻す（選び直せば 2 以降はそのまま）
            if int(raw.get("schema_version") or 1) < 2:
                rc = (self.data.get("tools") or {}).get("run_cmd") or {}
                if rc.get("policy") == "allow_all":
                    rc["policy"] = "ask"
                self.data["schema_version"] = 2
        else:
            self.data = copy.deepcopy(DEFAULTS)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        self._stamp = self._file_stamp()

    def get(self, key: str, default: Any = None) -> Any:
        self.refresh()
        node: Any = self.data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def set(self, key: str, value: Any, *, save: bool = True) -> None:
        if isinstance(value, str):
            value = _coerce(value)
        self.refresh()
        parts = key.split(".")
        node = self.data
        for i, part in enumerate(parts[:-1]):
            node = node.setdefault(part, {})
            if not isinstance(node, dict):  # 途中が値（数・文字）なら、その下には書けない
                raise ValueError(f"not_a_table:{'.'.join(parts[: i + 1])}")
        node[parts[-1]] = value
        if save:
            self.save()
