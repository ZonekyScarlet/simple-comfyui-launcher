"""品牌视觉：Apple（macOS HIG）风格图标、调色板与 QSS 主题（深色 / 浅色 / 环保色）。"""
from __future__ import annotations

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from core import config as config_mod
from core.config import resource_path

# ---------------------------------------------------------------------------
# Apple HIG 语义调色板：所有颜色集中管理，QSS 与业务页统一引用
# ---------------------------------------------------------------------------
_DARK: dict[str, str] = {
    "bg": "#1c1c1e",
    "sidebar_bg": "#232326",
    "sidebar_border": "#323236",
    "sidebar_text": "#f5f5f7",
    "sidebar_muted": "#8e8e93",
    "nav_text": "#aeaeb2",
    "nav_hover_bg": "#2d2d31",
    "nav_hover_text": "#f5f5f7",
    "nav_checked_bg": "#1d324d",
    "nav_checked_text": "#409cff",
    "card_bg": "#2c2c2e",
    "card_border": "#3a3a3d",
    "text": "#f5f5f7",
    "muted": "#98989d",
    "primary": "#0a84ff",
    "accent": "#409cff",
    "primary_hover": "#2b95ff",
    "primary_pressed": "#006be0",
    "accent_text": "#409cff",
    "primary_text": "#ffffff",
    "primary_disabled_bg": "#3a3a3d",
    "primary_disabled_text": "#6c6c70",
    "success": "#30d158",
    "warning": "#ff9f0a",
    "danger": "#ff453a",
    "stop_bg": "#3b2122",
    "stop_text": "#ff6961",
    "stop_border": "#5a2b2d",
    "stop_hover_bg": "#4a2729",
    "btn_bg": "#36363a",
    "btn_hover_bg": "#424247",
    "btn_pressed_bg": "#2e2e32",
    "btn_text": "#f5f5f7",
    "btn_border": "#46464a",
    "btn_disabled_text": "#636366",
    "btn_disabled_border": "#333336",
    "input_bg": "#1f1f22",
    "input_text": "#f5f5f7",
    "input_border": "#3d3d42",
    "popup_bg": "#2c2c2e",
    "popup_sel_bg": "#0a84ff",
    "popup_sel_text": "#ffffff",
    "tooltip_bg": "#2c2c2e",
    "tooltip_text": "#f5f5f7",
    "tooltip_border": "#444448",
    "dialog_bg": "#1c1c1e",
    "scrollbar_handle": "#545458",
    "hero_from": "#2c2c2e",
    "hero_to": "#242427",
    "hero_title": "#f5f5f7",
    "bar_bg": "#3a3a3e",
    "dir_bg": "#2c2c2e",
    "dir_hover_bg": "#36363a",
    "float_bg": "#2c2c2e",
    "logo_circle_bg": "#0a84ff",
    "segment_bg": "#232326",
    "segment_active_bg": "#3d3d42",
    "segment_active_border": "#4e4e54",
    "segment_active_text": "#ffffff",
    "table_header_bg": "#252528",
    "table_alt_bg": "#252528",
}

_LIGHT: dict[str, str] = {
    **_DARK,
    "bg": "#f5f5f7",
    "sidebar_bg": "#ececef",
    "sidebar_border": "#dcdce0",
    "sidebar_text": "#1d1d1f",
    "sidebar_muted": "#6e6e73",
    "nav_text": "#48484a",
    "nav_hover_bg": "#e2e2e7",
    "nav_hover_text": "#1d1d1f",
    "nav_checked_bg": "#dbeafe",
    "nav_checked_text": "#0066cc",
    "card_bg": "#ffffff",
    "card_border": "#e5e5ea",
    "text": "#1d1d1f",
    "muted": "#6e6e73",
    "primary": "#007aff",
    "accent": "#0071e3",
    "primary_hover": "#006ce6",
    "primary_pressed": "#005cc4",
    "accent_text": "#0066cc",
    "primary_text": "#ffffff",
    "primary_disabled_bg": "#b8d7fc",
    "primary_disabled_text": "#ffffff",
    "success": "#34c759",
    "warning": "#ff9500",
    "danger": "#ff3b30",
    "stop_bg": "#fff0ef",
    "stop_text": "#d70015",
    "stop_border": "#ffd0cc",
    "stop_hover_bg": "#ffe2e0",
    "btn_bg": "#ffffff",
    "btn_hover_bg": "#f2f2f7",
    "btn_pressed_bg": "#e5e5ea",
    "btn_text": "#1d1d1f",
    "btn_border": "#d1d1d6",
    "btn_disabled_text": "#aeaeb2",
    "btn_disabled_border": "#e5e5ea",
    "input_bg": "#ffffff",
    "input_text": "#1d1d1f",
    "input_border": "#d1d1d6",
    "popup_bg": "#ffffff",
    "popup_sel_bg": "#007aff",
    "popup_sel_text": "#ffffff",
    "tooltip_bg": "#ffffff",
    "tooltip_text": "#1d1d1f",
    "tooltip_border": "#dcdce0",
    "dialog_bg": "#f5f5f7",
    "scrollbar_handle": "#c7c7cc",
    "hero_from": "#ffffff",
    "hero_to": "#fafafc",
    "hero_title": "#1d1d1f",
    "bar_bg": "#e5e5ea",
    "dir_bg": "#ffffff",
    "dir_hover_bg": "#f2f2f7",
    "float_bg": "#ffffff",
    "logo_circle_bg": "#007aff",
    "segment_bg": "#e5e5ea",
    "segment_active_bg": "#ffffff",
    "segment_active_border": "#d8d8de",
    "segment_active_text": "#1d1d1f",
    "table_header_bg": "#f5f5f7",
    "table_alt_bg": "#fafafa",
}

