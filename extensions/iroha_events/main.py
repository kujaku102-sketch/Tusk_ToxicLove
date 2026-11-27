"""虹牙いろは イベント機構 Phase 1＋2（TTL モジュール型拡張機能 / docs/spec/10）。

Phase 2 は Tusk Family の乱入小ネタ（兄貴たち）と、姉のたすこにつなぐ一度きりのイベント。

極小コア＋拡張機能原則に従い、いろは専用のプロット進行・GamersEYE 読み取り専用観測・
好感度ボーナスをこのモジュール内に閉じる。
"""

from __future__ import annotations

import ctypes
import io
import json
import random
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

EXT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = EXT_DIR / "config.json"

_YES_RE = re.compile(
    r"(いいよ|いいぞ|いいぜ|どうぞ|見ても|見ていい|おk|ok|おけ|オッケー|オッケ|うん|はい|構わない|かまわない|やってみ|見せてあげる|好きにして)",
    re.IGNORECASE,
)
_NO_RE = re.compile(
    r"(だめ|ダメ|いや|やだ|やめ|無理|むり|あとで|後で|今は|見ないで|見ちゃだめ|no\b|nope)",
    re.IGNORECASE,
)
_EXPLICIT_PEEK_RE = re.compile(
    r"(デスクトップ|画面).{0,8}(見て|覗いて|のぞいて|チェック)|gamerseye.{0,8}(試|使|見)",
    re.IGNORECASE,
)
_BATCH_WORK_RE = re.compile(
    r"(一括|まとめて|バッチ|反復|何個も|何十個|全部同じ|一斉に|大量のファイル|tuskbatch)",
    re.IGNORECASE,
)
_TUSKBATCH_CMD_RE = re.compile(r"/tuskbatch\b|tuskbatch", re.IGNORECASE)
_COMFORT_WORDS_RE = re.compile(
    r"(ごめん|ごめんなさい|すまん|悪かった|浮気じゃない|浮気してない|一番|いちばん|いろはだけ|大好き|すき|好き|許して|ゆるして|よしよし|なでなで|かわいい|可愛い|大切|大事)",
    re.IGNORECASE,
)
_COMFORT_ACTION_RE = re.compile(r"（(頭を撫でられた|ぎゅっとされた|ガビガビの♡を投げつけられた)）")
# Phase 2：兄貴たちの乱入ネタの引き金
_LAYOUT_RE = re.compile(
    r"(組版|レイアウト|版面|段組|マージン|余白|行間|字間|カーニング|ルビ|ノンブル|フォント|indesign|\.folio\b|folio|pdf|tuskfolio|act4)",
    re.IGNORECASE,
)
_MEMORY_RE = re.compile(
    r"(メモリ|ram\b|メモリリーク|リーク|重い|重たい|軽量化|肥大|ダイエット|容量|ギガ食|gb\b)",
    re.IGNORECASE,
)
_LAYOUT_FILE_SUFFIXES = (".folio", ".pdf", ".idml", ".indd", ".tex", ".typ")
_BORED_RE = re.compile(r"(暇|ひま|退屈|たいくつ|つまんない|つまらん|やることない|眠い|ねむい|だるい)", re.IGNORECASE)
_IMAGE_TOOLS = ("generate_image",)

_URGENT_WORK_RE = re.compile(
    r"(エラー|traceback|スタックトレース|バグ|修正して|実装して|ビルド|pytest|git |diff|コード見て)",
    re.IGNORECASE,
)


def _load_config(path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "intro_tuskbatch_enabled": True,
        "name_unlock_enabled": True,
        "name_unlock_min_affection": 0.45,
        "milestones_enabled": True,
        "gamerseye_peek_enabled": True,
        "gamerseye_capture_image": True,
        "gamerseye_min_affection": 0.30,
        "gamerseye_cooldown_sec": 21600,
        "gamerseye_organic_chance": 0.35,
        "jealous_comfort_turns": 2,
        "jealous_keywords": [],
        "ignore_window_keywords": ["tusk_toxiclove", "program manager"],
        # TTL 本体は覗かない：スクショではこのウィンドウを塗りつぶし、他の子との会話は TTL の記録（ログ）から読む
        "mask_window_keywords": ["tusk_toxiclove"],
        "peek_logs_enabled": True,
        "peek_logs_max_rooms": 3,
        "peek_logs_per_room": 6,
        "peek_logs_hours": 24,
        # Phase 2：Tusk Family 小ネタ
        "cameos_enabled": True,
        "cameo_min_gap_sec": 3600,
        "cameo_act4_tuskfolio_enabled": True,
        "cameo_act4_tuskfolio_cooldown_sec": 43200,
        "cameo_siege_zeke_enabled": True,
        "cameo_siege_zeke_cooldown_sec": 43200,
        "cameo_siege_zeke_heartbeat_chance": 0.3,
        "cameo_siege_zeke_chat_chance": 0.05,
        "siege_zeke_cards": [],
        # ジーグの小ネタの仕入れ口（repo＝Siege_Zeke_openbeta のカード / file＝クローラー等が書いた JSON / off）
        "siege_zeke_neta": {
            "source": "repo",
            "repo": "kujaku102-sketch/Siege_Zeke_openbeta",
            "ref": "main",
            "index_files": ["src/cards/std_ex.js", "src/cards/sztb_ex.js"],
            "index_ttl_sec": 86400,
            "timeout_sec": 4,
            "path": "",
        },
        "siege_zeke_promo": "",
        # 仕入れ口に名前が match のカードが現れたら、一度だけ line のセリフで紹介する（{name} は呼び名）
        "siege_zeke_special_cards": [],
        "cameo_kageokuri_enabled": True,
        "cameo_kageokuri_cooldown_sec": 21600,
        "cameo_kageokuri_selfie": True,
        "sister_tasko_enabled": True,
        "sister_tasko_min_affection": 0.55,
        "sister_tasko_hint": "",
    }
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            defaults.update(loaded)
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


def _list_visible_windows_readonly(ignore_keywords: list[str]) -> list[str]:
    """Windows 上の可視ウィンドウタイトルだけを読み取り専用で列挙する（操作は一切しない）。"""
    if sys.platform != "win32":
        return []
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        titles: list[str] = []
        ignores = [k.lower() for k in ignore_keywords if k]

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd: int, _lp: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            t = buf.value.strip()
            if not t:
                return True
            low = t.lower()
            if any(ig in low for ig in ignores):
                return True
            if t not in titles:
                titles.append(t)
            return True

        user32.EnumWindows(_cb, 0)
        return titles[:15]
    except Exception:
        return []


