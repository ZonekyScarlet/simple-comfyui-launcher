"""品牌视觉：图标与 QSS 主题（深色 / 浅色 / 公司色）。"""
from __future__ import annotations

from PySide6.QtGui import QIcon

from core.config import resource_path

# ---------------------------------------------------------------------------
# 调色板：所有硬编码颜色集中在这里，QSS 只引用占位符
# ---------------------------------------------------------------------------
_DARK: dict[str, str] = {
    "bg": "#0b0e12",
    "sidebar_bg": "#10151b",
    "sidebar_border": "#232c36",
    "sidebar_text": "#e6ebf1",
    "sidebar_muted": "#8794a5",
    "nav_text": "#8794a5",
    "nav_hover_bg": "#151d25",
    "nav_hover_text": "#e6ebf1",
    "nav_checked_bg": "#12271f",
    "nav_checked_text": "#00b783",
    "card_bg": "#161c23",
    "card_border": "#27303b",
    "text": "#e6ebf1",
    "muted": "#8794a5",
    "primary": "#00b783",
    "accent": "#5acbb1",
    "accent_text": "#00b783",
    "primary_text": "#04241b",
    "primary_disabled_bg": "#2a3440",
    "primary_disabled_text": "#6d7a89",
    "stop_bg": "#2a1b1b",
    "stop_text": "#eb5144",
    "stop_border": "#5a2a2a",
    "stop_hover_bg": "#3a2020",
    "btn_bg": "#1c242d",
    "btn_text": "#e6ebf1",
    "btn_border": "#27303b",
    "btn_disabled_text": "#55606d",
    "btn_disabled_border": "#222a33",
    "input_bg": "#0b0e12",
    "input_text": "#e6ebf1",
    "input_border": "#27303b",
    "popup_bg": "#161c23",
    "popup_sel_bg": "#12271f",
    "tooltip_bg": "#161c23",
    "tooltip_text": "#e6ebf1",
    "tooltip_border": "#27303b",
    "dialog_bg": "#161c23",
    "scrollbar_handle": "#2b3542",
    "hero_from": "#18231f",
    "hero_to": "#10161b",
    "hero_title": "#5acbb1",
    "bar_bg": "#25303a",
    "dir_bg": "#141a20",
    "dir_hover_bg": "#1b262d",
    "float_bg": "#161c23",
    "logo_circle_bg": "#10151b",
}

_LIGHT: dict[str, str] = {
    **_DARK,
    "bg": "#f5f6f6",
    "sidebar_bg": "#ffffff",
    "sidebar_border": "#dfe4e8",
    "sidebar_text": "#1f2a33",
    "sidebar_muted": "#6b7683",
    "nav_text": "#6b7683",
    "nav_hover_bg": "#eef2f3",
    "nav_hover_text": "#1f2a33",
    "nav_checked_bg": "#e6f7f1",
    "nav_checked_text": "#06805f",
    "card_bg": "#ffffff",
    "card_border": "#dfe4e8",
    "text": "#1f2a33",
    "muted": "#6b7683",
    "primary": "#00b783",
    "accent": "#5acbb1",
    "accent_text": "#06805f",
    "primary_text": "#04241b",
    "primary_disabled_bg": "#bfd8d0",
    "primary_disabled_text": "#f2f7f5",
    "stop_bg": "#fdecea",
    "stop_text": "#c0392b",
    "stop_border": "#efb6b0",
    "stop_hover_bg": "#fbdcd8",
    "btn_bg": "#ffffff",
    "btn_text": "#1f2a33",
    "btn_border": "#dfe4e8",
    "btn_disabled_text": "#9aa5ae",
    "btn_disabled_border": "#e8ecef",
    "input_bg": "#ffffff",
    "input_text": "#1f2a33",
    "input_border": "#dfe4e8",
    "popup_bg": "#ffffff",
    "popup_sel_bg": "#e6f7f1",
    "tooltip_bg": "#ffffff",
    "tooltip_text": "#1f2a33",
    "tooltip_border": "#dfe4e8",
    "dialog_bg": "#ffffff",
    "scrollbar_handle": "#cfd6dc",
    "hero_from": "#eaf7f2",
    "hero_to": "#ffffff",
    "hero_title": "#06805f",
    "bar_bg": "#dfe8e5",
    "dir_bg": "#f6f9f8",
    "dir_hover_bg": "#eaf5f1",
    "float_bg": "#ffffff",
    "logo_circle_bg": "#0f2b25",
}

