"""コマンドの出力を少しずつ流す（右画面のコンソール）。

画面から打ったコマンド（workspace.exec）も、AI の run_cmd も、ここで走らせる。
- 出た分から console.chunk で流す（0.15 秒ごとにまとめて）。終わったら console.output。
- 走っている間は RUNNING に載せておき、■（workspace.exec_stop）で子・孫ごと止める。
- 流す前に秘密らしい文字列は伏せる（secret_guard.redact）。
- 画面から打った分だけ標準入力をつなぐ（workspace.exec_input）。AI の run_cmd は DEVNULL のまま（待ち続けないように）。
"""

from __future__ import annotations

import asyncio
import codecs
import os
import queue
import subprocess
import threading
import time
import uuid
from typing import Any, Callable, Optional

from . import secret_guard

# exec_id -> Popen（走っているものだけ）
RUNNING: dict[str, subprocess.Popen] = {}
STOPPED: set[str] = set()  # ■ で止めたもの
OUTPUT_KEEP = 20_000  # console.output に載せる stdout / stderr の長さ（後ろを残す）
CHUNK_EVERY = 0.15


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def popen(command: str, cwd: str, env: dict[str, str], *, stdin: bool = False) -> subprocess.Popen:
    kw: dict[str, Any] = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True  # ■ で子・孫プロセスごと止められるように
    return subprocess.Popen(command, shell=True, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL, env=env, **kw)


def kill_tree(proc: subprocess.Popen) -> None:
    """子・孫ごと止める。もう終わっていたら何もしない。"""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            import signal

            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


def stop(exec_id: str) -> bool:
    proc = RUNNING.get(exec_id)
    if proc is None:
        return False
    STOPPED.add(exec_id)
    kill_tree(proc)
    return True


def write_input(exec_id: str, text: str = "", eof: bool = False) -> bool:
    """走っているコマンドの標準入力へ渡す。eof なら閉じる（Ctrl+D）。渡せなかったら False。"""
    proc = RUNNING.get(exec_id)
    if proc is None or proc.stdin is None or proc.stdin.closed or proc.poll() is not None:
        return False
    try:
        if text:
            proc.stdin.write(text.encode("utf-8"))
            proc.stdin.flush()
        if eof:
            proc.stdin.close()
    except (OSError, ValueError):  # 相手がもう読まない（閉じた・終わった）
        return False
    return True


def _pump(stream, name: str, q: "queue.Queue[tuple[str, str]]") -> None:
    """改行を待たずに、出た分だけ読む（進み具合の表示も流れるように）。"""
    dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
    read = getattr(stream, "read1", None) or stream.read
    try:
        while True:
            data = read(4096)
            if not data:
                break
            text = dec.decode(data)
            if text:
                q.put((name, text))
        tail = dec.decode(b"", final=True)
        if tail:
            q.put((name, tail))
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


async def run(
    proc: subprocess.Popen,
    *,
    exec_id: str,
    timeout: Optional[float],
    on_chunk: Optional[Callable[[str, str], None]] = None,
) -> tuple[str, str, bool, bool]:
    """終わるまで待って (stdout, stderr, 時間切れ, ■で止めた) を返す。cancel されたら止めて投げ直す。"""
    q: "queue.Queue[tuple[str, str]]" = queue.Queue()
    threads = [threading.Thread(target=_pump, args=(proc.stdout, "stdout", q), daemon=True),
               threading.Thread(target=_pump, args=(proc.stderr, "stderr", q), daemon=True)]
    for t in threads:
        t.start()
    RUNNING[exec_id] = proc
    out: dict[str, list[str]] = {"stdout": [], "stderr": []}
    deadline = time.monotonic() + timeout if timeout else None
    timed_out = False

    def drain() -> None:
        batch: dict[str, list[str]] = {"stdout": [], "stderr": []}
        while True:
            try:
                name, text = q.get_nowait()
            except queue.Empty:
                break
            batch[name].append(text)
        for name, parts in batch.items():
            if not parts:
                continue
            text = "".join(parts)
            out[name].append(text)
            if on_chunk:
                clean, _ = secret_guard.redact(text)
                on_chunk(name, clean)

    try:
        while True:
            drain()
            if proc.poll() is not None and not any(t.is_alive() for t in threads):
                drain()
                break
            if deadline and time.monotonic() > deadline:
                timed_out = True
                deadline = None
                kill_tree(proc)
            await asyncio.sleep(CHUNK_EVERY)
    except asyncio.CancelledError:
        kill_tree(proc)
        raise
    finally:
        RUNNING.pop(exec_id, None)
        if proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass
    stopped = exec_id in STOPPED
    STOPPED.discard(exec_id)
    return "".join(out["stdout"]), "".join(out["stderr"]), timed_out, stopped


def tail(text: str, limit: int = OUTPUT_KEEP) -> str:
    return text if len(text) <= limit else "…" + text[-limit:]
