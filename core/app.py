"""主窗口：顶部融合标题栏 + 左侧导航 + 右侧页面栈 + 模块加载。"""
from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QGuiApplication, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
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


class _TitleBar(QFrame):
    """自定义顶栏：拖拽移动窗口，双击空白区切换最大化/还原。"""

    def __init__(self, window: MainWindow):
        super().__init__(window)
        self._window = window
        self._press_pos: QPoint | None = None
        self._manual_offset: QPoint | None = None

    def _on_button(self, event) -> bool:
        return isinstance(self.childAt(event.position().toPoint()), QPushButton)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and not self._on_button(event):
            self._press_pos = event.globalPosition().toPoint()
            self._manual_offset = None
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press_pos is not None and (event.buttons() & Qt.LeftButton):
            win = self._window
            if win.isMaximized() or win.isFullScreen():
                self._press_pos = None
                return
            if self._manual_offset is None:
                handle = win.windowHandle()
                if handle is not None and handle.startSystemMove():
                    self._press_pos = None
                    event.accept()
                    return
                self._manual_offset = self._press_pos - win.frameGeometry().topLeft()
            win.move(event.globalPosition().toPoint() - self._manual_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._press_pos = None
        self._manual_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and not self._on_button(event):
            self._window._toggle_maximize()  # noqa: SLF001
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    def __init__(self, cfg: dict):
        super().__init__()
        self.config = cfg
        b = cfg.get("branding", {})
        self.setWindowFlags(
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowMinimizeButtonHint
            | Qt.WindowMaximizeButtonHint
            | Qt.WindowSystemMenuHint
        )
        self.setWindowTitle(b.get("product_name", "ComfyUI 启动器"))
        self.resize(1060, 720)
        self.setMinimumSize(940, 640)
        self._restore_geometry()
        self._skip_save_on_close = False
        self._win_frame_inited = False
        self.proc = ComfyProcess(cfg)
        self.gpus: list[dict] = []

        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        root_v = QVBoxLayout(root)
        root_v.setContentsMargins(0, 0, 0, 0)
        root_v.setSpacing(0)

        # ---- 顶部融合标题栏（右上角：皮肤 / 缩小 / 最大化 / 关闭） ----
        title_bar = _TitleBar(self)
        title_bar.setObjectName("TitleBar")
        title_bar.setFixedHeight(38)
        tb = QHBoxLayout(title_bar)
        tb.setContentsMargins(12, 0, 8, 0)
        tb.setSpacing(8)

        app_pm = branding.app_icon(cfg).pixmap(18, 18)
        if app_pm.isNull():
            logo_src = QPixmap(branding.logo_pixmap_path(cfg))
            if not logo_src.isNull():
                app_pm = logo_src.scaled(18, 18, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        icon_lbl = QLabel()
        icon_lbl.setFixedSize(18, 18)
        icon_lbl.setPixmap(app_pm)
        tb.addWidget(icon_lbl)
        title_lbl = QLabel(b.get("product_name", "ComfyUI 启动器"))
        title_lbl.setObjectName("TitleBarTitle")
        tb.addWidget(title_lbl)
        tb.addStretch(1)

        tb_right = QHBoxLayout()
        tb_right.setSpacing(2)
        self._skin_btn = QPushButton()
        self._skin_btn.setObjectName("TitleBarSkinBtn")
        self._skin_btn.setFixedSize(34, 28)
        self._skin_btn.setIconSize(QSize(18, 18))
        self._skin_btn.setCursor(Qt.PointingHandCursor)
        self._skin_btn.clicked.connect(self._open_skin_menu)
        tb_right.addWidget(self._skin_btn)
        self._refresh_titlebar_icons()

        min_btn = QPushButton("—")
        min_btn.setObjectName("TitleBarBtn")
        min_btn.setFixedSize(36, 28)
        min_btn.setCursor(Qt.PointingHandCursor)
        min_btn.setToolTip("最小化")
        min_btn.clicked.connect(self.showMinimized)
        tb_right.addWidget(min_btn)

        self._max_btn = QPushButton("□")
        self._max_btn.setObjectName("TitleBarBtn")
        self._max_btn.setFixedSize(36, 28)
        self._max_btn.setCursor(Qt.PointingHandCursor)
        self._max_btn.setToolTip("最大化 / 还原")
        self._max_btn.clicked.connect(self._toggle_maximize)
        tb_right.addWidget(self._max_btn)

        close_btn = QPushButton("×")
        close_btn.setObjectName("TitleBarCloseBtn")
        close_btn.setFixedSize(36, 28)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setToolTip("关闭")
        close_btn.clicked.connect(self.close)
        tb_right.addWidget(close_btn)
        tb.addLayout(tb_right)
        root_v.addWidget(title_bar)

        content = QWidget()
        outer = QHBoxLayout(content)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        root_v.addWidget(content, 1)

        # ---- 左侧导航（macOS 侧栏 + Squircle 应用图标 + 胶囊菜单） ----
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(214)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(14, 24, 14, 16)
        sv.setSpacing(4)

        logo = QLabel()
        logo.setObjectName("LogoAvatar")
        logo.setFixedSize(88, 88)
        logo.setAlignment(Qt.AlignCenter)
        pm = QPixmap(branding.logo_pixmap_path(cfg))
        if not pm.isNull():
            inner = pm.scaled(68, 68, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            canvas = QPixmap(88, 88)
            canvas.fill(Qt.transparent)
            cp = QPainter(canvas)
            cp.setRenderHint(QPainter.Antialiasing)
            cp.setRenderHint(QPainter.SmoothPixmapTransform)
            cp.drawPixmap((88 - inner.width()) // 2, (88 - inner.height()) // 2, inner)
            cp.end()
            logo.setPixmap(canvas)
        sv.addWidget(logo, alignment=Qt.AlignHCenter)
        sv.addSpacing(10)

        pn = QLabel("ComfyUI")
        pn.setObjectName("BrandTitle")
        pn.setAlignment(Qt.AlignHCenter)
        sv.addWidget(pn)
        cn = QLabel(f'{b.get("company_name", "")} AI 课程专用')
        cn.setObjectName("BrandSub")
        cn.setAlignment(Qt.AlignHCenter)
        sv.addWidget(cn)
        sv.addSpacing(18)

        self.nav_layout = QVBoxLayout()
        self.nav_layout.setSpacing(3)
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
        wl.setContentsMargins(26, 22, 26, 22)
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

    def _refresh_nav_icons(self) -> None:
        """主题切换后按新调色板重新生成侧栏导航图标。"""
        pal = branding.palette_for(branding.theme_key(self.config))
        for i, (key, _normal, _checked) in enumerate(self._nav_icons):
            if not key:
                continue
            w = self.nav_layout.itemAt(i).widget()
            if not isinstance(w, QPushButton):
                continue
            normal = branding.nav_icon(key, pal["nav_text"])
            checked = branding.nav_icon(key, pal["nav_checked_text"])
            self._nav_icons[i] = (key, normal, checked)
            w.setIcon(checked if w.isChecked() else normal)  # pyright: ignore[reportArgumentType]

    def _refresh_titlebar_icons(self) -> None:
        """主题切换后按新调色板重绘顶栏皮肤按钮图标并更新提示。"""
        key = branding.theme_key(self.config)
        pal = branding.palette_for(key)
        label = next((t["label"] for t in branding.THEMES if t["key"] == key), key)
        self._skin_btn.setIcon(branding.nav_icon("skins", pal["text"]))
        self._skin_btn.setToolTip(f"切换外观皮肤（当前：{label}）")

    def _open_skin_menu(self) -> None:
        cur = branding.theme_key(self.config)
        menu = QMenu(self)
        for theme in branding.THEMES:
            key = theme["key"]
            label = theme["label"]
            pal = branding.palette_for(key)
            text = f"✓ {label}" if key == cur else label
            act = menu.addAction(branding.swatch_icon(pal["primary"]), text)
            act.triggered.connect(lambda checked=False, k=key: branding.switch_theme(self, k))
        menu.exec(self._skin_btn.mapToGlobal(QPoint(0, self._skin_btn.height())))

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self._sync_max_btn()

    def _sync_max_btn(self) -> None:
        if hasattr(self, "_max_btn"):
            self._max_btn.setText("❐" if self.isMaximized() else "□")

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            self._sync_max_btn()

    def nativeEvent(self, eventType, message):  # noqa: N802
        """Windows 无边框窗口四边四角原生缩放（物理像素对比，免疫高 DPI）。"""
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                msg = wintypes.MSG.from_address(int(message))

                if msg.message == 0x0083 and msg.wParam:  # WM_NCCALCSIZE
                    class NCCALCSIZE_PARAMS(ctypes.Structure):
                        _fields_ = [("rgrc", wintypes.RECT * 3), ("lppos", ctypes.c_void_p)]

                    class MONITORINFO(ctypes.Structure):
                        _fields_ = [
                            ("cbSize", wintypes.DWORD),
                            ("rcMonitor", wintypes.RECT),
                            ("rcWork", wintypes.RECT),
                            ("dwFlags", wintypes.DWORD),
                        ]

                    u32 = ctypes.windll.user32
                    u32.IsZoomed.argtypes = [wintypes.HWND]
                    u32.IsZoomed.restype = wintypes.BOOL
                    u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
                    u32.MonitorFromWindow.restype = wintypes.HMONITOR
                    u32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
                    u32.GetMonitorInfoW.restype = wintypes.BOOL
                    if u32.IsZoomed(msg.hWnd):
                        mi = MONITORINFO()
                        mi.cbSize = ctypes.sizeof(MONITORINFO)
                        hmon = u32.MonitorFromWindow(msg.hWnd, 2)  # MONITOR_DEFAULTTONEAREST
                        if hmon and u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                            params = ctypes.cast(
                                msg.lParam, ctypes.POINTER(NCCALCSIZE_PARAMS)
                            ).contents
                            params.rgrc[0] = mi.rcWork
                    return True, 0

                if (msg.message == 0x0084  # WM_NCHITTEST
                        and not self.isMaximized() and not self.isFullScreen()):
                    x = ctypes.c_short(msg.lParam & 0xFFFF).value
                    y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                    rect = wintypes.RECT()
                    u32 = ctypes.windll.user32
                    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
                    u32.GetWindowRect.restype = wintypes.BOOL
                    u32.GetWindowRect(msg.hWnd, ctypes.byref(rect))
                    border = max(6, int(round(8 * self.devicePixelRatioF())))
                    left = x < rect.left + border
                    right = x >= rect.right - border
                    top = y < rect.top + border
                    bottom = y >= rect.bottom - border
                    if top and left:
                        return True, 13   # HTTOPLEFT
                    if top and right:
                        return True, 14   # HTTOPRIGHT
                    if bottom and left:
                        return True, 16   # HTBOTTOMLEFT
                    if bottom and right:
                        return True, 17   # HTBOTTOMRIGHT
                    if left:
                        return True, 10   # HTLEFT
                    if right:
                        return True, 11   # HTRIGHT
                    if top:
                        return True, 12   # HTTOP
                    if bottom:
                        return True, 15   # HTBOTTOM
            except Exception:  # noqa: BLE001
                pass
        return super().nativeEvent(eventType, message)

    def notify_root_changed(self) -> None:
        """整合包路径变更后通知所有页面刷新，单页异常不影响其他页面。"""
        for pg in getattr(self, "pages", []) or []:
            panel = pg.get("panel") if isinstance(pg, dict) else None
            if panel is None:
                continue
            fn = getattr(panel, "_on_root_changed", None)
            if callable(fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass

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
        if sys.platform == "win32" and not self._win_frame_inited:
            self._win_frame_inited = True
            try:
                import ctypes
                from ctypes import wintypes

                u32 = ctypes.windll.user32
                u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
                u32.GetWindowLongW.restype = ctypes.c_long
                u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
                u32.SetWindowLongW.restype = ctypes.c_long
                u32.SetWindowPos.argtypes = [
                    wintypes.HWND, wintypes.HWND,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_uint,
                ]
                u32.SetWindowPos.restype = wintypes.BOOL
                hwnd = wintypes.HWND(int(self.winId()))
                style = u32.GetWindowLongW(hwnd, -16)  # GWL_STYLE
                # WS_THICKFRAME 让系统接受四边四角缩放，不加 WS_CAPTION 避免出现原生白标题栏
                style |= 0x00040000 | 0x00010000 | 0x00020000
                u32.SetWindowLongW(hwnd, -16, style)
                u32.SetWindowPos(
                    hwnd, None, 0, 0, 0, 0,
                    0x0027,  # SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER
                )
            except Exception:  # noqa: BLE001
                pass
        branding.apply_titlebar(self, self.config)

    def closeEvent(self, event) -> None:  # noqa: N802
        if not getattr(self, "_skip_save_on_close", False):
            self._save_geometry()
        try:
            self.proc.shutdown()
        except Exception:
            pass
        super().closeEvent(event)