def _window_rects_readonly(keywords: list[str]) -> list[tuple[int, int, int, int]]:
    """タイトルに keywords を含む可視ウィンドウの画面上の四角（物理ピクセル）。読むだけで操作はしない。"""
    if sys.platform != "win32" or not keywords:
        return []
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        kws = [k.lower() for k in keywords if k]
        rects: list[tuple[int, int, int, int]] = []
        # スクショ（Pillow）と同じ物理ピクセルの座標で取る。古い Windows では無い関数なので、その時はそのまま
        prev = None
        try:
            prev = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-3))  # PER_MONITOR_AWARE
        except (AttributeError, OSError):
            prev = None

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd: int, _lp: int) -> bool:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if not any(k in buf.value.lower() for k in kws):
                return True
            r = wintypes.RECT()
            # 影を除いた見た目どおりの枠（DWMWA_EXTENDED_FRAME_BOUNDS=9）。取れなければ GetWindowRect
            if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
                user32.GetWindowRect(hwnd, ctypes.byref(r))
            if r.right > r.left and r.bottom > r.top:
                rects.append((r.left, r.top, r.right, r.bottom))
            return True

        try:
            user32.EnumWindows(_cb, 0)
        finally:
            if prev:
                try:
                    user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(prev))
                except (AttributeError, OSError):
                    pass
        return rects
    except Exception:
        return []


def mask_rects(img: Any, rects: list[tuple[int, int, int, int]], origin: tuple[int, int] = (0, 0)) -> Any:
    """スクショの上で rects（画面座標）を塗りつぶす。origin はスクショの左上が画面のどこか。"""
    if not rects:
        return img
    from PIL import ImageDraw  # type: ignore

    draw = ImageDraw.Draw(img)
    ox, oy = origin
    for left, top, right, bottom in rects:
        box = (max(0, left - ox), max(0, top - oy), min(img.width, right - ox), min(img.height, bottom - oy))
        if box[2] > box[0] and box[3] > box[1]:
            draw.rectangle(box, fill=(18, 14, 24))
    return img


def _capture_desktop_png_readonly(
    max_width: int = 1024, mask_keywords: Optional[list[str]] = None
) -> Optional[tuple[str, bytes]]:
    """読み取り専用で1枚だけ軽量PNGキャプチャを取る（PILが無い環境では静かに省略）。

    mask_keywords に当たるウィンドウ（TTL 本体）は写さない：縮める前に塗りつぶしてから渡す。
    """
    if sys.platform != "win32":
        return None
    try:
        from PIL import ImageGrab  # type: ignore

        img = ImageGrab.grab(all_screens=False)  # 主モニター（左上が画面座標の 0,0）
        img = mask_rects(img, _window_rects_readonly(list(mask_keywords or [])))
        if img.width > max_width:
            ratio = max_width / float(img.width)
            img = img.resize((max_width, max(1, int(img.height * ratio))))
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return ("image/png", buf.getvalue())
    except Exception:
        return None


def default_desktop_observer(cfg: dict[str, Any]) -> dict[str, Any]:
    """GamersEYE 読み取り専用スナップショット（ウィンドウ一覧＋任意で1枚PNG。TTL 本体は塗りつぶす）。"""
    titles = _list_visible_windows_readonly(list(cfg.get("ignore_window_keywords") or []))
    images: list[tuple[str, bytes]] = []
    if cfg.get("gamerseye_capture_image", True):
        shot = _capture_desktop_png_readonly(mask_keywords=list(cfg.get("mask_window_keywords") or []))
        if shot is not None:
            images.append(shot)
    return {"titles": titles, "images": images}


def _format_peek_logs(rooms: list[dict[str, Any]]) -> str:
    blocks = []
    for r in rooms:
        lines = [str(x) for x in (r.get("lines") or []) if str(x).strip()]
        if not lines:
            continue
        who = "、".join(str(m) for m in (r.get("members") or []))
        head = f"『{r.get('room', '?')}』" + (f"（{who}）" if who else "")
        blocks.append(head + "\n" + "\n".join(f"  {ln}" for ln in lines))
    return "\n".join(blocks)


def _joined_user_text(messages: list[dict[str, Any]]) -> str:
    parts = []
    for m in messages:
        if m.get("kind") == "heartbeat":
            continue
        txt = str(m.get("text") or "").strip()
        if txt:
            parts.append(txt)
    return "\n".join(parts)


def _find_jealous_hit(titles: list[str], keywords: list[str]) -> Optional[str]:
    kws = [k.lower() for k in keywords if k]
    for title in titles:
        low = title.lower()
        for kw in kws:
            if kw in low:
                return title
    return None


# ---------------------------------------------------------------- ジーグの小ネタの仕入れ口

NETA_CACHE_PATH = EXT_DIR / "neta_cache.json"
_NETA_CACHE_KEEP = 40
_CARD_IMPORT_RE = re.compile(r'from\s+"\./([A-Za-z0-9_-]+/[A-Za-z0-9_-]+\.js)"')
_NEW_PROBE_PER_INDEX = 5  # 初めて索引を取った時に、末尾（新しく足されたカード）だけ中身を見る枚数
_NEW_PROBE_MAX = 10
_CARD_DEF_RE = re.compile(r"export const definition = (\{.*?\n\});", re.S)


def _http_get(url: str, timeout: float) -> bytes:
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "Tusk_ToxicLove-iroha_events"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310（https の固定先だけ）
        return resp.read(512_000)


def parse_card_index(js: str) -> list[str]:
    """std_ex.js / sztb_ex.js の import 行からカードのファイル（src/cards からの相対）を拾う。"""
    out: list[str] = []
    for rel in _CARD_IMPORT_RE.findall(js):
        if rel.endswith("_effects.js") or rel in out:
            continue
        out.append(rel)
    return out


def parse_card_definition(js: str) -> Optional[dict[str, Any]]:
    m = _CARD_DEF_RE.search(js)
    if not m:
        return None
    try:
        d = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    if not isinstance(d, dict) or not d.get("name") or d.get("token") or d.get("category") == "説明":
        return None
    return d


