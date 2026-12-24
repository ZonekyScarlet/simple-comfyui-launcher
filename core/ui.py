"""各页面共用的轻量 UI 构造与 ComfyUI 运行状态判断。"""
from __future__ import annotations

import socket

from PySide6.QtWidgets import QFrame, QLabel


def card() -> QFrame:
    f = QFrame()
    f.setObjectName("Card")
    return f


def h2(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("H2")
    return lbl


def muted(text: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("Muted")
    lbl.setWordWrap(True)
    return lbl


def row_label(text: str, width: int = 84) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("Muted")
    lbl.setMinimumWidth(width)
    return lbl


def comfy_running(app, port: int) -> bool:
    """进程状态或端口探测任一为真即视为 ComfyUI 正在运行。"""
    try:
        if getattr(getattr(app, "proc", None), "state", "") == "running":
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.3):
            return True
    except (OSError, ValueError):
        return False


def restart_suffix(app, port: int) -> str:
    return "建议重启 ComfyUI 后生效" if comfy_running(app, port) else "重启 ComfyUI 后生效"
