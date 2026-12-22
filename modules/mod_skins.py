"""皮肤（P3 实现）。"""
from PySide6.QtWidgets import QLabel

TITLE = "皮肤"
ORDER = 5


def register(app, panel) -> None:
    t = QLabel("皮肤")
    t.setObjectName("PageTitle")
    panel.layout().addWidget(t)
    m = QLabel("将在后续阶段实现：深色 / 浅色 / 公司色主题切换。")
    m.setObjectName("PageSub")
    panel.layout().addWidget(m)
    panel.layout().addStretch(1)