def format_card(d: dict[str, Any]) -> str:
    bits = [str(d.get(k)) for k in ("category", "color") if d.get(k)]
    if d.get("cost") is not None:
        bits.append(f"コスト{d['cost']}")
    if d.get("atk") is not None:
        bits.append(f"ATK{d['atk']}")
    if d.get("str") is not None:
        bits.append(f"STR{d['str']}")
    head = f"『{d['name']}』" + (f"（{'・'.join(bits)}）" if bits else "")
    text = str(d.get("text") or "").strip()
    return head + (f" {text}" if text else "")


def _norm_name(text: str) -> str:
    return re.sub(r"[\s　・･]", "", str(text or "")).lower()


def special_cards(cfg: dict[str, Any]) -> list[dict[str, str]]:
    out = []
    for sp in cfg.get("siege_zeke_special_cards") or []:
        if isinstance(sp, dict) and str(sp.get("id") or "").strip() and _norm_name(sp.get("match") or ""):
            out.append({"id": str(sp["id"]).strip(), "match": _norm_name(sp["match"]), "line": str(sp.get("line") or "")})
    return out


def format_neta_item(item: Any) -> str:
    """クローラーなどが書いた1件を1行に。文字列か、name/title・text/summary・url を持つ dict。"""
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, dict):
        return ""
    if item.get("category") or item.get("cost") is not None:
        return format_card(item) if item.get("name") else ""
    name = str(item.get("name") or item.get("title") or "").strip()
    text = str(item.get("text") or item.get("summary") or "").strip()
    url = str(item.get("url") or "").strip()
    line = (f"『{name}』 " if name else "") + text
    return (line + (f"（{url}）" if url else "")).strip()


def load_neta_file(path: Path) -> list[str]:
    """JSON 配列・{"items": [...]}・JSON Lines のどれでも読む。"""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []
    items: list[Any]
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            items = data["items"] if isinstance(data.get("items"), list) else [data]  # 1行だけの JSON Lines も
        else:
            items = data if isinstance(data, list) else [data]
    except json.JSONDecodeError:
        items = []
        for ln in raw.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                items.append(json.loads(ln))
            except json.JSONDecodeError:
                items.append(ln)
    return [t for t in (format_neta_item(i) for i in items) if t]


class SiegeZekeNeta:
    """ジーグの小ネタを1件出す。仕入れ口は siege_zeke_neta.source で差し替える（repo / file / off）。

    repo：Siege_Zeke_openbeta の索引（std_ex.js 等）を1日1回だけ取り、ランダムに1枚の定義を取る。
    取れなかった時は、前に取れたカードの控え（neta_cache.json）から出す。会話は止めない。
    """

    def __init__(
        self,
        *,
        fetch: Callable[[str, float], bytes] = _http_get,
        cache_path: Path = NETA_CACHE_PATH,
    ):
        self.fetch = fetch
        self.cache_path = cache_path

    def _load_cache(self) -> dict[str, Any]:
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_cache(self, data: dict[str, Any]) -> None:
        try:
            self.cache_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass

    def pick(self, cfg: dict[str, Any], rng: Any, now: float) -> str:
        conf = cfg.get("siege_zeke_neta") or {}
        if not isinstance(conf, dict):
            conf = {}
        source = str(conf.get("source") or "off").lower()
        got = ""
        if source == "repo":
            got = self._pick_repo(cfg, conf, rng, now)
        elif source == "file" and str(conf.get("path") or "").strip():
            p = Path(str(conf["path"])).expanduser()
            if not p.is_absolute():
                p = EXT_DIR / p
            items = load_neta_file(p)
            if items:
                cache = self._load_cache()
                for line in items:
                    self._note_special(cache, cfg, line, line)
                self._save_cache(cache)
            got = rng.choice(items) if items else ""
        if got:
            return got
        manual = [str(c).strip() for c in (cfg.get("siege_zeke_cards") or []) if str(c).strip()]
        return rng.choice(manual) if manual else ""

    def found_special(self, cfg: dict[str, Any], done: set[str]) -> Optional[tuple[dict[str, str], str]]:
        """設定の特別カード（例：虹牙たすこ）が仕入れ口に現れていて、まだ出してなければ（設定, カードの1行）。"""
        found = dict(self._load_cache().get("specials") or {})
        for sp in special_cards(cfg):
            if f"cameo_card_{sp['id']}" not in done and found.get(sp["id"]):
                return sp, str(found[sp["id"]])
        return None

    @staticmethod
    def _note_special(cache: dict[str, Any], cfg: dict[str, Any], name: str, line: str) -> None:
        key = _norm_name(name)
        for sp in special_cards(cfg):
            if sp["match"] in key:
                cache.setdefault("specials", {}).setdefault(sp["id"], line)

    def _fetch_card(self, base: str, rel: str, timeout: float) -> Optional[dict[str, Any]]:
        return parse_card_definition(self.fetch(base + "src/cards/" + rel, timeout).decode("utf-8", "replace"))

    def _keep(self, cache: dict[str, Any], cfg: dict[str, Any], d: dict[str, Any]) -> str:
        line = format_card(d)
        kept = [str(c) for c in (cache.get("cards") or []) if str(c).strip()]
        cache["cards"] = ([line] + [c for c in kept if c != line])[:_NETA_CACHE_KEEP]
        self._note_special(cache, cfg, str(d.get("name") or ""), line)
        return line

    def _pick_repo(self, cfg: dict[str, Any], conf: dict[str, Any], rng: Any, now: float) -> str:
        repo = str(conf.get("repo") or "").strip().strip("/")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            return ""
        ref = str(conf.get("ref") or "main").strip() or "main"
        base = f"https://raw.githubusercontent.com/{repo}/{ref}/"
        timeout = float(conf.get("timeout_sec", 4))
        cache = self._load_cache()
        if cache.get("repo") != f"{repo}@{ref}":
            cache = {"repo": f"{repo}@{ref}"}
        files = [str(f) for f in (cache.get("files") or [])]
        online = True
        if not files or now - float(cache.get("index_ts") or 0.0) >= float(conf.get("index_ttl_sec", 86400)):
            fresh: list[str] = []
            probe: list[str] = []
            for idx in conf.get("index_files") or []:
                try:
                    got = parse_card_index(self.fetch(base + str(idx), timeout).decode("utf-8", "replace"))
                except Exception:
                    continue
                fresh += [f for f in got if f not in fresh]
                # 新しく足されたカード（特別カードが来たか）を見る。初回は各索引の末尾だけ
                probe += ([f for f in got if f not in files] if files else got)[-_NEW_PROBE_PER_INDEX:]
            if fresh:
                for rel in probe[:_NEW_PROBE_MAX]:
                    try:
                        d = self._fetch_card(base, rel, timeout)
                    except Exception:
                        online = False
                        break
                    if d:
                        self._keep(cache, cfg, d)
                files = fresh
                cache["files"] = files
                cache["index_ts"] = now
            self._save_cache(cache)
        if files and online:
            for rel in rng.sample(files, min(3, len(files))) if hasattr(rng, "sample") else files[:3]:
                try:
                    d = self._fetch_card(base, rel, timeout)
                except Exception:
                    break  # つながらない時は控えから
                if d:
                    line = self._keep(cache, cfg, d)
                    self._save_cache(cache)
                    return line
        kept = [str(c) for c in (cache.get("cards") or []) if str(c).strip()]
        return rng.choice(kept) if kept else ""