_COMPANY: dict[str, str] = {
    **_LIGHT,
    "bg": "#f2f5f4",
    "sidebar_bg": "#0f2b25",
    "sidebar_border": "#0a1f1b",
    "sidebar_text": "#eef5f3",
    "sidebar_muted": "#93aca5",
    "nav_text": "#a9c0b9",
    "nav_hover_bg": "#163a32",
    "nav_hover_text": "#ffffff",
    "nav_checked_bg": "#1b4a3f",
    "nav_checked_text": "#8fe9cf",
    "card_bg": "#ffffff",
    "card_border": "#dbe3e1",
    "text": "#17252b",
    "muted": "#66787d",
    "btn_border": "#d5dedc",
    "input_border": "#d5dedc",
    "popup_sel_bg": "#e6f7f1",
    "scrollbar_handle": "#c3cfcc",
    "tooltip_bg": "#0f2b25",
    "tooltip_text": "#eef5f3",
    "tooltip_border": "#1b4a3f",
    "hero_from": "#14483d",
    "hero_to": "#0f2b25",
    "hero_title": "#8fe9cf",
    "bar_bg": "#dbe5e2",
    "dir_bg": "#f4f8f7",
    "dir_hover_bg": "#e6f4ef",
    "float_bg": "#ffffff",
    "logo_circle_bg": "#0f2b25",
}

THEME_PALETTES: dict[str, dict[str, str]] = {
    "dark": _DARK,
    "light": _LIGHT,
    "company": _COMPANY,
}

# 皮肤页展示顺序与文案
THEMES: list[dict[str, str]] = [
    {
        "key": "dark",
        "label": "深色",
        "desc": "深色背景搭配品牌绿，适合机房与夜间使用，醒目不刺眼。",
    },
    {
        "key": "light",
        "label": "浅色",
        "desc": "浅灰白底配深色文字，明亮清爽，适合教室投影与白天使用。",
    },
    {
        "key": "company",
        "label": "公司色",
        "desc": "深青绿侧栏搭配浅灰主区，体现公司品牌形象，正式稳重。",
    },
]


def theme_key(cfg: dict) -> str:
    b = (cfg or {}).get("branding", {}) or {}
    key = str(b.get("theme", "dark") or "dark").strip().lower()
    return key if key in THEME_PALETTES else "dark"


def palette_for(theme: str) -> dict[str, str]:
    return THEME_PALETTES.get(str(theme or "dark").strip().lower(), _DARK)


