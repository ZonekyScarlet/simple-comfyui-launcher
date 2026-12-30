"""启动画面进度条 RPC：向 PyInstaller bootloader 的 splash 发命令（源码运行自动跳过）。"""
from __future__ import annotations

import atexit
import os
import socket

_sock: socket.socket | None = None
_checked = False


def _connect() -> socket.socket | None:
    global _sock, _checked
    if _checked:
        return _sock
    _checked = True
    try:
        port = int(os.environ.get("_PYI_SPLASH_IPC", "0") or "0")
    except ValueError:
        port = 0
    if port <= 0:
        return None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.5)
        s.connect(("127.0.0.1", port))
        _sock = s
    except OSError:
        _sock = None
    return _sock


def _send(cmd: str) -> None:
    s = _connect()
    if s is None:
        return
    try:
        s.sendall((cmd + "\r").encode("utf-8"))
    except OSError:
        pass


def set_progress(pct: float) -> None:
    """更新启动画面进度条（0~100）。"""
    try:
        v = max(0.0, min(100.0, float(pct)))
    except (TypeError, ValueError):
        return
    _send(f"set_progress({v:.0f})")


def close() -> None:
    """关闭启动画面（发 EOF 后 Tcl 端退出）。"""
    global _sock
    s = _connect()
    if s is None:
        return
    try:
        s.sendall(b"\x04")
        s.close()
    except OSError:
        pass
    _sock = None


atexit.register(close)