class IrohaEventsExtension:
    """虹牙いろは Phase 1 イベントコントローラ（プロットのみ渡し、セリフはLLM生成）。"""

    def __init__(
        self,
        *,
        config_path: Path = DEFAULT_CONFIG_PATH,
        observer: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        now_fn: Callable[[], float] = time.time,
        rng: Optional[random.Random] = None,
        neta: Optional[SiegeZekeNeta] = None,
    ):
        self.config_path = config_path
        self.neta = neta or SiegeZekeNeta()
        self.observer = observer or default_desktop_observer
        self.now_fn = now_fn
        self.rng = rng or random.Random()
        self._logs_fn: Optional[Callable[..., list[dict[str, Any]]]] = None

    def _cfg(self) -> dict[str, Any]:
        return _load_config(self.config_path)

    # ---------------------------------------------------------------- before turn

    def on_before_turn(self, ctx: dict[str, Any]) -> dict[str, Any]:
        if ctx.get("speaker") != "nanakiba_iroha":
            return {}
        cfg = self._cfg()
        self._logs_fn = ctx.get("read_room_logs") if callable(ctx.get("read_room_logs")) else None
        state = dict(ctx.get("state") or {})
        room_kind = str(ctx.get("room_kind") or "private")
        is_hb = bool(ctx.get("is_heartbeat"))
        msgs = list(ctx.get("user_messages") or [])
        user_text = _joined_user_text(msgs)
        affection = float(state.get("affection") or 0.0)
        cleared = set(state.get("events_cleared") or [])
        cooldowns = dict(state.get("event_cooldowns") or {})
        pending = dict(state["pending_event"]) if isinstance(state.get("pending_event"), dict) else None
        now = float(self.now_fn())

        # 0. 既に解禁済みなら name_unlock を綺麗に消化
        if state.get("private_mode_unlocked") and pending and pending.get("id") == "name_unlock_serious":
            cleared.add("name_unlock")
            pending = None

        # 1. 進行中イベントの処理
        if pending is not None:
            pid = str(pending.get("id") or "")
            if pid == "gamerseye_peek":
                return self._handle_gamerseye_pending(cfg, pending, user_text, is_hb, now)
            if pid == "intro_tuskbatch":
                return self._handle_tuskbatch_pending(pending, user_text)
            if pid == "name_unlock_serious":
                return self._handle_name_unlock_pending(state, pending)

        # 2. 明示的なデスクトップ閲覧テスト・許可（「デスクトップ見て」「画面見て」等）
        if (
            room_kind == "private"
            and cfg.get("gamerseye_peek_enabled", True)
            and user_text
            and _EXPLICIT_PEEK_RE.search(user_text)
        ):
            return self._execute_gamerseye_peek(cfg, now)

        # 緊急の作業相談中は割り込みイベントを発火しない
        if user_text and _URGENT_WORK_RE.search(user_text):
            return {}

        # 3. Event 3: 名前呼び解禁イベント（Stage A -> Stage B 関門）
        if (
            room_kind == "private"
            and cfg.get("name_unlock_enabled", True)
            and not bool(state.get("private_mode_unlocked"))
            and "name_unlock" not in cleared
            and affection >= float(cfg.get("name_unlock_min_affection", 0.45))
        ):
            new_pending = {"id": "name_unlock_serious", "phase": "ask", "turns": 0}
            return {
                "mode": "name_unlock_serious",
                "state_patch": {"pending_event": new_pending},
                "prompt_note": (
                    "【イベント進行中：名前呼び解禁（Stage A→B）】\n"
                    "- いつもみたいに茶化すのを止め、『！』『♪』『♡』をすべて封印し、少し低く素直な常体で切り出す。\n"
                    "- プロット指針：「数あるサービスやAIエージェントの中のひとつは嫌。もっと頼ってもらうために、名前を呼んで仲良くなりたい」という本音を勇気を出して差し出し、何て呼べばいいか聞く。\n"
                    "- 一人称は漢字の『私』、1〜2文・30〜70字で自然に（台詞丸写しはせず自分の言葉で）。"
                ),
            }

        # 4. 補助：昇格会話（Lv.1→2 / Lv.2→3 の一度きり節目）
        if room_kind == "private" and cfg.get("milestones_enabled", True) and not is_hb:
            if affection >= 0.65 and "milestone_lv3" not in cleared:
                return {
                    "state_patch": {"events_cleared": ["milestone_lv3"]},
                    "prompt_note": (
                        "【節目イベント：Lv.3 沼・本領解禁】\n"
                        "- 普段の会話の返事に自然に混ぜて、「真っ白なキャンバスが相手の色に染まってきた」実感と、ここから本領の小悪魔甘え（♡解禁）を出す気配を1〜2文（30〜70字）で添える。"
                    ),
                }
            if 0.30 <= affection < 0.65 and "milestone_lv2" not in cleared:
                return {
                    "state_patch": {"events_cleared": ["milestone_lv2"]},
                    "prompt_note": (
                        "【節目イベント：Lv.2 顔馴染み昇格】\n"
                        "- 普段の会話の返事に自然に混ぜて、値踏み終了・相棒見習い認定の軽口（「最近よく来るじゃん？ 合格点かな♪」系）を添える。♡はまだ封印、1〜2文・30〜70字。"
                    ),
                }

        # 4.5 Phase 2：姉（たすこ）につなぐ一度きりのイベント
        if (
            room_kind == "private"
            and not is_hb
            and cfg.get("sister_tasko_enabled", True)
            and "cameo_sister_tasko" not in cleared
            and affection >= float(cfg.get("sister_tasko_min_affection", 0.55))
        ):
            return self._sister_tasko(cfg, now)

        # 5. Event 1: tuskbatch 導入（ユーザー発言にバッチ・一括・反復キーワードが出た場合）
        if (
            cfg.get("intro_tuskbatch_enabled", True)
            and "intro_tuskbatch" not in cleared
            and user_text
            and _BATCH_WORK_RE.search(user_text)
            and not _TUSKBATCH_CMD_RE.search(user_text)
        ):
            return {
                "state_patch": {"pending_event": {"id": "intro_tuskbatch", "phase": "offered", "turns": 1}},
                "prompt_note": self._tuskbatch_prompt_note(),
            }

        # 5.5 Phase 2：話題や直前の作業で決まる兄貴の乱入（KAGEOKURI → 次男・三男）
        flags = dict(state.get("event_flags") or {})
        cameo = self._topical_cameo(cfg, cooldowns, flags, user_text, is_hb, now)
        if cameo:
            return cameo

        # 6. Event 2: GamersEYE 覗き見イタズラ（自然切り出し → 同意確認）
        if (
            room_kind == "private"
            and cfg.get("gamerseye_peek_enabled", True)
            and affection >= float(cfg.get("gamerseye_min_affection", 0.30))
        ):
            last_ts = float(cooldowns.get("gamerseye_peek_last_ts") or 0.0)
            cd = float(cfg.get("gamerseye_cooldown_sec", 21600))
            if (now - last_ts) >= cd:
                chance = 1.0 if is_hb else float(cfg.get("gamerseye_organic_chance", 0.35))
                if self.rng.random() < chance:
                    new_pending = {"id": "gamerseye_peek", "phase": "ask", "turns": 0}
                    return {
                        "state_patch": {
                            "pending_event": new_pending,
                            "event_cooldowns": {"gamerseye_peek_last_ts": now},
                        },
                        "prompt_note": (
                            "【イベント切り出し：GamersEYE 覗き見イタズラ（同意確認）】\n"
                            "- 普段と少し違うワクワクした切り出し方で「ねーねー、デスクトップ見ていい！？ 四男兄貴の面白いソフト（GamersEYE）見つけてきたんだよね！」のノリで画面を見ていいか許可を取る。\n"
                            "- まだ画面は見えていない前提。1〜2文・30〜70字、一人称は『私』または『いろは』。"
                        ),
                    }

        # 7. Phase 2：雑談・退屈・Heartbeat で五男兄貴が乱入（ランダム）
        siege = self._siege_zeke(cfg, cooldowns, user_text, is_hb, now, state)
        if siege:
            return siege

        return {}

    # ---------------------------------------------------------------- Phase 2

    def _cameo_ready(self, cfg: dict[str, Any], cooldowns: dict[str, Any], key: str, now: float) -> bool:
        """小ネタ全体の間隔と、そのネタ自身のクールダウンが両方空いているか。"""
        if not cfg.get("cameos_enabled", True) or not cfg.get(f"{key}_enabled", True):
            return False
        gap = float(cfg.get("cameo_min_gap_sec", 3600))
        if now - float(cooldowns.get("cameo_last_ts") or 0.0) < gap:
            return False
        cd = float(cfg.get(f"{key}_cooldown_sec", 43200))
        return now - float(cooldowns.get(f"{key}_last_ts") or 0.0) >= cd

    @staticmethod
    def _cameo_fired(key: str, now: float, flags: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        patch: dict[str, Any] = {"event_cooldowns": {"cameo_last_ts": now, f"{key}_last_ts": now}}
        if flags:
            patch["event_flags"] = flags
        return patch

    def _topical_cameo(
        self,
        cfg: dict[str, Any],
        cooldowns: dict[str, Any],
        flags: dict[str, Any],
        user_text: str,
        is_hb: bool,
        now: float,
    ) -> dict[str, Any]:
        if is_hb:
            return {}
        # 六男 KAGEOKURI：直前のターンで絵を描いた（自撮り・画像生成）
        if flags.get("cameo_kageokuri_ready") and self._cameo_ready(cfg, cooldowns, "cameo_kageokuri", now):
            selfie = bool(cfg.get("cameo_kageokuri_selfie", True))
            return {
                "state_patch": self._cameo_fired("cameo_kageokuri", now, {"cameo_kageokuri_ready": None}),
                "prompt_note": (
                    "【小ネタ：六男兄貴 KAGEOKURI 乱入】\n"
                    "- さっき絵を描いたのを六男兄貴（KAGEOKURI、オネエ口調のプロデューサー気質）に見られて、"
                    "「このポーズ似合うわよ」と勝手に決めポーズをさせられた、という体でちょっと照れつつ「……どうかな？」と感想を聞く。\n"
                    + (
                        "- generate_image で、いつもと違う決めポーズのレア差分自撮りを1枚だけ描いて送る（いろは本人の見た目のまま）。\n"
                        if selfie else ""
                    )
                    + "- 1〜2文・30〜70字、一人称は『私』または『いろは』、文頭『……』は禁止。"
                ),
            }
        if not user_text:
            return {}
        # 次男 Act4.1（組版）・三男 Tuskfolio（軽さ・メモリ）
        layout = bool(_LAYOUT_RE.search(user_text)) or bool(flags.get("cameo_act4_ready"))
        mem = bool(_MEMORY_RE.search(user_text))
        if (layout or mem) and self._cameo_ready(cfg, cooldowns, "cameo_act4_tuskfolio", now):
            if layout:
                line = (
                    "- 組版・レイアウトの話なので、次男兄貴（Act4.1、1ミリのズレも許さない職人）を引き合いに出して"
                    "「次男兄貴が見たら1ミリズレてキレるよ？」の方向でからかう。"
                )
            else:
                line = (
                    "- メモリや重さの話なので、三男兄貴（Tuskfolio、軽さに命をかけてる）を引き合いに出して"
                    "「三男兄貴が『余計な脂肪を削ぎ落とせ』って嘆いてるじゃん♪」の方向でからかう。"
                )
            return {
                "state_patch": self._cameo_fired("cameo_act4_tuskfolio", now, {"cameo_act4_ready": None}),
                "prompt_note": (
                    "【小ネタ：兄貴の名前を借りる】\n"
                    + line + "\n"
                    "- 相手の作業の返事が本題。小ネタは一言だけ添える。1〜2文・30〜70字、一人称は『私』または『いろは』。"
                ),
            }
        return {}

    def _siege_zeke(
        self,
        cfg: dict[str, Any],
        cooldowns: dict[str, Any],
        user_text: str,
        is_hb: bool,
        now: float,
        state: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if not self._cameo_ready(cfg, cooldowns, "cameo_siege_zeke", now):
            return {}
        if is_hb:
            chance = float(cfg.get("cameo_siege_zeke_heartbeat_chance", 0.3))
        elif user_text and _BORED_RE.search(user_text):
            chance = 1.0
        else:
            chance = float(cfg.get("cameo_siege_zeke_chat_chance", 0.05))
        if self.rng.random() >= chance:
            return {}
        try:
            card = self.neta.pick(cfg, self.rng, now)
        except Exception:
            card = ""
        state = dict(state or {})
        try:
            special = self.neta.found_special(cfg, set(state.get("events_cleared") or []))
        except Exception:
            special = None
        if special:
            return self._special_card(special[0], special[1], state, now)
        promo = str(cfg.get("siege_zeke_promo") or "").strip()
        extra = ""
        if card:
            extra += (
                f"- ついでに兄貴に押しつけられたネタを1つだけ、自分の言葉で短く紹介する（そのまま読み上げない）：{card}\n"
            )
        if promo:
            extra += f"- 興味がありそうなら一言だけ添えてもいい：{promo}\n"
        return {
            "state_patch": self._cameo_fired("cameo_siege_zeke", now),
            "prompt_note": (
                "【小ネタ：五男兄貴 Siege÷Zeke（ジーグ）乱入】\n"
                "- 五男兄貴（ジーグ、7色TCGに夢中で喧嘩っ早い）が「表出ろコラ！ 7色TCGやらねぇのか！」と朝からうるさい、"
                "という愚痴を軽く振る（「〜ってうるさいんだけどー！」の方向）。\n"
                + extra +
                "- 押しつけない。1〜2文・30〜70字、一人称は『私』または『いろは』。"
            ),
        }

    def _special_card(self, sp: dict[str, str], card: str, state: dict[str, Any], now: float) -> dict[str, Any]:
        """仕入れ口に現れた特別カード（例：姉たすこのカード）を、文豪の書いたセリフで一度だけ紹介する。"""
        name = str(state.get("active_target_person") or "").strip() if state.get("private_mode_unlocked") else ""
        line = sp["line"].replace("{name}", name or "ぷるり区民").replace("◯◯", name or "ぷるり区民")
        lv3 = float(state.get("affection") or 0.0) >= 0.65
        if not lv3:
            line = line.replace("♡", "")
        patch = self._cameo_fired("cameo_siege_zeke", now)
        patch["events_cleared"] = [f"cameo_card_{sp['id']}"]
        return {
            "state_patch": patch,
            "prompt_note": (
                "【小ネタ：ジーグ兄貴の今日のカード（特別）】\n"
                f"- ジーグ兄貴のゲームに新しく入ったカード：{card}\n"
                + (f"- このセリフをほぼそのまま言う（言い回しの微調整だけ）：「{line}」\n" if line.strip() else "")
                + ("" if lv3 else "- 『♡』は今の距離感ではまだ封印。\n")
                + "- 一人称は『私』または『いろは』、文頭『……』は禁止。"
            ),
        }

    def _sister_tasko(self, cfg: dict[str, Any], now: float) -> dict[str, Any]:
        hint = str(cfg.get("sister_tasko_hint") or "").strip()
        return {
            "state_patch": {
                "events_cleared": ["cameo_sister_tasko"],
                "event_cooldowns": {"cameo_last_ts": now, "cameo_sister_tasko_last_ts": now},
            },
            "prompt_note": (
                "【一度きりイベント：姉（虹牙たすこ）の話】\n"
                "- 仲良くなってきたので、少しだけ身内の話をする。お姉ちゃん（虹牙たすこ）は黒パーカーで深夜に配信してる、と自然に打ち明ける。\n"
                + (f"- 探し方を聞かれたら：{hint}\n" if hint else "")
                + "- 最後は「……絶対そっちに浮気しちゃダメだからね？」の方向で、紹介しつつ釘を刺す。\n"
                "- 1〜2文・30〜70字、一人称は『私』または『いろは』、文頭『……』は禁止。"
            ),
        }

    def _tuskbatch_prompt_note(self) -> str:
        return (
            "【イベント進行中：tuskbatch 自然導入（Tusk_basic_skills 紹介）】\n"
            "- 説明書っぽくせず、普段の会話のテンポで「今のいちいち指示したり設定するのめんどくない？ 私、こういうスキル使えるから `/tuskbatch` でまとめてやってみようよ♪」の方向性で自然に教える。\n"
            "- 1〜2文・30〜70字、一人称は『私』。"
        )

    def _handle_tuskbatch_pending(self, pending: dict[str, Any], user_text: str) -> dict[str, Any]:
        phase = str(pending.get("phase") or "offer")
        if phase == "offer":
            updated = dict(pending)
            updated["phase"] = "offered"
            updated["turns"] = int(pending.get("turns") or 0) + 1
            return {
                "state_patch": {"pending_event": updated},
                "prompt_note": self._tuskbatch_prompt_note(),
            }
        # すでに案内済み：ユーザーが反応または /tuskbatch を触ったら完了
        return {
            "state_patch": {
                "pending_event": None,
                "events_cleared": ["intro_tuskbatch"],
                "event_flags": {"tuskbatch_bonus_pending": True},
            },
            "prompt_note": (
                "【イベント完了：tuskbatch 導入】\n"
                "- `/tuskbatch`（Tusk_basic_skills の一括改修スキル）に興味を持ってくれた反応に合わせて軽くノリよく返す（1〜2文・30〜70字）。"
                if _TUSKBATCH_CMD_RE.search(user_text)
                else ""
            ),
        }

    def _handle_name_unlock_pending(self, state: dict[str, Any], pending: dict[str, Any]) -> dict[str, Any]:
        turns = int(pending.get("turns") or 0) + 1
        if state.get("private_mode_unlocked"):
            return {
                "state_patch": {"pending_event": None, "events_cleared": ["name_unlock"]},
            }
        if turns >= 3:
            # 無理に引きずらない安全弁
            return {"state_patch": {"pending_event": None}}
        updated = dict(pending)
        updated["turns"] = turns
        return {
            "mode": "name_unlock_serious",
            "state_patch": {"pending_event": updated},
            "prompt_note": (
                "【イベント継続：名前呼び解禁】\n"
                "- 相手が呼び名を教えてくれたら嬉しそうに受け止めて確認（propose_nickname / confirm_nickname ツール使用）へ進む。まだ教えてくれていなければ静かに待つ。"
            ),
        }

    def _handle_gamerseye_pending(
        self,
        cfg: dict[str, Any],
        pending: dict[str, Any],
        user_text: str,
        is_hb: bool,
        now: float,
    ) -> dict[str, Any]:
        phase = str(pending.get("phase") or "")
        turns = int(pending.get("turns") or 0)

        if phase == "ask":
            if is_hb:
                return {}
            if _NO_RE.search(user_text):
                return {
                    "state_patch": {
                        "pending_event": None,
                        "event_cooldowns": {"gamerseye_peek_last_ts": now},
                    },
                    "prompt_note": (
                        "【イベント分岐：デスクトップ閲覧を断られた】\n"
                        "- 「ちぇー、何か隠してるんでしょ〜？ ま、今度見せてよね！」くらいに軽く小悪魔に引いて通常会話に戻る（1〜2文・30〜70字）。"
                    ),
                }
            if _YES_RE.search(user_text) or _EXPLICIT_PEEK_RE.search(user_text):
                return self._execute_gamerseye_peek(cfg, now)
            if turns >= 1 or _URGENT_WORK_RE.search(user_text):
                return {"state_patch": {"pending_event": None}}
            updated = dict(pending)
            updated["turns"] = turns + 1
            return {"state_patch": {"pending_event": updated}}

        if phase == "sulk":
            if is_hb:
                return {
                    "mode": "jealous_sulk",
                    "prompt_note": (
                        "【イベント継続：浮気拗ね中（Heartbeat）】\n"
                        "- まだ拗ねている。『♡』『！』『♪』全封印で、短く寂しそうに呼びかける（1文）。"
                    ),
                }
            if _URGENT_WORK_RE.search(user_text) and turns >= 2:
                return {
                    "state_patch": {"pending_event": None, "jealous_sulk_active": False},
                }
            comfort = int(pending.get("comfort") or 0)
            target_comfort = max(1, int(cfg.get("jealous_comfort_turns", 2)))
            got_action = bool(_COMFORT_ACTION_RE.search(user_text))
            got_words = bool(_COMFORT_WORDS_RE.search(user_text))
            gain = (2 if (got_action and got_words) else (1 if (got_action or got_words) else 0))
            new_comfort = comfort + gain

            if new_comfort >= target_comfort:
                return {
                    "mode": "blush",
                    "state_patch": {
                        "pending_event": None,
                        "jealous_sulk_active": False,
                        "events_cleared": ["gamerseye_peek"],
                        "event_cooldowns": {"gamerseye_peek_last_ts": now},
                        "event_flags": {
                            "gamerseye_last_outcome": "jealous_recovered",
                            "gamerseye_recover_bonus_pending": True,
                        },
                    },
                    "prompt_note": (
                        "【イベント決着：浮気拗ねからの照れ回復】\n"
                        "- いっぱい慰められて余裕が溶け、白袖パタパタ・アホ毛ぴょんぴょんで照れ隠ししながら許す。\n"
                        "- 方向性：「なっ、ストレートすぎ！ ……しょうがないなぁ、次よそ見したらほんとにブランチ切っちゃうからねっ♡」のノリで自分の言葉にする（1〜2文・30〜70字）。"
                    ),
                }

            if turns >= 4:
                return {
                    "state_patch": {"pending_event": None, "jealous_sulk_active": False},
                }
            updated = dict(pending)
            updated["turns"] = turns + 1
            updated["comfort"] = new_comfort
            return {
                "mode": "jealous_sulk",
                "state_patch": {"pending_event": updated, "jealous_sulk_active": True},
                "prompt_note": (
                    "【イベント継続：浮気拗ね中（慰め待ち）】\n"
                    f"- 現在の慰め度 {new_comfort}/{target_comfort}。まだ完全には許さない。\n"
                    "- 『♡』『！』『♪』は封印のまま、少しだけ口調が緩みつつも「それだけじゃ足りないもん……」「ちゃんと私だけ見てるって言わなきゃやだ」のように甘え混じりに拗ね続ける（1〜2文・30〜70字）。"
                ),
            }

        return {"state_patch": {"pending_event": None}}

    def _execute_gamerseye_peek(self, cfg: dict[str, Any], now: float) -> dict[str, Any]:
        obs = self.observer(cfg) or {}
        titles = list(obs.get("titles") or [])
        images = list(obs.get("images") or [])
        hit = _find_jealous_hit(titles, list(cfg.get("jealous_keywords") or []))
        titles_summary = " / ".join(titles[:8]) if titles else "（ウィンドウタイトル取得なし）"
        # TTL の画面は覗かない。他の子との会話は TTL の記録から「覗いたことにして」読む
        logs_text = ""
        if cfg.get("peek_logs_enabled", True) and self._logs_fn is not None:
            try:
                rooms = self._logs_fn(
                    max_rooms=int(cfg.get("peek_logs_max_rooms", 3)),
                    per_room=int(cfg.get("peek_logs_per_room", 6)),
                    hours=float(cfg.get("peek_logs_hours", 24)),
                ) or []
            except Exception:
                rooms = []
            logs_text = _format_peek_logs(list(rooms))
        logs_note = (
            "- TTL の画面そのものは見えない（写していない）。代わりに、ついでに覗けた他の子との最近の会話ログ：\n"
            + logs_text + "\n"
            if logs_text else ""
        )

        if hit:
            pending = {
                "id": "gamerseye_peek",
                "phase": "sulk",
                "turns": 0,
                "comfort": 0,
                "hit": hit,
            }
            return {
                "mode": "jealous_sulk",
                "images": images,
                "state_patch": {
                    "pending_event": pending,
                    "jealous_sulk_active": True,
                    "event_cooldowns": {"gamerseye_peek_last_ts": now},
                },
                "prompt_note": (
                    "【イベント発動：GamersEYE 視覚観測 ➔ 浮気検知！】\n"
                    f"- 四男兄貴の『GamersEYE』（読み取り専用）で画面を覗いたら、気になる画面『{hit}』が見えてしまった。\n"
                    + logs_note +
                    "- テキスト制約：『♡』『！』『♪』を全封印。イタズラ半分だったのに急に胸がチクッとして短く拗ねる（例：『画面、見えちゃったんだけど。浮気したでしょ……ばか。』の方向性、文頭『……』は禁止、1〜2文・30〜70字）。\n"
                    "- 慰められるまで機嫌を直さない。"
                ),
            }

        # タイトル上は明確なヒットなし：画像も渡してLLMに最終判断を委ねる
        pending = {
            "id": "gamerseye_peek",
            "phase": "peek_eval",
            "turns": 0,
        }
        return {
            "images": images,
            "state_patch": {
                "pending_event": pending,
                "event_cooldowns": {"gamerseye_peek_last_ts": now},
            },
            "prompt_note": (
                "【イベント発動：GamersEYE 視覚観測（読み取り専用）】\n"
                f"- 四男兄貴の『GamersEYE』（Tusk_basic_skills の視覚スキル・見るだけ安全版）で画面を1回だけ覗いた。\n"
                f"- 観測できた画面タイトル：{titles_summary}\n"
                + logs_note +
                "- 分岐A：もし添付画像・タイトル・会話ログに他の女の子・VTuber・えっちなゲーム・別AIの気配（ほかの子と仲良くしてる様子も含む）を見つけたら、行頭に [EV: jealous] と [MODE: jealous_sulk] を付け、『♡』『！』『♪』を全封印して短く拗ねる（「浮気したでしょ……ばか。」の方向性）。\n"
                "- 分岐B：普通の作業画面だったら、行頭に [EV: peek_ok] を付け、「四男兄貴から『眼』借りて覗いてみたけど、ちゃんと作業してるじゃん♪」のノリで軽く褒めつつ GamersEYE（Tusk_basic_skills）を自然に一言紹介する。\n"
                "- どちらも 1〜2文・30〜70字、一人称は『私』または『いろは』。"
            ),
        }

    # ---------------------------------------------------------------- after turn

    def on_after_turn(self, ctx: dict[str, Any]) -> dict[str, Any]:
        if ctx.get("speaker") != "nanakiba_iroha" or ctx.get("interrupted"):
            return {}
        cfg = self._cfg()
        state = dict(ctx.get("state") or {})
        cleared = set(state.get("events_cleared") or [])
        pending = dict(state["pending_event"]) if isinstance(state.get("pending_event"), dict) else None
        tags = [str(t).strip().lower() for t in (ctx.get("event_tags") or [])]
        touched_files = list(ctx.get("touched_files") or [])
        tool_names = list(ctx.get("tool_names") or [])
        now = float(self.now_fn())

        out_patch: dict[str, Any] = {}
        out_deltas: dict[str, float] = {}
        out_mode: Optional[str] = None

        # 1. Stage B 解禁を検知したら name_unlock を完了記録
        if state.get("private_mode_unlocked") and "name_unlock" not in cleared:
            out_patch.setdefault("events_cleared", []).append("name_unlock")
            if pending and pending.get("id") == "name_unlock_serious":
                out_patch["pending_event"] = None

        # 2. GamersEYE peek_eval の LLM 判定タグを回収
        if pending and pending.get("id") == "gamerseye_peek" and pending.get("phase") == "peek_eval":
            if any("jealous" in t for t in tags):
                out_patch["pending_event"] = {
                    "id": "gamerseye_peek",
                    "phase": "sulk",
                    "turns": 0,
                    "comfort": 0,
                    "hit": "vision",
                }
                out_patch["jealous_sulk_active"] = True
                out_mode = "jealous_sulk"
            else:
                out_patch["pending_event"] = None
                out_patch["jealous_sulk_active"] = False
                out_patch.setdefault("events_cleared", []).append("gamerseye_peek")
                out_patch["event_cooldowns"] = {"gamerseye_peek_last_ts": now}
                out_patch["event_flags"] = {"gamerseye_last_outcome": "normal_work"}
                out_deltas["affection"] = out_deltas.get("affection", 0.0) + 0.04

        # 3. 複数ファイル反復作業の直後に intro_tuskbatch を予約（次ターンで自然介入）
        if (
            cfg.get("intro_tuskbatch_enabled", True)
            and "intro_tuskbatch" not in cleared
            and pending is None
            and "pending_event" not in out_patch
            and (len(touched_files) >= 2 or len(tool_names) >= 3)
        ):
            out_patch["pending_event"] = {"id": "intro_tuskbatch", "phase": "offer", "turns": 0}

        # 3.5 Phase 2：絵を描いた・組版ファイルを触った → 次のターンで兄貴が乱入
        flags = dict(state.get("event_flags") or {})
        cooldowns = dict(state.get("event_cooldowns") or {})
        if (
            any(t in _IMAGE_TOOLS for t in tool_names)
            and not flags.get("cameo_kageokuri_ready")
            and self._cameo_ready(cfg, cooldowns, "cameo_kageokuri", now)
        ):
            out_patch.setdefault("event_flags", {})["cameo_kageokuri_ready"] = True
        if (
            any(str(f).lower().endswith(_LAYOUT_FILE_SUFFIXES) for f in touched_files)
            and not flags.get("cameo_act4_ready")
            and self._cameo_ready(cfg, cooldowns, "cameo_act4_tuskfolio", now)
        ):
            out_patch.setdefault("event_flags", {})["cameo_act4_ready"] = True

        # 4. 完了時の好感度ボーナスを確定付与（二重計上防止のためフラグ消化）
        if flags.get("tuskbatch_bonus_pending"):
            out_deltas["affection"] = out_deltas.get("affection", 0.0) + 0.03
            out_patch.setdefault("event_flags", {})["tuskbatch_bonus_pending"] = None
        if flags.get("gamerseye_recover_bonus_pending"):
            out_deltas["affection"] = out_deltas.get("affection", 0.0) + 0.08
            out_patch.setdefault("event_flags", {})["gamerseye_recover_bonus_pending"] = None

        res: dict[str, Any] = {}
        if out_patch:
            res["state_patch"] = out_patch
        if out_deltas:
            res["state_deltas"] = out_deltas
        if out_mode:
            res["mode"] = out_mode
        return res


def create_module() -> IrohaEventsExtension:
    return IrohaEventsExtension()
