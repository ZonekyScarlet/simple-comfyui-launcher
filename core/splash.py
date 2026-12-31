"""Apple 风格动画启动画面：同时支持 PyInstaller bootloader 动画 RPC 与源码运行期 60fps Qt 动画启动窗。"""
from __future__ import annotations

import atexit
import math
import os
import socket
import time

_sock: socket.socket | None = None
_checked = False
_qt_splash = None


def has_bootloader_splash() -> bool:
    """是否正运行在带 PyInstaller 启动画面的打包 exe 中。"""
    try:
        return int(os.environ.get("_PYI_SPLASH_IPC", "0") or "0") > 0
    except ValueError:
        return False


def _connect() -> socket.socket | None:
    global _sock, _checked
    if _checked:
        return _sock
    _checked = True
    try:
        port = int(os.environ.get("_PYI_SPLASH_IPC", "0") or "0")
    except ValueError:
        port = 0
    if port <= 0:
        return None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.5)
        s.connect(("127.0.0.1", port))
        _sock = s
    except OSError:
        _sock = None
    return _sock


def _send(cmd: str) -> None:
    s = _connect()
    if s is None:
        return
    try:
        s.sendall((cmd + "\r").encode("utf-8"))
    except OSError:
        pass


def set_progress(pct: float, text: str | None = None) -> None:
    """更新启动画面进度条（0~100）及可选状态文案。"""
    try:
        v = max(0.0, min(100.0, float(pct)))
    except (TypeError, ValueError):
        return
    _send(f"set_progress({v:.0f})")
    if text is not None:
        set_text(text)
    if _qt_splash is not None:
        try:
            _qt_splash.set_progress(v, text)
        except Exception:  # noqa: BLE001
            pass


def set_text(text: str) -> None:
    """更新启动画面底部状态提示文字。"""
    safe = str(text or "").replace("(", "（").replace(")", "）").replace("\r", "").replace("\n", " ")
    _send(f"set_text({safe})")
    if _qt_splash is not None:
        try:
            _qt_splash.set_text(safe)
        except Exception:  # noqa: BLE001
            pass


def close(fade: bool = False) -> None:
    """关闭 PyInstaller 启动画面（fade=True 时触发平滑淡出；CLI 模式走即时退出）。"""
    global _sock, _qt_splash
    if _qt_splash is not None:
        try:
            _qt_splash.close()
        except Exception:  # noqa: BLE001
            pass
        _qt_splash = None
    s = _connect()
    if s is None:
        return
    try:
        if fade:
            s.sendall(b"fade_close()\r")
            s.close()
        else:
            s.sendall(b"\x04")
            s.close()
    except OSError:
        pass
    _sock = None


def show_qt_splash(cfg: dict, force: bool = False):
    """源码运行（无 bootloader splash）时显示 60fps Apple 风格动画启动窗口。"""
    global _qt_splash
    if has_bootloader_splash() and not force:
        return None
    try:
        cls = _ensure_qt_splash_class()
        _qt_splash = cls(cfg)
        _qt_splash.show()
        return _qt_splash
    except Exception:  # noqa: BLE001
        _qt_splash = None
        return None


def finish_into(win, min_show_ms: int = 520) -> None:
    """平滑收尾启动画面并淡入主窗口。"""
    global _qt_splash
    if _qt_splash is not None:
        sp = _qt_splash
        _qt_splash = None
        sp.finish_into(win, min_show_ms=min_show_ms)
        return
    # 打包 exe 模式：bootloader splash 平滑淡出，主窗口随之平滑淡入
    set_progress(100, "准备就绪")
    win.setWindowOpacity(0.0)
    win.show()
    close(fade=True)
    _fade_in_window(win)


def _fade_in_window(win, duration_ms: int = 180) -> None:
    """给主窗口加一层轻柔淡入，衔接启动画面不生硬。"""
    from PySide6.QtCore import QTimer

    start = time.monotonic()
    dur = max(0.06, duration_ms / 1000.0)
    timer = QTimer(win)

    def _step() -> None:
        t = min(1.0, (time.monotonic() - start) / dur)
        eased = 1.0 - (1.0 - t) ** 3
        try:
            win.setWindowOpacity(eased)
        except Exception:  # noqa: BLE001
            timer.stop()
            return
        if t >= 1.0:
            timer.stop()
            win.setWindowOpacity(1.0)

    timer.timeout.connect(_step)
    timer.start(16)
    win._fade_in_timer = timer


