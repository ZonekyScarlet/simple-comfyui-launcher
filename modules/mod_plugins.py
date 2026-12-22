"""插件管理（P4 实现）。"""
from PySide6.QtWidgets import QLabel

TITLE = "插件管理"
ORDER = 2


def register(app, panel) -> None:
    t = QLabel("插件管理")
    t.setObjectName("PageTitle")
    panel.layout().addWidget(t)
    m = QLabel("将在后续阶段实现：扩展列表与更新状态、启用 / 禁用、搜索或 Git URL 安装、卸载。")
    m.setObjectName("PageSub")
    panel.layout().addWidget(m)
    panel.layout().addStretch(1)
