"""皮肤：Apple 风格深色 / 浅色 / 环保色主题切换。"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import branding
from core import config as config_mod

TITLE = "皮肤"
ORDER = 5


class _MacThemePreview(QWidget):
    """迷你 macOS 窗口缩略图预览：展示侧栏、红黄绿点、卡片与主按钮配色。"""

    def __init__(self, pal: dict[str, str], parent=None):
        super().__init__(parent)
        self._pal = pal
        self.setFixedHeight(112)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = self._pal
        r = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        rad = 10.0

        # 窗口主体底色
        p.setPen(QPen(QColor(pal["card_border"]), 1.0))
        p.setBrush(QColor(pal["bg"]))
        p.drawRoundedRect(r, rad, rad)

        # 左侧栏区域
        side_w = max(54.0, r.width() * 0.28)
        p.save()
        from PySide6.QtGui import QPainterPath

        clip = QPainterPath()
        clip.addRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), rad - 0.5, rad - 0.5)
        p.setClipPath(clip)

        p.setPen(Qt.NoPen)
        p.setBrush(QColor(pal["sidebar_bg"]))
        p.drawRect(QRectF(r.left(), r.top(), side_w, r.height()))

        # 侧栏分隔线
        p.setPen(QPen(QColor(pal["sidebar_border"]), 1.0))
        p.drawLine(int(side_w), int(r.top()), int(side_w), int(r.bottom()))

        # macOS 装饰三点
        p.setPen(Qt.NoPen)
        for i, c in enumerate(("#ff5f57", "#febc2e", "#28c840")):
            p.setBrush(QColor(c))
            p.drawEllipse(QRectF(11 + i * 11, 11, 6.5, 6.5))

        # 侧栏模拟导航项
        p.setBrush(QColor(pal["nav_checked_bg"]))
        p.drawRoundedRect(QRectF(8, 28, side_w - 16, 12), 4, 4)
        p.setBrush(QColor(pal["nav_checked_text"]))
        p.drawRoundedRect(QRectF(13, 32, side_w - 30, 4), 2, 2)

        for row in range(3):
            y = 46 + row * 15
            p.setBrush(QColor(pal["sidebar_muted"]))
            p.drawRoundedRect(QRectF(13, y, side_w - 28 - (row % 2) * 6, 4), 2, 2)

        # 右侧内容区：顶部标题条 + 两张卡片 + 主按钮
        cx = side_w + 12
        cw = r.width() - side_w - 24
        p.setBrush(QColor(pal["text"]))
        p.drawRoundedRect(QRectF(cx, 14, min(68.0, cw * 0.45), 6), 3, 3)

        # 卡片 1（Hero 示意）
        card1 = QRectF(cx, 28, cw, 34)
        p.setPen(QPen(QColor(pal["card_border"]), 1.0))
        p.setBrush(QColor(pal["card_bg"]))
        p.drawRoundedRect(card1, 7, 7)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(pal["muted"]))
        p.drawRoundedRect(QRectF(cx + 8, 37, cw * 0.42, 4), 2, 2)
        p.setBrush(QColor(pal["bar_bg"]))
        p.drawRoundedRect(QRectF(cx + 8, 48, cw * 0.52, 4), 2, 2)
        p.setBrush(QColor(pal["primary"]))
        p.drawRoundedRect(QRectF(cx + 8, 48, cw * 0.34, 4), 2, 2)

        # 底部两张小卡片 + 主色按钮
        card2 = QRectF(cx, 70, cw * 0.52, 30)
        p.setPen(QPen(QColor(pal["card_border"]), 1.0))
        p.setBrush(QColor(pal["card_bg"]))
        p.drawRoundedRect(card2, 7, 7)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(pal["muted"]))
        p.drawRoundedRect(QRectF(cx + 8, 82, cw * 0.30, 4), 2, 2)

        btn_w = max(36.0, cw * 0.40)
        btn_r = QRectF(cx + cw - btn_w, 73, btn_w, 24)
        p.setBrush(QColor(pal["primary"]))
        p.drawRoundedRect(btn_r, 6, 6)
        p.setBrush(QColor(pal["primary_text"]))
        p.drawRoundedRect(QRectF(btn_r.left() + 10, btn_r.top() + 10, max(12.0, btn_w - 20), 4), 2, 2)

        p.restore()
        p.end()


def register(app, panel) -> None:
    lay = panel.layout()
    cfg = app.config
    if not isinstance(cfg.get("branding"), dict):
        cfg["branding"] = {}
    b = cfg["branding"]

    title = QLabel("外观与皮肤")
    title.setObjectName("PageTitle")
    lay.addWidget(title)
    sub = QLabel("三套主题均采用 Apple 极简视觉规范，切换后立即生效并自动记住。")
    sub.setObjectName("PageSub")
    sub.setWordWrap(True)
    lay.addWidget(sub)

    card_row = QHBoxLayout()
    card_row.setSpacing(16)
    cards: dict[str, dict] = {}

    status_lbl = QLabel("")
    status_lbl.setObjectName("Muted")
    status_lbl.setWordWrap(True)

    def current_key() -> str:
        return branding.theme_key(cfg)

    def refresh() -> None:
        cur = current_key()
        for key, info in cards.items():
            active = key == cur
            info["badge"].setVisible(active)
            btn = info["btn"]
            btn.setEnabled(not active)
            btn.setText("当前使用中" if active else "应用此主题")
            btn.setObjectName("" if active else "CompactPrimary")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def use_theme(key: str, label: str) -> None:
        if key not in branding.THEME_PALETTES:
            return
        b["theme"] = key
        save_note = ""
        try:
            config_mod.save_config(cfg)
        except Exception as e:  # noqa: BLE001
            save_note = f"（保存失败：{e}）"
        inst = QApplication.instance()
        if inst is not None:
            inst.setStyleSheet(branding.build_qss(cfg))
        branding.apply_titlebar(app, cfg)
        refresh_nav = getattr(app, "_refresh_nav_icons", None)
        if callable(refresh_nav):
            try:
                refresh_nav()
            except Exception:  # noqa: BLE001
                pass
        for pg in (getattr(app, "pages", None) or []):
            pg_panel = pg.get("panel") if isinstance(pg, dict) else None
            fn = getattr(pg_panel, "_on_theme_changed", None)
            if callable(fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
        refresh()
        status_lbl.setText(f"主题已切换：{label}{save_note}")

    for theme in branding.THEMES:
        key = theme["key"]
        label = theme["label"]
        pal = branding.palette_for(key)

        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(18, 18, 18, 18)
        cl.setSpacing(12)

        # 迷你 macOS 窗口预览
        preview = _MacThemePreview(pal)
        cl.addWidget(preview)

        head = QHBoxLayout()
        head.setSpacing(6)
        name = QLabel(label)
        name.setObjectName("H2")
        head.addWidget(name)
        head.addStretch(1)
        badge = QLabel("● 当前使用")
        badge.setStyleSheet(
            f"color: {pal.get('accent_text', pal['primary'])}; font-weight: 600; font-size: 12px;"
        )
        badge.setVisible(False)
        head.addWidget(badge)
        cl.addLayout(head)

        desc = QLabel(theme["desc"])
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        desc.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        desc.setMinimumHeight(48)
        cl.addWidget(desc)

        cl.addStretch(1)

        btn = QPushButton("应用此主题")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setMinimumHeight(34)
        btn.clicked.connect(lambda checked=False, k=key, lb=label: use_theme(k, lb))
        cl.addWidget(btn)

        cards[key] = {"btn": btn, "badge": badge, "frame": card}
        card_row.addWidget(card, 1)

    lay.addLayout(card_row)

    status_lbl.setText("")
    lay.addWidget(status_lbl)
    lay.addStretch(1)

    panel._on_theme_changed = refresh
    refresh()
