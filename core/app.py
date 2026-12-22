"""主窗口：左侧导航 + 右侧页面栈 + 模块加载。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMainWindow, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget,
)

import version
from core import branding, plugin
from core.process import ComfyProcess


class MainWindow(QMainWindow):
    def __init__(self, cfg: dict):
        super().__init__()
        self.config = cfg
        b = cfg.get("branding", {})
        self.setWindowTitle(b.get("product_name", "ComfyUI 启动器"))
        self.resize(1060, 720)
        self.setMinimumSize(940, 640)
        self.proc = ComfyProcess(cfg)
        self.gpus: list[dict] = []

        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- 左侧导航 ----
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(200)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(14, 20, 14, 14)
        sv.setSpacing(4)

        logo = QLabel()
        logo_path = branding.logo_pixmap_path(cfg)
        pm = QPixmap(logo_path)
        if not pm.isNull():
            logo.setPixmap(pm.scaledToHeight(32, Qt.SmoothTransformation))
        sv.addWidget(logo)

        pn = QLabel(b.get("product_name", "ComfyUI 启动器"))
        pn.setObjectName("ProductName")
        sv.addWidget(pn)
        cn = QLabel(f'{b.get("company_name", "")} · 公司专用')
        cn.setObjectName("CompanyName")
        sv.addWidget(cn)
        sv.addSpacing(16)

        self.nav_layout = QVBoxLayout()
        self.nav_layout.setSpacing(4)
        sv.addLayout(self.nav_layout)
        sv.addStretch(1)

        vl = QLabel(f"V{version.__version__}")
        vl.setObjectName("VersionLabel")
        sv.addWidget(vl)
        outer.addWidget(side)

        # ---- 右侧内容 ----
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(26, 22, 26, 22)
        wl.setSpacing(0)
        self.stack = QStackedWidget()
        wl.addWidget(self.stack)
        outer.addWidget(wrap, 1)

        self.pages: list[dict] = []
        self._load_modules()

    def _load_modules(self) -> None:
        pages = plugin.load_modules(self)
        for i, pg in enumerate(pages):
            btn = QPushButton(pg["title"])
            btn.setObjectName("NavButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, idx=i: self._switch(idx))
            self.nav_layout.addWidget(btn)
            self.stack.addWidget(pg["panel"])
            self.pages.append(pg)
        if pages:
            self.nav_layout.itemAt(0).widget().setChecked(True)
            self.stack.setCurrentIndex(0)

    def _switch(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        for i in range(self.nav_layout.count()):
            w = self.nav_layout.itemAt(i).widget()
            if isinstance(w, QPushButton):
                w.setChecked(i == idx)

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            self.proc.shutdown()
        except Exception:
            pass
        super().closeEvent(event)