_QSS_TEMPLATE = r"""
* {
    font-family: "Microsoft YaHei", "PingFang SC", "Segoe UI", sans-serif;
    font-size: 13px;
    color: __TEXT__;
}
QMainWindow, QWidget#Root { background: __BG__; }
QFrame#Sidebar { background: __SIDEBAR_BG__; border-right: 1px solid __SIDEBAR_BORDER__; }
QLabel#ProductName { font-size: 14px; font-weight: 600; color: __SIDEBAR_TEXT__; }
QLabel#CompanyName { font-size: 11px; color: __SIDEBAR_MUTED__; }
QLabel#VersionLabel { font-size: 11px; color: __SIDEBAR_MUTED__; }
QPushButton#SideUpdateBtn {
    background: transparent;
    border: none;
    padding: 2px 4px;
    font-size: 11px;
    color: __SIDEBAR_MUTED__;
}
QPushButton#SideUpdateBtn:hover { color: __NAV_CHECKED_TEXT__; border: none; }
QPushButton#SideUpdateBtn:disabled { color: __BTN_DISABLED_TEXT__; }
QLabel#PageTitle { font-size: 18px; font-weight: 600; color: __TEXT__; }
QLabel#PageSub { font-size: 12px; color: __MUTED__; }
QLabel#H2 { font-size: 14px; font-weight: 600; color: __TEXT__; }
QLabel#Muted { font-size: 12px; color: __MUTED__; }
QLabel#BigStatus { font-size: 16px; font-weight: 600; color: __TEXT__; }

QPushButton#NavButton {
    text-align: left;
    padding: 10px 14px;
    border: none;
    border-radius: 8px;
    background: transparent;
    color: __NAV_TEXT__;
    font-size: 13px;
}
QPushButton#NavButton:hover { background: __NAV_HOVER_BG__; color: __NAV_HOVER_TEXT__; border: none; }
QPushButton#NavButton:checked {
    background: __NAV_CHECKED_BG__;
    color: __NAV_CHECKED_TEXT__;
    font-weight: 600;
    border: none;
    border-left: 3px solid __PRIMARY__;
}
QPushButton#NavButton:checked:hover { color: __NAV_CHECKED_TEXT__; }

QFrame#Card {
    background: __CARD_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 10px;
}
QPushButton#PrimaryButton {
    background: __PRIMARY__;
    color: __PRIMARY_TEXT__;
    border: none;
    border-radius: 8px;
    padding: 12px 28px;
    font-size: 15px;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover { background: __ACCENT__; color: __PRIMARY_TEXT__; border: none; }
QPushButton#PrimaryButton:disabled { background: __PRIMARY_DISABLED_BG__; color: __PRIMARY_DISABLED_TEXT__; }
QPushButton#StopButton {
    background: __STOP_BG__;
    color: __STOP_TEXT__;
    border: 1px solid __STOP_BORDER__;
    border-radius: 8px;
    padding: 12px 28px;
    font-size: 15px;
    font-weight: 600;
}
QPushButton#StopButton:hover { background: __STOP_HOVER_BG__; color: __STOP_TEXT__; border-color: __STOP_BORDER__; }
QPushButton {
    background: __BTN_BG__;
    color: __BTN_TEXT__;
    border: 1px solid __BTN_BORDER__;
    border-radius: 6px;
    padding: 6px 14px;
    font-size: 12px;
}
QPushButton:hover { border-color: __PRIMARY__; color: __ACCENT_TEXT__; }
QPushButton:disabled {
    color: __BTN_DISABLED_TEXT__;
    border-color: __BTN_DISABLED_BORDER__;
    background: __BTN_BG__;
}
QPushButton#PresetButton {
    background: __BTN_BG__;
    color: __BTN_TEXT__;
    border: 1px solid __BTN_BORDER__;
    border-radius: 8px;
    padding: 9px 22px;
    font-size: 13px;
    font-weight: 500;
}
QPushButton#PresetButton:hover { border-color: __PRIMARY__; color: __ACCENT_TEXT__; }
QPushButton#PresetButton:checked {
    background: __PRIMARY__;
    color: __PRIMARY_TEXT__;
    border: 1px solid __PRIMARY__;
    font-weight: 600;
}
QPushButton#PresetButton:checked:hover {
    background: __ACCENT__;
    border-color: __ACCENT__;
    color: __PRIMARY_TEXT__;
}
QPushButton#StepButton {
    padding: 0;
    min-width: 30px;
    max-width: 30px;
    min-height: 30px;
    max-height: 30px;
    border-radius: 6px;
    font-size: 15px;
    font-weight: 600;
}
QPushButton#CollapseHeader {
    text-align: left;
    background: transparent;
    border: none;
    color: __TEXT__;
    font-size: 14px;
    font-weight: 600;
    padding: 2px 0;
}
QPushButton#CollapseHeader:hover { color: __ACCENT_TEXT__; border: none; }

QScrollArea { background: transparent; border: none; }
QWidget#ScrollBody { background: transparent; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: __SCROLLBAR_HANDLE__; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: __MUTED__; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; background: transparent; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }

QComboBox, QLineEdit, QSpinBox {
    background: __INPUT_BG__;
    color: __INPUT_TEXT__;
    border: 1px solid __INPUT_BORDER__;
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 13px;
    min-height: 18px;
    selection-background-color: __PRIMARY__;
    selection-color: __PRIMARY_TEXT__;
}
QLineEdit:read-only { background: __INPUT_BG__; }
QComboBox:focus, QLineEdit:focus, QSpinBox:focus { border-color: __PRIMARY__; }
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled { color: __BTN_DISABLED_TEXT__; }
QSpinBox { padding-right: 4px; }
QSpinBox QLineEdit { background: transparent; border: none; padding: 0; min-height: 0; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: __POPUP_BG__;
    color: __TEXT__;
    selection-background-color: __POPUP_SEL_BG__;
    selection-color: __TEXT__;
    border: 1px solid __CARD_BORDER__;
    outline: 0;
}
QMenu {
    background: __POPUP_BG__;
    color: __TEXT__;
    border: 1px solid __CARD_BORDER__;
    padding: 4px;
}
QMenu::item { padding: 6px 24px 6px 12px; border-radius: 4px; }
QMenu::item:selected { background: __POPUP_SEL_BG__; color: __TEXT__; }
QMenu::item:disabled { color: __BTN_DISABLED_TEXT__; }
QMenu::separator { height: 1px; background: __CARD_BORDER__; margin: 4px 8px; }
QToolTip { background: __TOOLTIP_BG__; color: __TOOLTIP_TEXT__; border: 1px solid __TOOLTIP_BORDER__; }
QDialog, QMessageBox { background: __DIALOG_BG__; }
QMessageBox QLabel { color: __TEXT__; }

QPushButton#TabButton {
    background: transparent;
    color: __MUTED__;
    border: 1px solid __CARD_BORDER__;
    border-bottom: none;
    border-radius: 6px 6px 0 0;
    padding: 7px 20px;
    font-size: 13px;
    font-weight: 500;
}
QPushButton#TabButton:hover { color: __TEXT__; }
QPushButton#TabButton:checked {
    background: __NAV_CHECKED_BG__;
    color: __PRIMARY__;
    border-color: __PRIMARY__;
    font-weight: 600;
}
QTableWidget#VersionsTable, QTableWidget#PluginTable {
    background: __INPUT_BG__;
    color: __TEXT__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 6px;
    gridline-color: __CARD_BORDER__;
    font-size: 12px;
    outline: 0;
    alternate-background-color: __CARD_BG__;
}
QTableWidget#VersionsTable::item, QTableWidget#PluginTable::item {
    padding: 4px 8px;
    border: none;
}
QTableWidget#VersionsTable::item:selected, QTableWidget#PluginTable::item:selected {
    background: __NAV_CHECKED_BG__;
    color: __PRIMARY__;
}
QFrame#PluginStatCard {
    background: __CARD_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 10px;
}
QLabel#PluginStatLabel { font-size: 11px; color: __MUTED__; }
QLabel#PluginStatValue { font-size: 22px; font-weight: 700; color: __TEXT__; }
QWidget#PluginFilterTabs {
    background: __BTN_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 22px;
}
QWidget#PluginFilterTabs QPushButton {
    background: transparent;
    color: __MUTED__;
    border: 1px solid transparent;
    border-radius: 18px;
    padding: 8px 20px;
    font-size: 14px;
}
QWidget#PluginFilterTabs QPushButton:hover { color: __TEXT__; background: __NAV_HOVER_BG__; }
QWidget#PluginFilterTabs QPushButton:checked {
    background: __PRIMARY__;
    color: __PRIMARY_TEXT__;
    border: 1px solid __PRIMARY__;
    font-weight: 600;
}
QWidget#PluginFilterTabs QPushButton:checked:hover { background: __ACCENT__; border-color: __ACCENT__; color: __PRIMARY_TEXT__; }
QWidget#PluginActionBar {
    background: __CARD_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 8px;
}
QPushButton#RowUpdateBtn {
    background: transparent;
    color: __ACCENT_TEXT__;
    border: 1px solid __PRIMARY__;
    border-radius: 11px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}
QPushButton#RowUpdateBtn:hover { background: __PRIMARY__; color: __PRIMARY_TEXT__; }
QPushButton#RowUpdateBtn:disabled { color: __MUTED__; border-color: __CARD_BORDER__; background: transparent; }
QWidget#PluginListContainer {
    background: __CARD_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 10px;
}
QHeaderView::section {
    background: __BTN_BG__;
    color: __MUTED__;
    border: none;
    border-bottom: 1px solid __CARD_BORDER__;
    padding: 8px 8px;
    font-size: 12px;
    font-weight: 600;
}
QTableCornerButton::section { background: __BTN_BG__; border: none; }

/* 小珠光风格布局组件（保留品牌绿） */
QLabel#LogoAvatar {
    border-radius: 54px;
    border: 2px solid __PRIMARY__;
    background: __LOGO_CIRCLE_BG__;
}
QLabel#BrandTitle { font-size: 22px; font-weight: 700; color: __SIDEBAR_TEXT__; }
QLabel#BrandSub { font-size: 11px; color: __SIDEBAR_MUTED__; }
QFrame#HeroBanner {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 __HERO_FROM__, stop:1 __HERO_TO__);
    border: 1px solid __CARD_BORDER__;
    border-radius: 12px;
}
QLabel#HeroSub { font-size: 12px; color: __MUTED__; }
QLabel#ResName { font-size: 12px; color: __MUTED__; }
QLabel#ResValue { font-size: 12px; font-weight: 600; color: __TEXT__; }
QProgressBar#ResBar {
    background: __BAR_BG__;
    border: none;
    border-radius: 3px;
}
QProgressBar#ResBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 __PRIMARY__, stop:1 __ACCENT__);
    border-radius: 3px;
}
QPushButton#DirItem {
    text-align: left;
    padding: 12px 16px;
    background: __DIR_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 8px;
    color: __TEXT__;
    font-size: 13px;
}
QPushButton#DirItem:hover { background: __DIR_HOVER_BG__; border-color: __PRIMARY__; color: __TEXT__; }
QFrame#StatusFloat {
    background: __FLOAT_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 12px;
}
QLabel#StatusAddr { font-size: 12px; color: __MUTED__; }
QPushButton#BigStart {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 __PRIMARY__, stop:1 __ACCENT__);
    color: __PRIMARY_TEXT__;
    border: none;
    border-radius: 8px;
    padding: 12px 20px;
    font-size: 16px;
    font-weight: 700;
}
QPushButton#BigStart:hover { background: __ACCENT__; border: none; color: __PRIMARY_TEXT__; }
QPushButton#BigStart:disabled { background: __PRIMARY_DISABLED_BG__; color: __PRIMARY_DISABLED_TEXT__; }
QLabel#EnvSummary { font-size: 11px; color: __MUTED__; }
"""