_COMPANY: dict[str, str] = {
    **_LIGHT,
    "bg": "#f1f7f3",
    "sidebar_bg": "#e4f0e8",
    "sidebar_border": "#cfe2d5",
    "sidebar_text": "#1b3024",
    "sidebar_muted": "#557161",
    "nav_text": "#445e4f",
    "nav_hover_bg": "#d8eadf",
    "nav_hover_text": "#162b1f",
    "nav_checked_bg": "#cce7d5",
    "nav_checked_text": "#1d7a46",
    "card_bg": "#ffffff",
    "card_border": "#dcebe1",
    "text": "#1b3024",
    "muted": "#5b7666",
    "primary": "#28a156",
    "accent": "#34b866",
    "primary_hover": "#238f4c",
    "primary_pressed": "#1c783f",
    "accent_text": "#1d7a46",
    "primary_text": "#ffffff",
    "primary_disabled_bg": "#b7ddc4",
    "primary_disabled_text": "#ffffff",
    "success": "#28a156",
    "warning": "#ff9500",
    "danger": "#ff3b30",
    "stop_bg": "#fff0ef",
    "stop_text": "#d70015",
    "stop_border": "#ffd0cc",
    "stop_hover_bg": "#ffe2e0",
    "btn_bg": "#ffffff",
    "btn_hover_bg": "#eef6f1",
    "btn_pressed_bg": "#e0eee5",
    "btn_text": "#1b3024",
    "btn_border": "#cde0d3",
    "btn_disabled_text": "#9ab2a3",
    "btn_disabled_border": "#e2efe7",
    "input_bg": "#ffffff",
    "input_text": "#1b3024",
    "input_border": "#cde0d3",
    "popup_bg": "#ffffff",
    "popup_sel_bg": "#28a156",
    "popup_sel_text": "#ffffff",
    "tooltip_bg": "#ffffff",
    "tooltip_text": "#1b3024",
    "tooltip_border": "#cde0d3",
    "dialog_bg": "#f1f7f3",
    "scrollbar_handle": "#bad4c3",
    "hero_from": "#ffffff",
    "hero_to": "#f5fbf7",
    "hero_title": "#1b3024",
    "bar_bg": "#dcebe1",
    "dir_bg": "#ffffff",
    "dir_hover_bg": "#eef6f1",
    "float_bg": "#ffffff",
    "logo_circle_bg": "#28a156",
    "segment_bg": "#dfeee4",
    "segment_active_bg": "#ffffff",
    "segment_active_border": "#cde0d3",
    "segment_active_text": "#1b3024",
    "table_header_bg": "#f1f7f3",
    "table_alt_bg": "#f8fcf9",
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
        "desc": "macOS 暗黑深灰分层搭配苹果系统蓝，克制沉稳，适合机房与夜间专注使用。",
    },
    {
        "key": "light",
        "label": "浅色",
        "desc": "经典苹果浅灰白画布与纯白卡片搭配系统蓝，明净通透，适合白天与投影演示。",
    },
    {
        "key": "company",
        "label": "环保色",
        "desc": "苹果极简圆角层次结合柔和鼠尾草护眼绿，清爽自然，长时间使用更舒适。",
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
    font-family: "SF Pro Display", "SF Pro Text", "PingFang SC", "Segoe UI Variable", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif;
    font-size: 13px;
    color: __TEXT__;
}
QMainWindow, QWidget#Root { background: __BG__; }
QFrame#Sidebar {
    background: __SIDEBAR_BG__;
    border-right: 1px solid __SIDEBAR_BORDER__;
}
QFrame#TitleBar {
    background: __BG__;
    border: none;
    border-bottom: 1px solid __SIDEBAR_BORDER__;
}
QLabel#TitleBarTitle { font-size: 12px; font-weight: 600; color: __TEXT__; }
QPushButton#TitleBarSkinBtn, QPushButton#TitleBarBtn {
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 0;
    color: __TEXT__;
}
QPushButton#TitleBarSkinBtn:hover, QPushButton#TitleBarBtn:hover {
    background: __NAV_HOVER_BG__;
    color: __TEXT__;
}
QPushButton#TitleBarSkinBtn:pressed, QPushButton#TitleBarBtn:pressed {
    background: __NAV_HOVER_BG__;
    color: __TEXT__;
}
QPushButton#TitleBarCloseBtn {
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 0;
    color: __TEXT__;
}
QPushButton#TitleBarCloseBtn:hover {
    background: #e81123;
    color: #ffffff;
}
QLabel#ProductName { font-size: 14px; font-weight: 600; color: __SIDEBAR_TEXT__; }
QLabel#CompanyName { font-size: 11px; color: __SIDEBAR_MUTED__; }
QLabel#VersionLabel { font-size: 11px; color: __SIDEBAR_MUTED__; }
QPushButton#SideUpdateBtn {
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 3px 7px;
    font-size: 11px;
    font-weight: 500;
    color: __SIDEBAR_MUTED__;
}
QPushButton#SideUpdateBtn:hover {
    background: __NAV_HOVER_BG__;
    color: __NAV_CHECKED_TEXT__;
    border: none;
}
QPushButton#SideUpdateBtn:disabled { color: __BTN_DISABLED_TEXT__; }

