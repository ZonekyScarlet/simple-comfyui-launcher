"""程序入口。"""
from __future__ import annotations

import ctypes
import sys


def _cleanup_update_bak() -> None:
    """清理自更新残留的「*.exe.bak」（上次删除时被杀软扫描锁定等原因留下）。

    旧版本 exe 改名后的 .bak 名字带版本号（如 启动器-1.0.0.exe.bak），
    所以不能只删「当前 exe 名 + .bak」，要扫同目录所有 .exe.bak。
    被杀软短暂锁定时，由界面启动后的 QTimer 再调用一次（见 main()）。
    """
    try:
        if not getattr(sys, "frozen", False):
            return
        from pathlib import Path

        exe_dir = Path(sys.executable).parent
        for bak in exe_dir.glob("*.exe.bak"):
            try:
                if bak.is_file():
                    bak.unlink()
            except OSError:
                pass
    except Exception:
        pass


def _close_splash() -> None:
    """关闭 PyInstaller 启动画面（源码运行时无 pyi_splash，静默跳过）。"""
    try:
        import pyi_splash

        pyi_splash.update_text("即将完成…")
        pyi_splash.close()
    except Exception:
        pass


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
    _cleanup_update_bak()
    app = QApplication(sys.argv)
    app.setApplicationName(cfg.get("branding", {}).get("product_name", "ComfyUI 启动器"))
    icon = branding.app_icon(cfg)
    if not icon.isNull():
        app.setWindowIcon(icon)
    branding.apply_theme(app, cfg)

    win = MainWindow(cfg)
    app.aboutToQuit.connect(win.proc.shutdown)
    win.show()
    _close_splash()

    from PySide6.QtCore import QTimer

    # 启动瞬间若旧 .bak 被杀软临时锁住，5 秒后再试一次
    QTimer.singleShot(5000, _cleanup_update_bak)

    def _auto_check_update() -> None:
        """启动时异步检查更新：发现新版本才非模态弹出窗口，失败静默。"""
        try:
            if not (cfg.get("update", {}) or {}).get("check_on_start", True):
                return
            import version
            from core import updater
            from core.bg import Bg

            bg = Bg(win)
            bg.run(
                lambda: updater.check_update(cfg, version.__version__),
                lambda res: _show_update(win, res),
                lambda _e: None,
            )
        except Exception:
            pass

    def _show_update(win, res) -> None:
        try:
            if not isinstance(res, dict) or not res.get("available"):
                return
            from core.update_dialog import UpdateDialog

            dlg = UpdateDialog(win, win.config)
            dlg.preset_result(res)
            dlg.setModal(False)
            dlg.show()
            win._auto_update_dialog = dlg  # 保住引用防被回收
        except Exception:
            pass

    from PySide6.QtCore import QTimer

    QTimer.singleShot(3000, _auto_check_update)

    # 首次打开的三步环境体检；向导完成后会把 defaults.wizard.done 写回配置
    if not (cfg.get("defaults", {}).get("wizard", {}) or {}).get("done", False):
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