def build_qss(cfg: dict) -> str:
    b = (cfg or {}).get("branding", {}) or {}
    pal = dict(palette_for(theme_key(cfg)))
    # 配置里的品牌色优先于主题默认色
    pal["primary"] = b.get("primary_color") or pal["primary"]
    pal["accent"] = b.get("accent_color") or pal["accent"]
    qss = _QSS_TEMPLATE
    for key, val in pal.items():
        qss = qss.replace(f"__{key.upper()}__", str(val))
    return qss


def apply_theme(app, cfg: dict) -> None:
    app.setStyleSheet(build_qss(cfg))


def _win_colorref(hex_color: str, fallback: str) -> int:
    """把 #RRGGBB 转为 Windows COLORREF（0x00BBGGRR）。"""
    v = str(hex_color or "").strip().lstrip("#")
    if len(v) != 6:
        v = fallback.lstrip("#")
    try:
        r, g, b = int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    except ValueError:
        r, g, b = 11, 14, 18
    return r | (g << 8) | (b << 16)


def apply_titlebar(window, cfg: dict) -> None:
    """让 Windows 11 系统标题栏跟随当前主题配色，与下方界面融为一体。

    调用 DWM 属性：20 深色模式开关、34 边框色、35 标题栏底色、36 标题文字色；
    非 Windows 或旧系统不支持时静默跳过，不影响其余功能。
    """
    try:
        import ctypes
        import sys
        if sys.platform != "win32":
            return
        hwnd = int(window.winId())
        if not hwnd:
            return
        key = theme_key(cfg)
        pal = palette_for(key)
        bg = _win_colorref(pal.get("bg", ""), "#0b0e12")
        fg = _win_colorref(pal.get("text", ""), "#e6ebf1")
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
        ]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long
        dark = ctypes.c_int(1 if key == "dark" else 0)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        for attr, val in ((35, bg), (36, fg), (34, bg)):
            ref = ctypes.c_uint(val)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(ref), ctypes.sizeof(ref))
    except Exception:  # noqa: BLE001
        pass