QLabel#PageTitle { font-size: 22px; font-weight: 700; color: __TEXT__; }
QLabel#PageSub { font-size: 12px; color: __MUTED__; }
QLabel#H2 { font-size: 14px; font-weight: 600; color: __TEXT__; }
QLabel#Muted { font-size: 12px; color: __MUTED__; }
QLabel#BigStatus { font-size: 16px; font-weight: 600; color: __TEXT__; }

/* macOS Finder / 系统设置风格侧边导航项（全圆角高亮胶囊，无生硬左竖条） */
QPushButton#NavButton {
    text-align: left;
    padding: 9px 12px;
    border: none;
    border-radius: 9px;
    background: transparent;
    color: __NAV_TEXT__;
    font-size: 13px;
    font-weight: 500;
}
QPushButton#NavButton:hover {
    background: __NAV_HOVER_BG__;
    color: __NAV_HOVER_TEXT__;
    border: none;
}
QPushButton#NavButton:checked {
    background: __NAV_CHECKED_BG__;
    color: __NAV_CHECKED_TEXT__;
    font-weight: 600;
    border: none;
}
QPushButton#NavButton:checked:hover {
    background: __NAV_CHECKED_BG__;
    color: __NAV_CHECKED_TEXT__;
}

/* Apple 分组圆角卡片 */
QFrame#Card {
    background: __CARD_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 14px;
}

/* 主操作按钮（纯正 Apple 系统色） */
QPushButton#PrimaryButton {
    background: __PRIMARY__;
    color: __PRIMARY_TEXT__;
    border: none;
    border-radius: 9px;
    padding: 10px 22px;
    font-size: 14px;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover {
    background: __PRIMARY_HOVER__;
    color: __PRIMARY_TEXT__;
    border: none;
}
QPushButton#PrimaryButton:pressed {
    background: __PRIMARY_PRESSED__;
    color: __PRIMARY_TEXT__;
    border: none;
}
QPushButton#PrimaryButton:disabled {
    background: __PRIMARY_DISABLED_BG__;
    color: __PRIMARY_DISABLED_TEXT__;
}

