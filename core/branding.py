"""品牌视觉：图标与 QSS 主题。"""
from __future__ import annotations

from PySide6.QtGui import QIcon

from core.config import resource_path


def build_qss(cfg: dict) -> str:
    b = cfg.get("branding", {})
    primary = b.get("primary_color", "#00b783")
    accent = b.get("accent_color", "#5acbb1")
    qss = r"""
* {
    font-family: "Microsoft YaHei", "PingFang SC", "Segoe UI", sans-serif;
    font-size: 13px;
    color: #e6ebf1;
}
QMainWindow, QWidget#Root { background: #0b0e12; }
QFrame#Sidebar { background: #10151b; border-right: 1px solid #232c36; }
QLabel#ProductName { font-size: 14px; font-weight: 600; color: #e6ebf1; }
QLabel#CompanyName { font-size: 11px; color: #8794a5; }
QLabel#VersionLabel { font-size: 11px; color: #8794a5; }
QLabel#PageTitle { font-size: 18px; font-weight: 600; color: #e6ebf1; }
QLabel#PageSub { font-size: 12px; color: #8794a5; }
QLabel#H2 { font-size: 14px; font-weight: 600; color: #e6ebf1; }
QLabel#Muted { font-size: 12px; color: #8794a5; }
QLabel#BigStatus { font-size: 16px; font-weight: 600; color: #e6ebf1; }

QPushButton#NavButton {
    text-align: left;
    padding: 10px 14px;
    border: none;
    border-radius: 8px;
    background: transparent;
    color: #8794a5;
    font-size: 13px;
}
QPushButton#NavButton:hover { background: #151d25; color: #e6ebf1; }
QPushButton#NavButton:checked {
    background: #12271f;
    color: __PRIMARY__;
    font-weight: 600;
    border-left: 3px solid __PRIMARY__;
}

QFrame#Card {
    background: #161c23;
    border: 1px solid #27303b;
    border-radius: 10px;
}
QPushButton#PrimaryButton {
    background: __PRIMARY__;
    color: #04241b;
    border: none;
    border-radius: 8px;
    padding: 12px 28px;
    font-size: 15px;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover { background: __ACCENT__; }
QPushButton#PrimaryButton:disabled { background: #2a3440; color: #6d7a89; }
QPushButton#StopButton {
    background: #2a1b1b;
    color: #eb5144;
    border: 1px solid #5a2a2a;
    border-radius: 8px;
    padding: 12px 28px;
    font-size: 15px;
    font-weight: 600;
}
QPushButton#StopButton:hover { background: #3a2020; }
QPushButton {
    background: #1c242d;
    color: #e6ebf1;
    border: 1px solid #27303b;
    border-radius: 6px;
    padding: 6px 14px;
    font-size: 12px;
}
QPushButton:hover { border-color: __PRIMARY__; color: __PRIMARY__; }
QPushButton:disabled { color: #55606d; border-color: #222a33; }

QScrollArea { background: transparent; border: none; }
QWidget#ScrollBody { background: transparent; }
QComboBox, QLineEdit {
    background: #0b0e12;
    color: #e6ebf1;
    border: 1px solid #27303b;
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 13px;
    min-height: 18px;
}
QComboBox:focus, QLineEdit:focus { border-color: __PRIMARY__; }
QComboBox QAbstractItemView {
    background: #161c23;
    color: #e6ebf1;
    selection-background-color: #12271f;
    border: 1px solid #27303b;
}
QToolTip { background: #161c23; color: #e6ebf1; border: 1px solid #27303b; }
"""
    return qss.replace("__PRIMARY__", primary).replace("__ACCENT__", accent)


def apply_theme(app, cfg: dict) -> None:
    app.setStyleSheet(build_qss(cfg))


def app_icon(cfg: dict) -> QIcon:
    rel = cfg.get("branding", {}).get("icon", "assets/icon.ico")
    p = resource_path(rel)
    if p.exists():
        return QIcon(str(p))
    return QIcon()


def logo_pixmap_path(cfg: dict) -> str:
    rel = cfg.get("branding", {}).get("logo", "assets/logo.png")
    return str(resource_path(rel))
