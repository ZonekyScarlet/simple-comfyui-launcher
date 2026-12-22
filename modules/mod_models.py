"""模型管理（P4 实现）。"""
from PySide6.QtWidgets import QLabel

TITLE = "模型管理"
ORDER = 3


def register(app, panel) -> None:
    t = QLabel("模型管理")
    t.setObjectName("PageTitle")
    panel.layout().addWidget(t)
    m = QLabel("将在后续阶段实现：模型列表、打开目录、添加已有模型、内置下载。")
    m.setObjectName("PageSub")
    panel.layout().addWidget(m)
    panel.layout().addStretch(1)