/* 工具栏紧凑主按钮 */
QPushButton#CompactPrimary {
    background: __PRIMARY__;
    color: __PRIMARY_TEXT__;
    border: none;
    border-radius: 8px;
    padding: 6px 15px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#CompactPrimary:hover {
    background: __PRIMARY_HOVER__;
    color: __PRIMARY_TEXT__;
    border: none;
}
QPushButton#CompactPrimary:pressed {
    background: __PRIMARY_PRESSED__;
    color: __PRIMARY_TEXT__;
    border: none;
}
QPushButton#CompactPrimary:disabled {
    background: __PRIMARY_DISABLED_BG__;
    color: __PRIMARY_DISABLED_TEXT__;
}

/* 危险/停止按钮 */
QPushButton#StopButton {
    background: __STOP_BG__;
    color: __STOP_TEXT__;
    border: 1px solid __STOP_BORDER__;
    border-radius: 9px;
    padding: 10px 22px;
    font-size: 14px;
    font-weight: 600;
}
QPushButton#StopButton:hover {
    background: __STOP_HOVER_BG__;
    color: __STOP_TEXT__;
    border-color: __STOP_BORDER__;
}
QPushButton#CompactStopButton {
    background: __STOP_BG__;
    color: __STOP_TEXT__;
    border: 1px solid __STOP_BORDER__;
    border-radius: 8px;
    padding: 6px 14px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#CompactStopButton:hover {
    background: __STOP_HOVER_BG__;
    color: __STOP_TEXT__;
    border-color: __STOP_BORDER__;
}
QPushButton#CompactStopButton:disabled {
    background: __BTN_BG__;
    color: __BTN_DISABLED_TEXT__;
    border-color: __BTN_DISABLED_BORDER__;
}

/* macOS 标准次级按钮 */
QPushButton {
    background: __BTN_BG__;
    color: __BTN_TEXT__;
    border: 1px solid __BTN_BORDER__;
    border-radius: 8px;
    padding: 6px 14px;
    font-size: 12px;
    font-weight: 500;
}
QPushButton:hover {
    background: __BTN_HOVER_BG__;
    border-color: __BTN_BORDER__;
    color: __TEXT__;
}
QPushButton:pressed {
    background: __BTN_PRESSED_BG__;
    border-color: __BTN_BORDER__;
    color: __TEXT__;
}
QPushButton:disabled {
    color: __BTN_DISABLED_TEXT__;
    border-color: __BTN_DISABLED_BORDER__;
    background: __BTN_BG__;
}

QPushButton#PresetButton {
    background: __BTN_BG__;
    color: __BTN_TEXT__;
    border: 1px solid __BTN_BORDER__;
    border-radius: 9px;
    padding: 8px 20px;
    font-size: 13px;
    font-weight: 500;
}
QPushButton#PresetButton:hover {
    background: __BTN_HOVER_BG__;
    border-color: __BTN_BORDER__;
    color: __TEXT__;
}
QPushButton#PresetButton:checked {
    background: __PRIMARY__;
    color: __PRIMARY_TEXT__;
    border: 1px solid __PRIMARY__;
    font-weight: 600;
}
QPushButton#PresetButton:checked:hover {
    background: __PRIMARY_HOVER__;
    border-color: __PRIMARY_HOVER__;
    color: __PRIMARY_TEXT__;
}

QPushButton#StepButton {
    padding: 0;
    min-width: 30px;
    max-width: 30px;
    min-height: 30px;
    max-height: 30px;
    border-radius: 8px;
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
    padding: 4px 0;
}
QPushButton#CollapseHeader:hover { color: __ACCENT_TEXT__; background: transparent; border: none; }

/* 极细 macOS 胶囊滚动条 */
QScrollArea { background: transparent; border: none; }
QWidget#ScrollBody { background: transparent; }
QScrollBar:vertical { background: transparent; width: 6px; margin: 2px 0; }
QScrollBar::handle:vertical { background: __SCROLLBAR_HANDLE__; border-radius: 3px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: __MUTED__; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; background: transparent; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 6px; margin: 0 2px; }
QScrollBar::handle:horizontal { background: __SCROLLBAR_HANDLE__; border-radius: 3px; min-width: 28px; }
QScrollBar::handle:horizontal:hover { background: __MUTED__; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; background: transparent; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }

/* 输入框、下拉框与多行文本框 */
QComboBox, QLineEdit, QSpinBox {
    background: __INPUT_BG__;
    color: __INPUT_TEXT__;
    border: 1px solid __INPUT_BORDER__;
    border-radius: 8px;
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
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView {
    background: __POPUP_BG__;
    color: __TEXT__;
    selection-background-color: __POPUP_SEL_BG__;
    selection-color: __POPUP_SEL_TEXT__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 10px;
    padding: 4px;
    outline: 0;
}
QPlainTextEdit {
    background: __INPUT_BG__;
    color: __INPUT_TEXT__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 10px;
    padding: 8px;
    selection-background-color: __PRIMARY__;
    selection-color: __PRIMARY_TEXT__;
}

/* macOS 圆角复选框 */
QCheckBox { spacing: 7px; color: __TEXT__; }
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1px solid __INPUT_BORDER__;
    background: __INPUT_BG__;
}
QCheckBox::indicator:hover { border-color: __PRIMARY__; }
QCheckBox::indicator:checked {
    background: __PRIMARY__;
    border-color: __PRIMARY__;
}
QCheckBox::indicator:disabled {
    background: __BTN_BG__;
    border-color: __BTN_DISABLED_BORDER__;
}

/* macOS 菜单与提示 */
QMenu {
    background: __POPUP_BG__;
    color: __TEXT__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 10px;
    padding: 5px;
}
QMenu::item { padding: 6px 24px 6px 12px; border-radius: 6px; }
QMenu::item:selected { background: __POPUP_SEL_BG__; color: __POPUP_SEL_TEXT__; }
QMenu::item:disabled { color: __BTN_DISABLED_TEXT__; }
QMenu::separator { height: 1px; background: __CARD_BORDER__; margin: 4px 8px; }
QToolTip {
    background: __TOOLTIP_BG__;
    color: __TOOLTIP_TEXT__;
    border: 1px solid __TOOLTIP_BORDER__;
    border-radius: 7px;
    padding: 4px 8px;
}
QDialog, QMessageBox { background: __DIALOG_BG__; }
QMessageBox QLabel { color: __TEXT__; }

/* Apple Segmented Control（分段控制器：版本切换 / 插件筛选） */
QWidget#SegmentGroup {
    background: __SEGMENT_BG__;
    border: none;
    border-radius: 10px;
}
QPushButton#TabButton {
    background: transparent;
    color: __MUTED__;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 6px 16px;
    font-size: 13px;
    font-weight: 500;
}
QPushButton#TabButton:hover {
    color: __TEXT__;
    background: transparent;
    border: 1px solid transparent;
}
QPushButton#TabButton:checked {
    background: __SEGMENT_ACTIVE_BG__;
    color: __SEGMENT_ACTIVE_TEXT__;
    border: 1px solid __SEGMENT_ACTIVE_BORDER__;
    font-weight: 600;
}

QWidget#PluginFilterTabs {
    background: __SEGMENT_BG__;
    border: none;
    border-radius: 11px;
}
QWidget#PluginFilterTabs QPushButton {
    background: transparent;
    color: __MUTED__;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 7px 16px;
    font-size: 13px;
    font-weight: 500;
}
QWidget#PluginFilterTabs QPushButton:hover {
    color: __TEXT__;
    background: transparent;
    border-color: transparent;
}
QWidget#PluginFilterTabs QPushButton:checked {
    background: __SEGMENT_ACTIVE_BG__;
    color: __SEGMENT_ACTIVE_TEXT__;
    border: 1px solid __SEGMENT_ACTIVE_BORDER__;
    font-weight: 600;
}
QWidget#PluginFilterTabs QPushButton:checked:hover {
    background: __SEGMENT_ACTIVE_BG__;
    border-color: __SEGMENT_ACTIVE_BORDER__;
    color: __SEGMENT_ACTIVE_TEXT__;
}

/* 无网格线 Apple 风格表格 */
QTableWidget#VersionsTable, QTableWidget#PluginTable {
    background: __CARD_BG__;
    color: __TEXT__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 10px;
    gridline-color: transparent;
    font-size: 12px;
    outline: 0;
    alternate-background-color: __TABLE_ALT_BG__;
}
QTableWidget#VersionsTable::item, QTableWidget#PluginTable::item {
    padding: 5px 10px;
    border: none;
}
QTableWidget#VersionsTable::item:selected, QTableWidget#PluginTable::item:selected {
    background: __NAV_CHECKED_BG__;
    color: __NAV_CHECKED_TEXT__;
}
QHeaderView::section {
    background: __TABLE_HEADER_BG__;
    color: __MUTED__;
    border: none;
    border-bottom: 1px solid __CARD_BORDER__;
    padding: 8px 10px;
    font-size: 12px;
    font-weight: 600;
}
QTableCornerButton::section { background: __TABLE_HEADER_BG__; border: none; }

