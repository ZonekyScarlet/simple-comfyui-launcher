"""主窗口：左侧导航 + 右侧页面栈 + 模块加载。"""
from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QBitmap, QGuiApplication, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import version
from core import branding, plugin
from core.process import ComfyProcess
from core.update_dialog import UpdateDialog

_NAV_ICONS = {
    "启动控制": "home",
    "插件管理": "plugins",
    "版本切换": "versions",
    "皮肤": "skins",
    "高级设置": "advanced",
    "课程环境同步": "sync",
    "模型库": "library",
    "图库": "gallery",
}


class MainWindow(QMainWindow):
    def __init__(self, cfg: dict):
        super().__init__()
        self.config = cfg
        b = cfg.get("branding", {})
        self.setWindowTitle(b.get("product_name", "ComfyUI 启动器"))
        self.resize(1060, 720)
        self.setMinimumSize(940, 640)
        self._restore_geometry()
        self.proc = ComfyProcess(cfg)
        self.gpus: list[dict] = []

        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- 左侧导航（圆形品牌标识 + 图标菜单） ----
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(208)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(14, 22, 14, 14)
        sv.setSpacing(4)

        logo = QLabel()
        logo.setObjectName("LogoAvatar")
        logo.setFixedSize(108, 108)
        logo.setAlignment(Qt.AlignCenter)
        pm = QPixmap(branding.logo_pixmap_path(cfg))
        if not pm.isNull():
            inner = pm.scaled(72, 72, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            canvas = QPixmap(104, 104)
            canvas.fill(Qt.transparent)
            cp = QPainter(canvas)
            cp.drawPixmap((104 - inner.width()) // 2, (104 - inner.height()) // 2, inner)
            cp.end()
            mask = QBitmap(canvas.size())
            mask.fill(Qt.color0)
            mp = QPainter(mask)
            mp.setBrush(Qt.color1)
            mp.setPen(Qt.NoPen)
            mp.drawEllipse(0, 0, 104, 104)
            mp.end()
            canvas.setMask(mask)
            logo.setPixmap(canvas)
        sv.addWidget(logo, alignment=Qt.AlignHCenter)
        sv.addSpacing(12)

        pn = QLabel("ComfyUI")
        pn.setObjectName("BrandTitle")
        pn.setAlignment(Qt.AlignHCenter)
        sv.addWidget(pn)
        cn = QLabel(f'{b.get("company_name", "")} AI 课程专用')
        cn.setObjectName("BrandSub")
        cn.setAlignment(Qt.AlignHCenter)
        sv.addWidget(cn)
        sv.addSpacing(20)

        self.nav_layout = QVBoxLayout()
        self.nav_layout.setSpacing(4)
        sv.addLayout(self.nav_layout)
        sv.addStretch(1)

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(6)
        vl = QLabel(f"V{version.display_version()}")
        vl.setObjectName("VersionLabel")
        foot.addWidget(vl)
        foot.addStretch(1)
        upd_btn = QPushButton("版本更新")
        upd_btn.setObjectName("SideUpdateBtn")
        upd_btn.setCursor(Qt.PointingHandCursor)
        upd_btn.setToolTip("检查并下载启动器新版本")
        upd_btn.clicked.connect(self._open_update)
        foot.addWidget(upd_btn)
        sv.addLayout(foot)
        outer.addWidget(side)

        # ---- 右侧内容 ----
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(24, 20, 24, 20)
        wl.setSpacing(0)
        self.stack = QStackedWidget()
        wl.addWidget(self.stack)
        outer.addWidget(wrap, 1)

        self.pages: list[dict] = []
        self._nav_icons: list[tuple[str, object, object]] = []
        self._load_modules()

    def _load_modules(self) -> None:
        pages = plugin.load_modules(self)
        pal = branding.palette_for(branding.theme_key(self.config))
        for i, pg in enumerate(pages):
            btn = QPushButton(pg["title"])
            btn.setObjectName("NavButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            key = _NAV_ICONS.get(pg["title"], "")
            if key:
                normal = branding.nav_icon(key, pal["nav_text"])
                checked = branding.nav_icon(key, pal["nav_checked_text"])
                btn.setIcon(normal)
                btn.setIconSize(QSize(20, 20))
                self._nav_icons.append((key, normal, checked))
            else:
                self._nav_icons.append(("", None, None))
            btn.clicked.connect(lambda checked=False, idx=i: self._switch(idx))
            self.nav_layout.addWidget(btn)
            self.stack.addWidget(pg["panel"])
            self.pages.append(pg)
        if pages:
            self.nav_layout.itemAt(0).widget().setChecked(True)
            self.stack.setCurrentIndex(0)
            self._switch(0)

    def _switch(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        for i in range(self.nav_layout.count()):
            w = self.nav_layout.itemAt(i).widget()
            if isinstance(w, QPushButton):
                on = (i == idx)
                w.setChecked(on)
                if i < len(self._nav_icons):
                    _, normal, checked = self._nav_icons[i]
                    if normal is not None and checked is not None:
                        w.setIcon(checked if on else normal)  # pyright: ignore[reportArgumentType]

    def _open_update(self) -> None:
        UpdateDialog(self, self.config).exec()

    def _restore_geometry(self) -> None:
        """恢复上次关闭时的窗口位置（双屏：记住上次所在的屏幕）。

        只信任仍在某块屏幕可用区域内的位置；显示器变动导致越界时退回主屏居中。
        """
        try:
            ui = self.config.get("ui") or {}
            g = ui.get("geometry") if isinstance(ui, dict) else None
            if not isinstance(g, dict):
                return
            x, y, w, h = g.get("x"), g.get("y"), g.get("w"), g.get("h")
            if not (isinstance(x, int) and isinstance(y, int)
                    and isinstance(w, int) and isinstance(h, int)):
                return
            if w < 200 or h < 200:
                return
            rect = QRect(x, y, w, h)
            screens = QGuiApplication.screens() or []
            if not any(s.availableGeometry().intersects(rect) for s in screens):
                return   # 位置不在任何屏幕内（显示器拔掉了/换分辨率），用默认
            self.setGeometry(rect)
        except Exception:  # noqa: BLE001
            pass

    def _save_geometry(self) -> None:
        """保存窗口位置到配置，下次启动回到同一块屏幕。"""
        try:
            g = self.geometry()
            ui = self.config.get("ui")
            if not isinstance(ui, dict):
                ui = {}
                self.config["ui"] = ui
            ui["geometry"] = {"x": int(g.x()), "y": int(g.y()),
                              "w": int(g.width()), "h": int(g.height())}
            from core import config as config_mod
            config_mod.save_config(self.config)
        except Exception:  # noqa: BLE001
            pass

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        branding.apply_titlebar(self, self.config)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._save_geometry()
        try:
            self.proc.shutdown()
        except Exception:
            pass
        super().closeEvent(event)
