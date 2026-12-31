"""程序入口。"""
from __future__ import annotations

import ctypes
import sys
import threading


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


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0].lower() in ("start", "stop", "status", "--daemon", "cli"):
        try:
            from core import splash

            splash.close()
        except Exception:
            pass
        from core import cli
        return cli.run(args)

    if sys.platform == "win32" and not args:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Xsteach.ComfyUILauncher")
        except Exception:
            pass

    from core import splash
    from core.config import load_config

    cfg = load_config()
    _cleanup_update_bak()
    splash.set_progress(12, "正在读取配置…")

    # 加载启动画面期间就后台检查更新，不阻塞主窗口创建
    update_holder: dict = {}

    def _check_update_early() -> None:
        res = None
        try:
            if (cfg.get("update", {}) or {}).get("check_on_start", True):
                import version
                from core import updater

                res = updater.check_update(cfg, version.__version__)
        except Exception:
            pass
        update_holder["res"] = res

    threading.Thread(target=_check_update_early, daemon=True).start()

    from PySide6.QtWidgets import QApplication

    from core import branding
    from core.app import MainWindow

    splash.set_progress(35, "正在初始化图形界面…")
    app = QApplication(sys.argv)
    app.setApplicationName(cfg.get("branding", {}).get("product_name", "ComfyUI 启动器"))
    icon = branding.app_icon(cfg)
    if not icon.isNull():
        app.setWindowIcon(icon)

    # 源码运行（无 PyInstaller 启动画面）时显示 60fps Apple 动画启动窗
    qt_sp = splash.show_qt_splash(cfg)
    if qt_sp is not None:
        splash.set_progress(40, "正在应用外观主题…")
        app.processEvents()

    branding.apply_theme(app, cfg)
    splash.set_progress(65, "正在加载功能模块…")
    if qt_sp is not None:
        app.processEvents()

    win = MainWindow(cfg)
    splash.set_progress(92, "正在准备主工作区…")
    if qt_sp is not None:
        app.processEvents()
    app.aboutToQuit.connect(win.proc.shutdown)
    splash.finish_into(win)

    from PySide6.QtCore import QTimer

    # 启动瞬间若旧 .bak 被杀软临时锁住，5 秒后再试一次
    QTimer.singleShot(5000, _cleanup_update_bak)

    def _show_update(res) -> None:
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

    def _poll_update_result() -> None:
        """主窗口出来后再弹出更新窗口（启动画面期间已完成的检查结果）。"""
        if "res" in update_holder:
            res = update_holder.pop("res")
            if res:
                _show_update(res)
            return
        QTimer.singleShot(200, _poll_update_result)

    QTimer.singleShot(300, _poll_update_result)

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