/* 插件统计卡、操作条与行内按钮 */
QFrame#PluginStatCard {
    background: __CARD_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 14px;
}
QLabel#PluginStatLabel { font-size: 11px; font-weight: 500; color: __MUTED__; }
QLabel#PluginStatValue { font-size: 23px; font-weight: 700; color: __TEXT__; }
QWidget#PluginActionBar {
    background: __CARD_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 11px;
}
QLabel#CountPill {
    background: __PRIMARY__;
    color: __PRIMARY_TEXT__;
    border-radius: 9px;
    padding: 2px 10px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#RowUpdateBtn {
    background: __NAV_CHECKED_BG__;
    color: __NAV_CHECKED_TEXT__;
    border: none;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}
QPushButton#RowUpdateBtn:hover {
    background: __PRIMARY__;
    color: __PRIMARY_TEXT__;
}
QPushButton#RowUpdateBtn:disabled {
    color: __MUTED__;
    background: __SEGMENT_BG__;
}
QWidget#PluginListContainer {
    background: __CARD_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 14px;
}

/* 侧栏品牌标识与首页组件（Apple 极简风） */
QLabel#LogoAvatar {
    border-radius: 22px;
    border: none;
    background: __LOGO_CIRCLE_BG__;
}
QLabel#BrandTitle { font-size: 19px; font-weight: 700; color: __SIDEBAR_TEXT__; }
QLabel#BrandSub { font-size: 11px; color: __SIDEBAR_MUTED__; }
QFrame#HeroBanner {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 __HERO_FROM__, stop:1 __HERO_TO__);
    border: 1px solid __CARD_BORDER__;
    border-radius: 16px;
}
QLabel#HeroSub { font-size: 13px; color: __MUTED__; }
QLabel#ResName { font-size: 12px; color: __MUTED__; }
QLabel#ResValue { font-size: 12px; font-weight: 600; color: __TEXT__; }
QProgressBar#ResBar {
    background: __BAR_BG__;
    border: none;
    border-radius: 3px;
}
QProgressBar#ResBar::chunk {
    background: __PRIMARY__;
    border-radius: 3px;
}
QPushButton#DirItem {
    text-align: left;
    padding: 13px 16px;
    background: __DIR_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 12px;
    color: __TEXT__;
    font-size: 13px;
    font-weight: 500;
}
QPushButton#DirItem:hover {
    background: __DIR_HOVER_BG__;
    border-color: __BTN_BORDER__;
    color: __TEXT__;
}
QPushButton#DirItem:pressed {
    background: __BTN_PRESSED_BG__;
}
QFrame#StatusFloat {
    background: __FLOAT_BG__;
    border: 1px solid __CARD_BORDER__;
    border-radius: 16px;
}
QLabel#StatusAddr { font-size: 12px; color: __MUTED__; }
QPushButton#BigStart {
    background: __PRIMARY__;
    color: __PRIMARY_TEXT__;
    border: none;
    border-radius: 11px;
    padding: 12px 20px;
    font-size: 15px;
    font-weight: 600;
}
QPushButton#BigStart:hover {
    background: __PRIMARY_HOVER__;
    border: none;
    color: __PRIMARY_TEXT__;
}
QPushButton#BigStart:pressed {
    background: __PRIMARY_PRESSED__;
    border: none;
    color: __PRIMARY_TEXT__;
}
QPushButton#BigStart:disabled {
    background: __PRIMARY_DISABLED_BG__;
    color: __PRIMARY_DISABLED_TEXT__;
}
QLabel#EnvSummary { font-size: 11px; color: __MUTED__; }
"""


def build_qss(cfg: dict) -> str:
    pal = dict(palette_for(theme_key(cfg)))
    qss = _QSS_TEMPLATE
    for key, val in pal.items():
        qss = qss.replace(f"__{key.upper()}__", str(val))
    return qss


def apply_theme(app, cfg: dict) -> None:
    app.setStyleSheet(build_qss(cfg))


def switch_theme(app, key: str) -> bool:
    """切换并持久化外观主题，同时刷新标题栏、导航图标与各页配色。"""
    if key not in THEME_PALETTES:
        return False
    cfg = app.config
    b = cfg.setdefault("branding", {})
    if not isinstance(b, dict):
        b = {}
        cfg["branding"] = b
    b["theme"] = key
    config_mod.save_config(cfg)
    inst = QApplication.instance()
    if inst is not None:
        inst.setStyleSheet(build_qss(cfg))
    apply_titlebar(app, cfg)
    for name in ("_refresh_nav_icons", "_refresh_titlebar_icons"):
        fn = getattr(app, name, None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
    for pg in (getattr(app, "pages", None) or []):
        panel = pg.get("panel") if isinstance(pg, dict) else None
        fn = getattr(panel, "_on_theme_changed", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
    return True


def swatch_icon(hex_color: str) -> QIcon:
    """自绘 12x12 圆角色块，供右上角皮肤菜单展示主题色。"""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QPainter, QPixmap

    pm = QPixmap(12, 12)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(hex_color))
    p.drawRoundedRect(QRectF(1, 1, 10, 10), 3, 3)
    p.end()
    return QIcon(pm)


def _win_colorref(hex_color: str, fallback: str) -> int:
    """把 #RRGGBB 转为 Windows COLORREF（0x00BBGGRR）。"""
    v = str(hex_color or "").strip().lstrip("#")
    if len(v) != 6:
        v = fallback.lstrip("#")
    try:
        r, g, b = int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    except ValueError:
        r, g, b = 28, 28, 30
    return r | (g << 8) | (b << 16)