def app_icon(cfg: dict) -> QIcon:
    rel = cfg.get("branding", {}).get("icon", "assets/icon.ico")
    p = resource_path(rel)
    if p.exists():
        return QIcon(str(p))
    return QIcon()


def logo_pixmap_path(cfg: dict) -> str:
    rel = cfg.get("branding", {}).get("logo", "assets/logo.png")
    return str(resource_path(rel))


def nav_icon(name: str, color: str) -> QIcon:
    """自绘 20x20 单色线性导航图标，不依赖字体与图片资源。"""
    import math

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

    pm = QPixmap(20, 20)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 1.6)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    if name == "home":
        p.drawLine(3, 9, 10, 3)
        p.drawLine(10, 3, 17, 9)
        p.drawLine(5, 8, 5, 16)
        p.drawLine(15, 8, 15, 16)
        p.drawLine(5, 16, 15, 16)
        p.drawLine(8, 16, 8, 11)
        p.drawLine(12, 11, 12, 16)
    elif name == "models":
        p.drawRect(3, 4, 14, 12)
        p.drawLine(3, 8, 17, 8)
        p.drawLine(7, 12, 13, 12)
    elif name == "plugins":
        p.drawRect(3, 7, 6, 6)
        p.drawRect(11, 7, 6, 6)
        p.drawLine(9, 10, 11, 10)
        p.drawLine(6, 4, 6, 7)
        p.drawLine(14, 13, 14, 16)
    elif name == "versions":
        p.drawLine(4, 6, 16, 6)
        p.drawLine(13, 3, 16, 6)
        p.drawLine(13, 9, 16, 6)
        p.drawLine(16, 14, 4, 14)
        p.drawLine(7, 11, 4, 14)
        p.drawLine(7, 17, 4, 14)
    elif name == "skins":
        p.drawEllipse(4, 4, 12, 12)
        p.drawEllipse(7, 7, 2, 2)
        p.drawEllipse(12, 7, 2, 2)
        p.drawEllipse(9, 12, 3, 3)
    elif name == "advanced":
        p.drawEllipse(6, 6, 8, 8)
        for a in range(0, 360, 45):
            rad = math.radians(a)
            p.drawLine(int(10 + 7 * math.cos(rad)), int(10 + 7 * math.sin(rad)),
                       int(10 + 9 * math.cos(rad)), int(10 + 9 * math.sin(rad)))
    elif name == "sync":
        p.drawArc(4, 4, 12, 12, 30 * 16, 280 * 16)
        p.drawLine(13, 3, 16, 6)
        p.drawLine(13, 9, 16, 6)
    elif name == "library":
        p.drawRect(3, 3, 14, 4)
        p.drawRect(3, 8, 14, 4)
        p.drawRect(3, 13, 14, 4)
        p.drawLine(6, 3, 6, 7)
        p.drawLine(6, 8, 6, 12)
        p.drawLine(6, 13, 6, 17)
    elif name == "workflow":
        p.drawRect(3, 3, 5, 5)
        p.drawRect(12, 3, 5, 5)
        p.drawRect(7, 12, 6, 5)
        p.drawLine(8, 5, 12, 5)
        p.drawLine(5, 8, 5, 10)
        p.drawLine(5, 10, 15, 10)
        p.drawLine(15, 8, 15, 10)
        p.drawLine(10, 10, 10, 12)
    elif name == "gallery":
        p.drawRect(3, 4, 14, 12)
        p.drawLine(3, 13, 8, 9)
        p.drawLine(8, 9, 11, 12)
        p.drawLine(11, 12, 17, 9)
        p.drawEllipse(13, 6, 2, 2)
    else:
        p.drawEllipse(5, 5, 10, 10)
    p.end()
    return QIcon(pm)


