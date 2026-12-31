"""生成 Apple 风格的启动画面底图 assets/splash.png（供 PyInstaller bootloader 阶段使用）。"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)

ROOT = Path(__file__).resolve().parent.parent


def generate_splash(out_path: Path | None = None) -> Path:
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    _ = app

    w, h = 480, 280
    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(QColor("#1c1c1e"))

    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.setRenderHint(QPainter.TextAntialiasing)

    # 1. 深邃 macOS 石墨灰背景 + 顶部柔和环境光晕
    bg_grad = QLinearGradient(0, 0, 0, h)
    bg_grad.setColorAt(0.0, QColor("#222226"))
    bg_grad.setColorAt(1.0, QColor("#18181b"))
    p.fillRect(0, 0, w, h, bg_grad)

    aura = QRadialGradient(w * 0.5, 92, 170)
    aura.setColorAt(0.0, QColor(10, 132, 255, 42))
    aura.setColorAt(0.55, QColor(10, 132, 255, 12))
    aura.setColorAt(1.0, QColor(10, 132, 255, 0))
    p.fillRect(0, 0, w, h, aura)

    # 极细 1px 苹果发丝外框
    p.setPen(QPen(QColor("#38383d"), 1.0))
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0))

    # 2. Apple App Icon Squircle（#0A84FF 渐变圆角方标 + 白色品牌 Logo）
    icon_size = 76
    ix = (w - icon_size) / 2.0
    iy = 44.0
    icon_rect = QRectF(ix, iy, icon_size, icon_size)
    icon_path = QPainterPath()
    icon_path.addRoundedRect(icon_rect, 19.0, 19.0)

    icon_grad = QLinearGradient(ix, iy, ix, iy + icon_size)
    icon_grad.setColorAt(0.0, QColor("#2494ff"))
    icon_grad.setColorAt(1.0, QColor("#0070e0"))
    p.fillPath(icon_path, icon_grad)

    # 顶部高光细描边，模拟 macOS 图标立体质感
    p.setPen(QPen(QColor(255, 255, 255, 48), 1.0))
    p.drawPath(icon_path)

    logo_path = ROOT / "assets" / "logo.png"
    if logo_path.exists():
        pm = QPixmap(str(logo_path))
        if not pm.isNull():
            scaled = pm.scaled(58, 58, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            lx = ix + (icon_size - scaled.width()) / 2.0
            ly = iy + (icon_size - scaled.height()) / 2.0
            p.drawPixmap(int(round(lx)), int(round(ly)), scaled)

    # 3. Apple 风格标题与副标题
    title_font = QFont("Microsoft YaHei UI", 16)
    title_font.setBold(True)
    p.setFont(title_font)
    p.setPen(QColor("#f5f5f7"))
    p.drawText(QRectF(0, 134, w, 34), Qt.AlignCenter, "ComfyUI 启动器")

    sub_font = QFont("Microsoft YaHei UI", 9)
    p.setFont(sub_font)
    p.setPen(QColor("#8e8e93"))
    p.drawText(QRectF(0, 168, w, 22), Qt.AlignCenter, "邢帅教育 AI 课程专用")

    # 4. 进度条圆角胶囊底槽（x=90..390, y=226..232, 宽 300 高 6）
    track = QRectF(90.0, 226.0, 300.0, 6.0)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#303036"))
    p.drawRoundedRect(track, 3.0, 3.0)

    p.end()

    target = out_path or (ROOT / "assets" / "splash.png")
    target.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(target))
    return target


if __name__ == "__main__":
    p = generate_splash()
    print(f"Generated: {p}")