def _make_qt_splash_class():
    """延迟导入 PySide6，确保 CLI 与早期 bootloader 阶段零 Qt 导入开销。"""
    from PySide6.QtCore import QRectF, Qt, QTimer
    from PySide6.QtGui import (
        QColor,
        QCursor,
        QFont,
        QGuiApplication,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QPixmap,
        QRadialGradient,
    )
    from PySide6.QtWidgets import QWidget

    from core import branding

    class AppleSplashWindow(QWidget):
        """60fps Apple 风格动画启动窗口（跟随当前深色/浅色/环保色主题）。"""

        def __init__(self, cfg: dict):
            super().__init__(
                None,
                Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.SplashScreen,
            )
            self.setAttribute(Qt.WA_TranslucentBackground, True)
            self.cfg = cfg
            self.theme = branding.theme_key(cfg)
            self.pal = branding.palette_for(self.theme)
            self._pad = 22
            self._card_w = 460
            self._card_h = 272
            self.resize(self._card_w + self._pad * 2, self._card_h + self._pad * 2)

            b = (cfg or {}).get("branding", {}) or {}
            self._title = str(b.get("product_name", "ComfyUI 启动器") or "ComfyUI 启动器")
            company = str(b.get("company_name", "") or "")
            self._sub = f"{company} AI 课程专用" if company else "AI 课程专用"
            self._status = str(b.get("splash_text", "正在启动工作环境…") or "正在启动工作环境…")

            pm = QPixmap(branding.logo_pixmap_path(cfg))
            self._logo = (
                pm.scaled(58, 58, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                if not pm.isNull()
                else QPixmap()
            )

            self._start_ts = time.monotonic()
            self._target = 12.0
            self._current = 0.0
            self._closing = False
            self._close_start = 0.0
            self._target_win = None
            self._min_show_sec = 0.52

            self._center_on_active_screen()
            self.setWindowOpacity(0.0)

            self._timer = QTimer(self)
            self._timer.timeout.connect(self._on_tick)
            self._timer.start(16)

        def _center_on_active_screen(self) -> None:
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            if screen is None:
                return
            geo = screen.availableGeometry()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + (geo.height() - self.height()) // 2
            self.move(x, y)

        def set_progress(self, pct: float, text: str | None = None) -> None:
            v = max(0.0, min(100.0, float(pct)))
            if v > self._target:
                self._target = v
            if text is not None:
                self._status = str(text)
            self.update()

        def set_text(self, text: str) -> None:
            self._status = str(text)
            self.update()

        def finish_into(self, win, min_show_ms: int = 520) -> None:
            self._target = 100.0
            self._status = "准备就绪"
            self._target_win = win
            self._min_show_sec = max(0.15, min_show_ms / 1000.0)

        def _on_tick(self) -> None:
            now = time.monotonic()
            elapsed = now - self._start_ts

            # 1. 柔和淡入
            if not self._closing:
                fade_in = min(1.0, elapsed / 0.20)
                eased_in = 1.0 - (1.0 - fade_in) ** 3
                self.setWindowOpacity(eased_in)

            # 2. 进度条平滑插值
            rate = 0.22 if self._target_win is not None else 0.14
            self._current += (self._target - self._current) * rate
            if abs(self._target - self._current) < 0.35:
                self._current = self._target

            # 3. 到达终点并满足最短动画展示时间后，淡出启动窗并淡入主窗
            if self._target_win is not None and not self._closing:
                if self._current >= 98.5 and elapsed >= self._min_show_sec:
                    self._current = 100.0
                    self._closing = True
                    self._close_start = now
                    win = self._target_win
                    win.setWindowOpacity(0.0)
                    win.show()
                    _fade_in_window(win, duration_ms=190)

            if self._closing:
                ft = min(1.0, (now - self._close_start) / 0.20)
                self.setWindowOpacity(max(0.0, 1.0 - ft * ft))
                if ft >= 1.0:
                    self._timer.stop()
                    self.close()
                    self.deleteLater()
                    return

            self.update()

        def paintEvent(self, event) -> None:  # noqa: N802
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.setRenderHint(QPainter.TextAntialiasing)

            now = time.monotonic() - self._start_ts
            pad = float(self._pad)
            cw, ch = float(self._card_w), float(self._card_h)
            rad = 20.0
            card = QRectF(pad, pad, cw, ch)
            is_dark = self.theme == "dark"

            # 1. 多层柔和 macOS 阴影
            for step in range(5, 0, -1):
                alpha = 18 - step * 3 if is_dark else 13 - step * 2
                sh = card.adjusted(-step * 2.2, -step * 1.4 + 4.0, step * 2.2, step * 2.8 + 4.0)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0, max(2, alpha)))
                p.drawRoundedRect(sh, rad + step * 1.5, rad + step * 1.5)

            # 2. 圆角卡片主体 + 呼吸氛围光晕
            clip = QPainterPath()
            clip.addRoundedRect(card, rad, rad)
            p.save()
            p.setClipPath(clip)

            bg_grad = QLinearGradient(card.left(), card.top(), card.left(), card.bottom())
            if is_dark:
                bg_grad.setColorAt(0.0, QColor("#242428"))
                bg_grad.setColorAt(1.0, QColor("#18181b"))
            elif self.theme == "company":
                bg_grad.setColorAt(0.0, QColor("#ffffff"))
                bg_grad.setColorAt(1.0, QColor("#eff8f2"))
            else:
                bg_grad.setColorAt(0.0, QColor("#ffffff"))
                bg_grad.setColorAt(1.0, QColor("#f3f4f8"))
            p.fillRect(card, bg_grad)

            # 动态呼吸光晕（随时间缓慢脉动）
            pulse = 0.5 + 0.5 * math.sin(now * 2.6)
            pri = QColor(self.pal["primary"])
            glow_r = 128.0 + 26.0 * pulse
            aura = QRadialGradient(card.center().x(), card.top() + 86.0, glow_r)
            peak_a = int((46 + 22 * pulse) if is_dark else (32 + 16 * pulse))
            aura.setColorAt(0.0, QColor(pri.red(), pri.green(), pri.blue(), peak_a))
            aura.setColorAt(0.55, QColor(pri.red(), pri.green(), pri.blue(), peak_a // 3))
            aura.setColorAt(1.0, QColor(pri.red(), pri.green(), pri.blue(), 0))
            p.fillRect(card, aura)

            # 3. Apple Squircle 应用图标（入场微弹缩放 + 顶部柔和反光边）
            enter_t = min(1.0, now / 0.28)
            scale = 0.90 + 0.10 * (1.0 - (1.0 - enter_t) ** 3)
            icon_sz = 74.0 * scale
            ix = card.center().x() - icon_sz / 2.0
            iy = card.top() + 42.0 + (74.0 - icon_sz) / 2.0
            icon_rect = QRectF(ix, iy, icon_sz, icon_sz)
            icon_path = QPainterPath()
            icon_path.addRoundedRect(icon_rect, 18.0 * scale, 18.0 * scale)

            c_top = QColor(self.pal["primary"]).lighter(114)
            c_bot = QColor(self.pal["primary"]).darker(110)
            ig = QLinearGradient(ix, iy, ix, iy + icon_sz)
            ig.setColorAt(0.0, c_top)
            ig.setColorAt(1.0, c_bot)
            p.fillPath(icon_path, ig)
            p.setPen(QPen(QColor(255, 255, 255, 70), 1.0))
            p.drawPath(icon_path)

            if not self._logo.isNull():
                lw, lh = self._logo.width(), self._logo.height()
                p.drawPixmap(int(round(card.center().x() - lw / 2.0)), int(round(iy + (icon_sz - lh) / 2.0)), self._logo)

            # 4. 标题、副标题与动态阶段提示
            tf = QFont("Microsoft YaHei UI", 16)
            tf.setBold(True)
            p.setFont(tf)
            p.setPen(QColor(self.pal["text"]))
            p.drawText(QRectF(card.left(), card.top() + 128.0, cw, 32.0), Qt.AlignCenter, self._title)

            sf = QFont("Microsoft YaHei UI", 9)
            p.setFont(sf)
            p.setPen(QColor(self.pal["muted"]))
            p.drawText(QRectF(card.left(), card.top() + 160.0, cw, 20.0), Qt.AlignCenter, self._sub)

            p.drawText(QRectF(card.left(), card.top() + 190.0, cw, 20.0), Qt.AlignCenter, self._status)

            # 5. 圆角胶囊进度条 + 流动扫光高光
            bar_w = 296.0
            bar_h = 6.0
            bx = card.center().x() - bar_w / 2.0
            by = card.top() + 220.0
            track = QRectF(bx, by, bar_w, bar_h)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(self.pal["bar_bg"]))
            p.drawRoundedRect(track, 3.0, 3.0)

            fill_w = bar_w * (max(0.0, min(100.0, self._current)) / 100.0)
            if fill_w > 1.5:
                fill_rect = QRectF(bx, by, max(bar_h, fill_w), bar_h)
                fill_clip = QPainterPath()
                fill_clip.addRoundedRect(fill_rect, 3.0, 3.0)
                p.save()
                p.setClipPath(fill_clip)
                p.fillRect(fill_rect, QColor(self.pal["primary"]))

                # 连续滑过的半透明白光 shimmer
                shimmer_x = bx + ((now * 240.0) % (bar_w + 90.0)) - 45.0
                sh_grad = QLinearGradient(shimmer_x - 36.0, by, shimmer_x + 36.0, by)
                sh_grad.setColorAt(0.0, QColor(255, 255, 255, 0))
                sh_grad.setColorAt(0.5, QColor(255, 255, 255, 135))
                sh_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.fillRect(QRectF(shimmer_x - 36.0, by, 72.0, bar_h), sh_grad)
                p.restore()

            # 6. 底部三颗呼吸加载点
            dot_y = card.top() + 244.0
            for i in range(3):
                phase = 0.5 + 0.5 * math.sin(now * 5.2 - i * 0.9)
                r = 2.2 + 1.0 * phase
                cx = card.center().x() + (i - 1) * 12.0
                dot_c = QColor(pri.red(), pri.green(), pri.blue(), int(70 + 185 * phase))
                p.setBrush(dot_c)
                p.drawEllipse(QRectF(cx - r, dot_y - r, r * 2.0, r * 2.0))

            p.restore()

            # 卡片 1px 苹果发丝边框
            p.setPen(QPen(QColor(self.pal["card_border"]), 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)
            p.end()

    return AppleSplashWindow


_AppleSplashWindow = None


def _ensure_qt_splash_class():
    global _AppleSplashWindow
    if _AppleSplashWindow is None:
        _AppleSplashWindow = _make_qt_splash_class()
    return _AppleSplashWindow


atexit.register(close)