def filter_icon(name: str, color: str) -> QIcon:
    """自绘 20x20 单色线性筛选图标，供插件筛选胶囊按钮使用。"""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygon

    pm = QPixmap(20, 20)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 1.7)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    if name == "all":
        p.drawRoundedRect(3, 3, 5, 5, 1, 1)
        p.drawRoundedRect(12, 3, 5, 5, 1, 1)
        p.drawRoundedRect(3, 12, 5, 5, 1, 1)
        p.drawRoundedRect(12, 12, 5, 5, 1, 1)
    elif name == "git":
        p.drawEllipse(3, 3, 4, 4)
        p.drawEllipse(3, 13, 4, 4)
        p.drawEllipse(13, 3, 4, 4)
        p.drawLine(5, 7, 5, 13)
        p.drawLine(15, 7, 15, 9)
        p.drawLine(15, 9, 6, 11)
    elif name == "local":
        pts = QPolygon([QPoint(3, 5), QPoint(8, 5), QPoint(10, 7),
                        QPoint(17, 7), QPoint(17, 16), QPoint(3, 16)])
        p.drawPolygon(pts)
        p.drawLine(3, 7, 8, 7)
    elif name == "outdated":
        p.drawLine(10, 16, 10, 4)
        p.drawLine(10, 4, 5, 9)
        p.drawLine(10, 4, 15, 9)
        p.drawLine(5, 17, 15, 17)
    elif name == "disabled":
        p.drawEllipse(3, 3, 14, 14)
        p.drawLine(6, 14, 14, 6)
    else:
        p.drawEllipse(5, 5, 10, 10)
    p.end()
    return QIcon(pm)
