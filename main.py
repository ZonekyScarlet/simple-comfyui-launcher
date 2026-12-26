"""程序入口。"""
from __future__ import annotations

import ctypes
import sys


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0].lower() in ("start", "stop", "status", "--daemon", "cli"):
        from core import cli
        return cli.run(args)

    if sys.platform == "win32" and not args:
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
    app.aboutToQuit.connect(win.proc.shutdown)
    win.show()
    # 首次打开的三步环境体检；向导完成后会把 defaults.wizard.done 写回配置
    if not (cfg.get("defaults", {}).get("wizard", {}) or {}).get("done", False):
        from PySide6.QtCore import QTimer

        def _first_wizard():
            try:
                from core.wizard import show_wizard
                show_wizard(win)
            except Exception:
                pass

        QTimer.singleShot(500, _first_wizard)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
