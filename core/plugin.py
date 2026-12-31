"""模块加载器：扫描 config.modules 中启用的模块，调用 register(app, panel)。"""
from __future__ import annotations

import importlib
import sys
import traceback

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


def on_first_show(panel: QWidget, fn) -> None:
    """页面第一次真正显示时执行一次；用于把隐藏页的后台任务延后到切页时。"""
    fired = {"v": False}

    def run() -> None:
        if fired["v"]:
            return
        fired["v"] = True
        fn()

    if panel.isVisible():
        QTimer.singleShot(0, run)
        return

    class _FirstShowFilter(QObject):
        def eventFilter(self, obj, event):  # noqa: N802
            if event.type() == QEvent.Show:
                obj.removeEventFilter(self)
                QTimer.singleShot(0, run)
            return False

    flt = _FirstShowFilter(panel)
    panel._first_show_filter = flt
    panel.installEventFilter(flt)


def make_panel() -> QWidget:
    panel = QWidget()
    lay = QVBoxLayout(panel)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(14)
    return panel


def _error_panel(title: str, err: str) -> QWidget:
    panel = make_panel()
    lbl = QLabel(f"{title} 加载失败")
    lbl.setObjectName("H2")
    panel.layout().addWidget(lbl)
    msg = QLabel(err)
    msg.setObjectName("Muted")
    msg.setWordWrap(True)
    panel.layout().addWidget(msg)
    panel.layout().addStretch(1)
    return panel


_DISABLED_MODULES = {"mod_library", "mod_skins"}  # 暂时停用的页面模块，恢复时移出集合并把 config 开关改回 true


def load_modules(app) -> list[dict]:
    cfg_modules = app.config.get("modules", {})
    loaded: list[dict] = []
    for name, enabled in cfg_modules.items():
        if not enabled or name in _DISABLED_MODULES:
            continue
        title = name
        order = 99
        try:
            mod = importlib.import_module(f"modules.{name}")
            title = getattr(mod, "TITLE", name)
            order = getattr(mod, "ORDER", 99)
            panel = make_panel()
            mod.register(app, panel)
            loaded.append({"name": name, "title": title, "order": order, "panel": panel})
        except Exception as exc:
            # 旧 config 残留已删除模块的注册项：目标模块自身不存在则静默跳过
            target = f"modules.{name}"
            if isinstance(exc, ModuleNotFoundError) and (exc.name or "").startswith(target):
                print(f"[plugin] 模块 {target} 不存在，已跳过注册项 {name}", file=sys.stderr)
                continue
            err = traceback.format_exc()
            print(f"[plugin] {name} 加载失败:\n{err}", file=sys.stderr)
            loaded.append({
                "name": name, "title": title, "order": order,
                "panel": _error_panel(title, err), "error": True,
            })
    loaded.sort(key=lambda x: (x["name"] == "mod_advanced", x["order"]))
    return loaded
