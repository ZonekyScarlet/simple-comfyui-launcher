"""高级设置（P3 实现）。"""
from PySide6.QtWidgets import QLabel

TITLE = "高级设置"
ORDER = 6


def register(app, panel) -> None:
    t = QLabel("高级设置")
    t.setObjectName("PageTitle")
    panel.layout().addWidget(t)
    m = QLabel("将在后续阶段实现：启动选项预设（默认 / 保守留余量 / 兼容模式）、GPU 选择、采样预览、整合包路径记忆、恢复默认；不常用参数收在折叠区。")
    m.setObjectName("PageSub")
    m.setWordWrap(True)
    panel.layout().addWidget(m)
    panel.layout().addStretch(1)
