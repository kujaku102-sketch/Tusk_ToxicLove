"""リマインダーを OS の通知で出す（TTL を閉じていても届く）。

やり方は「OS のスケジューラに1件ずつ予約する」。TTL を常駐させる方式は取らない:
  * 常駐は自動起動の登録と、落ちた時の面倒が要る。予約なら TTL が一度も起動していなくても、
    PC を再起動した後でも OS が時刻どおりに起こしてくれる。
  * Windows のタスク スケジューラは「時刻にスリープ／電源オフだったら、戻った時にすぐ実行」
    （StartWhenAvailable）と「終わったら自分で消える」（DeleteExpiredTaskAfter）を持っている。
  * 予約した処理は通知を1回出すだけで、カーネルは立てない（LLM も呼ばない）。キャラの返事は
    今までどおり、次に TTL を開いた時にチャットへ遅れて出る（M720）。

  Windows: schtasks に XML で1回きりのタスクを登録 → 時刻に pythonw が通知（トースト）を出す
  Linux:   systemd-run --user のタイマー → notify-send
  macOS:   予約はしない（TTL が動いている間だけ osascript で出す）

通知を出したら runtime/reminders_notified/<id> に印を置く。カーネルは印があれば通知を重ねない。
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Optional
from xml.sax.saxutils import escape, quoteattr

from . import errors

APP_ID = "TuskToxicLove.Reminder"
APP_NAME = "Tusk ToxicLove"
TASK_PREFIX = "TuskToxicLove-reminder-"
CATCH_UP_DAYS = 7  # 電源オフなどで時刻を逃しても、これだけの間は戻った時に出す
_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW（Windows で黒い窓を出さない）


def _run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess:
    if os.name == "nt":
        kw.setdefault("creationflags", _NO_WINDOW)
    return subprocess.run(cmd, capture_output=True, timeout=30, **kw)


def _err(p: subprocess.CompletedProcess) -> str:
    raw = (p.stderr or b"") + (p.stdout or b"")
    for enc in ("utf-8", "cp932"):
        try:
            return raw.decode(enc).strip()[:200]
        except UnicodeDecodeError:
            continue
    return repr(raw[:200])


# ------------------------------------------------------------------ 中身（誰が・何を）


def card(user_data: Path, character_id: str, text: str, at: float, now: Optional[float] = None) -> dict[str, Any]:
    """通知に出すもの。キャラの名前とアイコン（png/jpg/gif のみ）を character.json から読む。"""
    from .bundles import char_icon_file

    root = user_data / "characters" / character_id
    try:
        meta = json.loads((root / "character.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        meta = {}
    icon = char_icon_file(root, meta) if root.is_dir() else None
    if icon is not None and icon.suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif"):
        icon = None
    body = text
    now = now or time.time()
    if now - at > 120:
        body = f"{text}（{datetime.fromtimestamp(at).strftime('%H:%M')} の分）"
    return {"title": meta.get("short_name") or meta.get("display_name") or character_id or APP_NAME,
            "body": body, "icon": str(icon) if icon else None}


# ------------------------------------------------------------------ OS ごと


class Backend:
    name = "none"
    can_schedule = False

    def schedule(self, rid: str, at: float, runner: list[str], env: dict[str, str]) -> None:
        raise RuntimeError("この OS では予約できない")

    def unschedule(self, rid: str) -> None:
        pass

    def show(self, title: str, body: str, icon: Optional[str]) -> None:
        raise RuntimeError("この OS では通知を出せない")


class WindowsBackend(Backend):
    name = "windows"
    can_schedule = True

    def schedule(self, rid: str, at: float, runner: list[str], env: dict[str, str]) -> None:
        start = datetime.fromtimestamp(at).replace(microsecond=0)
        end = start + timedelta(days=CATCH_UP_DAYS)
        cmd, *args = runner
        xml = task_xml(start, end, cmd, subprocess.list2cmdline(args))
        fd, tmp = tempfile.mkstemp(suffix=".xml")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(xml.encode("utf-16"))  # schtasks の XML は UTF-16（BOM つき）
            p = _run(["schtasks", "/Create", "/TN", TASK_PREFIX + rid, "/XML", tmp, "/F"])
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        if p.returncode != 0:
            raise RuntimeError(f"schtasks: {_err(p)}")

    def unschedule(self, rid: str) -> None:
        _run(["schtasks", "/Delete", "/TN", TASK_PREFIX + rid, "/F"])  # 無くても気にしない

    def show(self, title: str, body: str, icon: Optional[str]) -> None:
        _register_app_id()
        script = toast_script(toast_xml(title, body, icon), APP_ID)
        p = _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                  "-EncodedCommand", base64.b64encode(script.encode("utf-16-le")).decode("ascii")])
        if p.returncode != 0:
            raise RuntimeError(f"toast: {_err(p)}")


def _register_app_id() -> None:
    """インストーラー無しでもトーストの差出人名を出すため、HKCU に AppUserModelId を書く（管理者不要）。"""
    try:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{APP_ID}") as k:
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            icon = _app_icon()
            if icon:
                winreg.SetValueEx(k, "IconUri", 0, winreg.REG_SZ, str(icon))
    except (ImportError, OSError):
        pass


def _app_icon() -> Optional[Path]:
    here = Path(__file__).resolve()
    for p in (here.parents[2] / "src-tauri" / "icons" / "128x128.png",  # リポから
              here.parents[2] / "icon.png", here.parents[3] / "icon.png"):  # 配布物（core/ の隣など）
        if p.is_file():
            return p
    return None


def task_xml(start: datetime, end: datetime, command: str, arguments: str) -> str:
    fmt = "%Y-%m-%dT%H:%M:%S"
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(APP_NAME)} reminder</Description></RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{start.strftime(fmt)}</StartBoundary>
      <EndBoundary>{end.strftime(fmt)}</EndBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <DeleteExpiredTaskAfter>PT0S</DeleteExpiredTaskAfter>
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def toast_xml(title: str, body: str, icon: Optional[str]) -> str:
    """scenario=reminder で、押すまで画面に残す。ボタンの文字は空にして OS の言葉（再通知／閉じる）に任せる。"""
    img = ""
    if icon:
        img = f'<image placement="appLogoOverride" hint-crop="circle" src={quoteattr(_file_uri(icon))}/>'
    return ('<toast scenario="reminder"><visual><binding template="ToastGeneric">'
            f"<text>{escape(title)}</text><text>{escape(body)}</text>{img}"
            "</binding></visual><actions>"
            '<action activationType="system" arguments="snooze" content=""/>'
            '<action activationType="system" arguments="dismiss" content=""/>'
            '</actions><audio src="ms-winsoundevent:Notification.Reminder"/></toast>')


def _file_uri(path: str) -> str:
    try:
        return Path(path).as_uri()
    except ValueError:  # Windows のパスを別の OS で組み立てた時（テスト）
        return PureWindowsPath(path).as_uri()


def toast_script(xml: str, app_id: str) -> str:
    b64 = base64.b64encode(xml.encode("utf-8")).decode("ascii")
    return (
        "$ErrorActionPreference='Stop';"
        "[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
        "[void][Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom,ContentType=WindowsRuntime];"
        "$x=New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64}')));"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app_id}')"
        ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
    )


class LinuxBackend(Backend):
    name = "linux"

    def __init__(self) -> None:
        self.can_schedule = bool(shutil.which("systemd-run"))

    def schedule(self, rid: str, at: float, runner: list[str], env: dict[str, str]) -> None:
        when = datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M:%S")
        cmd = ["systemd-run", "--user", "--collect", f"--unit={TASK_PREFIX}{rid}", f"--on-calendar={when}",
               "--timer-property=AccuracySec=1s", "--timer-property=Persistent=true"]
        cmd += [f"--setenv={k}={v}" for k, v in env.items()]
        p = _run(cmd + runner)
        if p.returncode != 0:
            raise RuntimeError(f"systemd-run: {_err(p)}")

    def unschedule(self, rid: str) -> None:
        if shutil.which("systemctl"):
            _run(["systemctl", "--user", "stop", f"{TASK_PREFIX}{rid}.timer"])

    def show(self, title: str, body: str, icon: Optional[str]) -> None:
        if not shutil.which("notify-send"):
            raise RuntimeError("notify-send が無い")
        cmd = ["notify-send", "-a", APP_NAME, "-u", "critical"] + (["-i", icon] if icon else []) + [title, body]
        p = _run(cmd)
        if p.returncode != 0:
            raise RuntimeError(f"notify-send: {_err(p)}")


class MacBackend(Backend):
    name = "mac"

    def show(self, title: str, body: str, icon: Optional[str]) -> None:
        p = _run(["osascript", "-e", f"display notification {json.dumps(body)} with title {json.dumps(title)}"])
        if p.returncode != 0:
            raise RuntimeError(f"osascript: {_err(p)}")


def detect() -> Backend:
    if os.name == "nt":
        return WindowsBackend()
    if sys.platform == "darwin":
        return MacBackend()
    if sys.platform.startswith("linux"):
        return LinuxBackend()
    return Backend()


# ------------------------------------------------------------------ 予約から呼ばれる側


def write_runner(user_data: Path, workspace: Path, templates: Path) -> Path:
    """予約したタスクが起こすスクリプト。ttl の置き場とデータの置き場を書き込んでおく（タスクには環境変数を渡せない）。"""
    pkg_parent = Path(__file__).resolve().parents[1]
    runner = user_data / "runtime" / "reminder_notify.pyw"
    runner.parent.mkdir(parents=True, exist_ok=True)
    src = (
        "# Tusk ToxicLove: OS のスケジューラがリマインダーの時刻にこれを起こす（自動で作り直すので触らなくていい）\n"
        "import os, sys\n"
        f"sys.path.insert(0, {str(pkg_parent)!r})\n"
        f"os.environ['TTL_HOME'] = {str(user_data)!r}\n"
        f"os.environ.setdefault('TTL_WORKSPACE', {str(workspace)!r})\n"
        f"os.environ.setdefault('TTL_TEMPLATES', {str(templates)!r})\n"
        "from ttl.os_notify import run_scheduled\n"
        "sys.exit(run_scheduled(sys.argv[1] if len(sys.argv) > 1 else ''))\n"
    )
    if not runner.is_file() or runner.read_text(encoding="utf-8") != src:
        runner.write_text(src, encoding="utf-8")
    return runner


def _gui_python() -> str:
    """窓を出さない pythonw（あれば）。"""
    exe = Path(sys.executable)
    if os.name == "nt":
        w = exe.with_name("pythonw.exe")
        if w.is_file():
            return str(w)
    return str(exe)


def run_scheduled(rid: str) -> int:
    """予約の時刻に呼ばれる。まだ残っていて、まだ通知していなければ1回だけ出す。"""
    from .paths import Paths
    from .reminders import ReminderStore

    paths = Paths.resolve()
    errors.configure(paths.issue_log)
    store = ReminderStore(paths.user_data / "reminders.json")
    r = next((x for x in store.list() if x.reminder_id == rid), None)
    n = Notifier(paths.user_data, paths.workspace, paths.templates)
    if r is None or n.was_notified(rid):
        return 0  # TTL が先に出した／取り消された
    return 0 if n.show_for(r) else 1


# ------------------------------------------------------------------ カーネル・CLI から使う側


class Notifier:
    """ReminderStore にぶら下げる。足した時に予約、消した時に予約を外す、時刻が来たら通知。"""

    def __init__(self, user_data: Path, workspace: Path, templates: Path,
                 enabled: Callable[[], bool] = lambda: True, backend: Optional[Backend] = None):
        self.user_data, self.workspace, self.templates = user_data, workspace, templates
        self.enabled = enabled
        self.backend = backend or detect()

    @property
    def can_schedule(self) -> bool:
        return self.enabled() and self.backend.can_schedule

    def _mark(self, rid: str) -> Path:
        return self.user_data / "runtime" / "reminders_notified" / rid

    def was_notified(self, rid: str) -> bool:
        return self._mark(rid).exists()

    def schedule(self, r: Any) -> bool:
        """OS に予約する。できなければ M721（TTL が動いている間だけ届く）。"""
        if not self.can_schedule:
            return False
        try:
            runner = write_runner(self.user_data, self.workspace, self.templates)
            env = {"TTL_HOME": str(self.user_data), "TTL_WORKSPACE": str(self.workspace),
                   "TTL_TEMPLATES": str(self.templates)}
            self.backend.schedule(r.reminder_id, r.at, [_gui_python(), str(runner), r.reminder_id], env)
            return True
        except Exception as exc:
            errors.minor("M721", "os_notify", "schedule", r.reminder_id, f"{self.backend.name}: {exc}")
            return False

    def unschedule(self, rid: str) -> None:
        try:
            self.backend.unschedule(rid)
        except Exception:
            pass

    def show_for(self, r: Any, now: Optional[float] = None) -> bool:
        c = card(self.user_data, r.character_id, r.text, r.at, now)
        try:
            self.backend.show(c["title"], c["body"], c["icon"])
        except Exception as exc:
            errors.minor("M722", "os_notify", "show", r.reminder_id, f"{self.backend.name}: {exc}")
            return False
        m = self._mark(r.reminder_id)
        m.parent.mkdir(parents=True, exist_ok=True)
        m.write_text(str(int(time.time())), encoding="utf-8")
        return True

    def fired(self, r: Any, now: Optional[float] = None) -> bool:
        """カーネルが話しかける時。予約を外し、OS がまだ出していなければ出す。戻り値は OS が先に出していたか。"""
        self.unschedule(r.reminder_id)
        already = self.was_notified(r.reminder_id)
        if not already and self.enabled():
            self.show_for(r, now)
        try:
            self._mark(r.reminder_id).unlink()
        except OSError:
            pass
        return already

    def notify_now(self, character_id: str, text: str, *, tag: str = "heartbeat") -> bool:
        """Heartbeat など現在プロセス内からの即時 OS 通知（キャラ名＋アイコン付き）。"""
        snippet = " ".join((text or "").split())
        if not snippet:
            return False
        if len(snippet) > 110:
            snippet = snippet[:109] + "…"
        c = card(self.user_data, character_id, snippet, time.time())
        try:
            self.backend.show(c["title"], c["body"], c["icon"])
            return True
        except Exception as exc:
            errors.minor("M722", "os_notify", tag, character_id, f"{self.backend.name}: {exc}")
            return False

    def test(self) -> bool:
        try:
            self.backend.show(APP_NAME, "通知テスト", None)
            return True
        except Exception as exc:
            errors.minor("M722", "os_notify", "test", "-", f"{self.backend.name}: {exc}")
            return False
