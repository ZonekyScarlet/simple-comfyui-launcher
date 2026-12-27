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


def confirm(parent, title: str, text: str, default_yes: bool = False) -> bool:
    """中文按钮确认框：确定/取消。Enter=确定，Esc=取消。返回是否点了确定。"""
    from PySide6.QtWidgets import QMessageBox

    box = QMessageBox(
        QMessageBox.Question, title, text, QMessageBox.Ok | QMessageBox.Cancel, parent
    )
    box.button(QMessageBox.Ok).setText("确定")
    box.button(QMessageBox.Cancel).setText("取消")
    box.setDefaultButton(QMessageBox.Ok if default_yes else QMessageBox.Cancel)
    return box.exec() == QMessageBox.Ok


def info(parent, title: str, text: str) -> None:
    """中文提示框：单个「知道了」按钮。Enter=知道了，Esc=关闭。"""
    from PySide6.QtWidgets import QMessageBox

    box = QMessageBox(QMessageBox.Information, title, text, QMessageBox.Ok, parent)
    box.button(QMessageBox.Ok).setText("知道了")
    box.setDefaultButton(QMessageBox.Ok)
    box.exec()
