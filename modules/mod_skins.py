"""皮肤：深色 / 浅色 / 公司色主题切换。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from core import branding
from core import config as config_mod

TITLE = "皮肤"
ORDER = 5

# 预览色块：调色板键 -> 中文提示
_SWATCHES = [
    ("sidebar_bg", "侧栏"),
    ("card_bg", "卡片"),
    ("primary", "主色"),
    ("text", "文字"),
]


def register(app, panel) -> None:
    lay = panel.layout()
    cfg = app.config
    if not isinstance(cfg.get("branding"), dict):
        cfg["branding"] = {}
    b = cfg["branding"]

    title = QLabel("皮肤")
    title.setObjectName("PageTitle")
    lay.addWidget(title)
    sub = QLabel("选择界面主题，切换后立即生效并自动记住。")
    sub.setObjectName("PageSub")
    sub.setWordWrap(True)
    lay.addWidget(sub)

    card_row = QHBoxLayout()
    card_row.setSpacing(14)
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
            btn.setText("当前使用中" if active else "使用")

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
        refresh()
        status_lbl.setText(f"主题已切换：{label}{save_note}")

    for theme in branding.THEMES:
        key = theme["key"]
        label = theme["label"]
        pal = branding.palette_for(key)

        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(18, 16, 18, 16)
        cl.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(6)
        name = QLabel(label)
        name.setObjectName("H2")
        head.addWidget(name)
        head.addStretch(1)
        badge = QLabel("✓ 当前使用")
        badge.setStyleSheet(f"color: {pal.get('accent_text', pal['primary'])}; font-weight: 600; font-size: 12px;")
        badge.setVisible(False)
        head.addWidget(badge)
        cl.addLayout(head)

        desc = QLabel(theme["desc"])
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        desc.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        desc.setMinimumHeight(56)
        cl.addWidget(desc)

        # 色块预览
        preview = QFrame()
        preview.setFixedHeight(54)
        preview.setStyleSheet(
            f"background: {pal['bg']}; border: 1px solid {pal['card_border']}; border-radius: 8px;"
        )
        pl = QHBoxLayout(preview)
        pl.setContentsMargins(10, 8, 10, 8)
        pl.setSpacing(6)
        for sk, sname in _SWATCHES:
            chip = QLabel()
            chip.setFixedSize(26, 26)
            chip.setToolTip(f"{sname}：{pal.get(sk, '')}")
            chip.setStyleSheet(
                f"background-color: {pal.get(sk, pal['card_bg'])}; "
                f"border: 1px solid {pal['card_border']}; border-radius: 5px;"
            )
            pl.addWidget(chip)
        pl.addStretch(1)
        cl.addWidget(preview)

        cl.addStretch(1)

        btn = QPushButton("使用")
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(lambda checked=False, k=key, lb=label: use_theme(k, lb))
        cl.addWidget(btn)

        cards[key] = {"btn": btn, "badge": badge, "frame": card}
        card_row.addWidget(card, 1)

    lay.addLayout(card_row)

    status_lbl.setText("")
    lay.addWidget(status_lbl)
    lay.addStretch(1)

    refresh()
