"""模块加载器：扫描 config.modules 中启用的模块，调用 register(app, panel)。"""
from __future__ import annotations

import importlib
import sys
import traceback

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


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


def load_modules(app) -> list[dict]:
    cfg_modules = app.config.get("modules", {})
    loaded: list[dict] = []
    for name, enabled in cfg_modules.items():
        if not enabled:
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
    loaded.sort(key=lambda x: x["order"])
    return loaded
