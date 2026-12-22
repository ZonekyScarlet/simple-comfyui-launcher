"""程序入口。"""
from __future__ import annotations

import ctypes
import sys


def main() -> int:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Xsteach.ComfyUILauncher")
        except Exception:
            pass

    from PySide6.QtWidgets import QApplication

    from core import branding
    from core.app import MainWindow
    from core.config import load_config

    cfg = load_config()
    app = QApplication(sys.argv)
    app.setApplicationName(cfg.get("branding", {}).get("product_name", "ComfyUI 启动器"))
    icon = branding.app_icon(cfg)
    if not icon.isNull():
        app.setWindowIcon(icon)
    branding.apply_theme(app, cfg)

    win = MainWindow(cfg)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