def apply_titlebar(window, cfg: dict) -> None:
    """让 Windows 11 系统标题栏与圆角跟随当前 Apple 主题配色，与下方界面融为一体。

    调用 DWM 属性：
    - 20 深色模式开关
    - 33 窗口圆角偏好（DWMWCP_ROUND = 2）
    - 34 窗口边框色、35 标题栏底色、36 标题文字色
    非 Windows 或旧系统不支持时静默跳过，不影响其余功能。
    无边框自绘标题栏下 DWM 属性不生效也不报错，保持静默兼容。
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
        bg = _win_colorref(pal.get("bg", ""), "#1c1c1e")
        fg = _win_colorref(pal.get("text", ""), "#f5f5f7")
        border = _win_colorref(pal.get("sidebar_border", ""), pal.get("bg", "#1c1c1e"))
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
        ]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long
        dark = ctypes.c_int(1 if key == "dark" else 0)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        round_pref = ctypes.c_int(2)
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref))
        for attr, val in ((35, bg), (36, fg), (34, border)):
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
    """自绘 20x20 SF Symbols 质感单色线性导航图标，不依赖字体与图片资源。"""
    import math

    from PySide6.QtCore import QLineF, QRectF, Qt
    from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

    pm = QPixmap(20, 20)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 1.55)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)

    def _ln(x1: float, y1: float, x2: float, y2: float) -> None:
        p.drawLine(QLineF(x1, y1, x2, y2))

    if name == "home":
        _ln(3, 9, 10, 3)
        _ln(10, 3, 17, 9)
        p.drawRoundedRect(QRectF(5, 8.5, 10, 8), 1.8, 1.8)
        _ln(8.5, 16.5, 8.5, 12.2)
        _ln(11.5, 12.2, 11.5, 16.5)
        _ln(8.5, 12.2, 11.5, 12.2)
    elif name == "models":
        p.drawRoundedRect(QRectF(3, 4, 14, 12), 2.5, 2.5)
        _ln(3, 8.2, 17, 8.2)
        _ln(7.2, 12, 12.8, 12)
    elif name == "plugins":
        p.drawRoundedRect(QRectF(3, 6.5, 6.2, 6.8), 1.8, 1.8)
        p.drawRoundedRect(QRectF(10.8, 6.5, 6.2, 6.8), 1.8, 1.8)
        _ln(9.2, 10, 10.8, 10)
        _ln(6.1, 3.8, 6.1, 6.5)
        _ln(13.9, 13.3, 13.9, 16.2)
    elif name == "versions":
        _ln(4, 6.2, 16, 6.2)
        _ln(13.2, 3.4, 16, 6.2)
        _ln(13.2, 9.0, 16, 6.2)
        _ln(16, 13.8, 4, 13.8)
        _ln(6.8, 11.0, 4, 13.8)
        _ln(6.8, 16.6, 4, 13.8)
    elif name == "skins":
        from PySide6.QtGui import QPainterPath

        path = QPainterPath()
        path.moveTo(7.5, 3.8)
        path.quadTo(10.0, 6.4, 12.5, 3.8)
        path.lineTo(14.6, 4.4)
        path.lineTo(17.4, 7.2)
        path.lineTo(15.2, 9.5)
        path.lineTo(13.8, 8.3)
        path.lineTo(13.8, 16.3)
        path.lineTo(6.2, 16.3)
        path.lineTo(6.2, 8.3)
        path.lineTo(4.8, 9.5)
        path.lineTo(2.6, 7.2)
        path.lineTo(5.4, 4.4)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "advanced":
        p.drawEllipse(QRectF(6.5, 6.5, 7, 7))
        for a in range(0, 360, 45):
            rad = math.radians(a)
            _ln(
                10 + 6.8 * math.cos(rad),
                10 + 6.8 * math.sin(rad),
                10 + 8.6 * math.cos(rad),
                10 + 8.6 * math.sin(rad),
            )
    elif name == "sync":
        p.drawArc(QRectF(4, 4, 12, 12), 35 * 16, 285 * 16)
        _ln(13.2, 3.5, 16, 6.2)
        _ln(13.2, 8.8, 16, 6.2)
    elif name == "library":
        p.drawRoundedRect(QRectF(3, 3.2, 14, 3.8), 1.4, 1.4)
        p.drawRoundedRect(QRectF(3, 8.1, 14, 3.8), 1.4, 1.4)
        p.drawRoundedRect(QRectF(3, 13.0, 14, 3.8), 1.4, 1.4)
    elif name == "workflow":
        p.drawRoundedRect(QRectF(3, 3, 5, 5), 1.5, 1.5)
        p.drawRoundedRect(QRectF(12, 3, 5, 5), 1.5, 1.5)
        p.drawRoundedRect(QRectF(7.2, 12, 5.6, 5), 1.5, 1.5)
        _ln(8, 5.5, 12, 5.5)
        _ln(5.5, 8, 5.5, 10)
        _ln(5.5, 10, 14.5, 10)
        _ln(14.5, 8, 14.5, 10)
        _ln(10, 10, 10, 12)
    elif name == "gallery":
        p.drawRoundedRect(QRectF(3, 4, 14, 12), 2.5, 2.5)
        _ln(3.6, 13.2, 8.2, 9.2)
        _ln(8.2, 9.2, 11.2, 12.2)
        _ln(11.2, 12.2, 16.4, 9.2)
        p.drawEllipse(QRectF(12.5, 6.0, 2.0, 2.0))
    else:
        p.drawEllipse(QRectF(5, 5, 10, 10))
    p.end()
    return QIcon(pm)


def filter_icon(name: str, color: str) -> QIcon:
    """自绘 20x20 SF Symbols 质感单色线性筛选图标，供插件分段控制器使用。"""
    from PySide6.QtCore import QLineF, QPoint, QRectF, Qt
    from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygon

    pm = QPixmap(20, 20)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 1.55)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)

    def _ln(x1: float, y1: float, x2: float, y2: float) -> None:
        p.drawLine(QLineF(x1, y1, x2, y2))

    if name == "all":
        p.drawRoundedRect(QRectF(3.2, 3.2, 5.2, 5.2), 1.5, 1.5)
        p.drawRoundedRect(QRectF(11.6, 3.2, 5.2, 5.2), 1.5, 1.5)
        p.drawRoundedRect(QRectF(3.2, 11.6, 5.2, 5.2), 1.5, 1.5)
        p.drawRoundedRect(QRectF(11.6, 11.6, 5.2, 5.2), 1.5, 1.5)
    elif name == "git":
        p.drawEllipse(QRectF(3.2, 3.2, 4.0, 4.0))
        p.drawEllipse(QRectF(3.2, 12.8, 4.0, 4.0))
        p.drawEllipse(QRectF(12.8, 3.2, 4.0, 4.0))
        _ln(5, 7, 5, 13)
        _ln(15, 7, 15, 9)
        _ln(15, 9, 6, 11)
    elif name == "local":
        pts = QPolygon([QPoint(3, 5), QPoint(8, 5), QPoint(10, 7),
                        QPoint(17, 7), QPoint(17, 16), QPoint(3, 16)])
        p.drawPolygon(pts)
        _ln(3, 7, 8, 7)
    elif name == "outdated":
        _ln(10, 15.5, 10, 4.2)
        _ln(10, 4.2, 5.5, 8.7)
        _ln(10, 4.2, 14.5, 8.7)
        _ln(5.5, 17, 14.5, 17)
    elif name == "disabled":
        p.drawEllipse(QRectF(3.2, 3.2, 13.6, 13.6))
        _ln(6.2, 13.8, 13.8, 6.2)
    else:
        p.drawEllipse(QRectF(5, 5, 10, 10))
    p.end()
    return QIcon(pm)
