"""启动器命令行接口：start / stop / status / --daemon。

用法（源码运行）：
    python main.py start     启动 ComfyUI（后台守护，就绪后退出命令行）
    python main.py status    查看状态（JSON，running 时退出码 0，否则 3）
    python main.py stop      停止由守护进程托管的 ComfyUI
也是 Agent 调用启动器的入口（A53）。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from core import diag, runtime
from core.config import APP_DIR, load_config, runtime_dir
from core.process import CREATE_NO_WINDOW, ComfyProcess

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200

USAGE = "用法: main.py start | status | stop | --daemon"


def _ensure_stdio() -> None:
    """窗口化 exe 从命令行调用时，尽量附着父控制台并恢复 stdout/stderr。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.AttachConsole(-1)
    except Exception:
        pass
    try:
        if sys.stdout is None:
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        if sys.stderr is None:
            sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
    except Exception:
        pass


def _out(data: dict) -> None:
    try:
        if sys.stdout:
            print(json.dumps(data, ensure_ascii=False))
    except Exception:
        pass


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _entry_cmd() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, str(APP_DIR / "main.py")]


def _port_of(cfg: dict) -> int:
    return int(cfg.get("defaults", {}).get("port", 8188))


def cmd_start(cfg: dict) -> int:
    port = _port_of(cfg)
    url = f"http://127.0.0.1:{port}"
    if _port_open(port):
        _out({"ok": True, "state": "running", "port": port, "url": url, "note": "already running"})
        return 0
    rd = runtime_dir(cfg)
    rd.mkdir(parents=True, exist_ok=True)
    flag = rd / "stop.flag"
    if flag.exists():
        flag.unlink()
    cmd = _entry_cmd() + ["--daemon"]
    creation = 0
    if os.name == "nt":
        creation = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    try:
        p = subprocess.Popen(
            cmd, cwd=str(APP_DIR), creationflags=creation,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except Exception as e:  # noqa: BLE001
        _out({"ok": False, "state": "spawn_failed", "error": str(e)})
        return 1

    deadline = time.time() + 120
    while time.time() < deadline:
        st = diag.read_state(cfg)
        state = st.get("state")
        if state == "running" and _port_open(port):
            _out({"ok": True, "state": "running", "pid": st.get("pid"), "port": port,
                  "url": url, "daemon_pid": p.pid})
            return 0
        if state == "error":
            _out({"ok": False, "state": "error", "error": st.get("error_hint", "")})
            return 1
        if p.poll() is not None:
            time.sleep(0.5)
            st = diag.read_state(cfg)
            if st.get("state") == "running" and _port_open(port):
                _out({"ok": True, "state": "running", "pid": st.get("pid"), "port": port, "url": url})
                return 0
            _out({"ok": False, "state": "exited", "exit_code": p.returncode,
                  "error": st.get("error_hint", "")})
            return 1
        time.sleep(0.5)
    _out({"ok": False, "state": "timeout", "port": port})
    return 1


def cmd_status(cfg: dict) -> int:
    st = diag.read_state(cfg)
    port = _port_of(cfg)
    reachable = _port_open(port)
    state = "running" if reachable else (st.get("state") or "stopped")
    _out({
        "state": state,
        "running": reachable,
        "pid": st.get("pid"),
        "port": port,
        "url": f"http://127.0.0.1:{port}",
        "updated_at": st.get("updated_at"),
    })
    return 0 if reachable else 3


def cmd_stop(cfg: dict) -> int:
    port = _port_of(cfg)
    rd = runtime_dir(cfg)
    rd.mkdir(parents=True, exist_ok=True)
    st = diag.read_state(cfg)
    comfy_pid = st.get("pid")
    daemon_pid = None
    pf = rd / "daemon.pid"
    if pf.exists():
        try:
            daemon_pid = int(pf.read_text(encoding="utf-8").strip())
        except Exception:
            daemon_pid = None
    try:
        (rd / "stop.flag").write_text("stop", encoding="utf-8")
    except Exception:
        pass

    deadline = time.time() + 15
    while time.time() < deadline:
        if not _port_open(port) and diag.read_state(cfg).get("state") in ("stopped", None, "error", ""):
            break
        time.sleep(0.5)

    if _port_open(port):
        for target in (daemon_pid, comfy_pid):
            if target:
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(target), "/T", "/F"],
                        capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW,
                    )
                except Exception:
                    pass
        time.sleep(1.0)

    for p in (rd / "stop.flag", rd / "daemon.pid"):
        try:
            if p.exists():
                p.unlink()
        except Exception:
            pass

    closed = not _port_open(port)
    if closed:
        diag.write_state(cfg, "stopped", None)
    _out({"ok": closed, "state": "stopped" if closed else "running", "port": port})
    return 0 if closed else 1


def daemon(cfg: dict) -> int:
    """后台守护：启动 ComfyUI、保持 Job Object、监听 stop.flag。"""
    rd = runtime_dir(cfg)
    rd.mkdir(parents=True, exist_ok=True)
    flag = rd / "stop.flag"
    if flag.exists():
        flag.unlink()
    pid_file = rd / "daemon.pid"
    try:
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass
    gpus = runtime.detect_gpus()
    gpu = next((g for g in gpus if g.get("vram_mb")), gpus[0] if gpus else None)
    proc = ComfyProcess(cfg, gpu)
    if not proc.start():
        diag.write_state(cfg, "error", None, proc.error_hint)
        for p in (pid_file,):
            try:
                p.unlink()
            except Exception:
                pass
        return 1
    try:
        while True:
            time.sleep(0.5)
            if flag.exists():
                proc.stop()
                break
            if proc.pid is None and proc.state in ("error", "stopped"):
                break
    except KeyboardInterrupt:
        proc.stop()
    finally:
        try:
            proc.shutdown()
        except Exception:
            pass
        for p in (flag, pid_file):
            try:
                if p.exists():
                    p.unlink()
            except Exception:
                pass
    return 0


def run(argv: list[str]) -> int:
    _ensure_stdio()
    args = [a for a in argv if a.lower() != "cli"]
    if not args:
        print(USAGE)
        return 2
    cmd = args[0].lower()
    cfg = load_config()
    if cmd == "start":
        return cmd_start(cfg)
    if cmd == "status":
        return cmd_status(cfg)
    if cmd == "stop":
        return cmd_stop(cfg)
    if cmd == "--daemon":
        return daemon(cfg)
    print(USAGE)
    return 2
