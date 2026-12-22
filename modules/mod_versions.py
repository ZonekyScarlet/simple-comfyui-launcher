"""版本切换（P4 实现）。"""
from PySide6.QtWidgets import QLabel

TITLE = "版本切换"
ORDER = 4


def register(app, panel) -> None:
    t = QLabel("版本切换")
    t.setObjectName("PageTitle")
    panel.layout().addWidget(t)
    m = QLabel("将在后续阶段实现：ComfyUI 内核版本列表、更新与切换。")
    m.setObjectName("PageSub")
    panel.layout().addWidget(m)
    panel.layout().addStretch(1)
