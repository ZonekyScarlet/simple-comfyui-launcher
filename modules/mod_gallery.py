"""图库：全部成图自动汇总，按提示词 / 模型 / LoRA / 排除词秒搜。"""
from __future__ import annotations

from collections import deque
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImageReader, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from core import branding, gallery_index, ui
from core.bg import Bg

TITLE = "图库"
ORDER = 10
_BATCH = 60
_CHUNK = 20
_FIELDS = [("全部", "all"), ("提示词", "prompt"), ("模型", "model"), ("LoRA", "lora"), ("排除词", "negative")]


class _GalleryPage:
    def __init__(self, app, panel):
        self.app = app
        self.panel = panel
        self.cfg = app.config
        self.pal = branding.palette_for(branding.theme_key(self.cfg))
        self.bg = Bg(panel)
        self.st: dict = {
            "offset": 0, "has_more": True, "loading": False, "scanning": False,
            "keyword": "", "field": "all", "queue": [], "shown": 0,
        }
        self.cache: dict[str, QIcon] = {}
        self.progress_lines: deque[str] = deque()
        self._build()
        self._poll = QTimer(panel)
        self._poll.timeout.connect(self._drain_progress)
        self._poll.start(150)
        self._reset()
        QTimer.singleShot(300, lambda: self.rescan(False))

    def _build(self) -> None:
        lay = self.panel.layout()
        pal = self.pal
        head = QHBoxLayout()
        head.setSpacing(10)
        hv = QVBoxLayout()
        hv.setSpacing(2)
        title = QLabel(TITLE)
        title.setObjectName("PageTitle")
        sub = QLabel("自动汇总输出目录的图片与视频，支持按提示词、模型、LoRA、排除词搜索")
        sub.setObjectName("PageSub")
        hv.addWidget(title)
        hv.addWidget(sub)
        head.addLayout(hv)
        head.addStretch(1)
        self.rescan_btn = QPushButton("重新扫描")
        self.rescan_btn.setCursor(Qt.PointingHandCursor)
        self.rescan_btn.setToolTip("重新读取输出目录并解析 PNG 中的 ComfyUI 元数据")
        head.addWidget(self.rescan_btn)
        lay.addLayout(head)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("输入关键词即时搜索，多个词用空格分隔")
        self.search.setClearButtonEnabled(True)
        self.field = QComboBox()
        for label, key in _FIELDS:
            self.field.addItem(label, key)
        bar.addWidget(self.search, 1)
        bar.addWidget(self.field)
        lay.addLayout(bar)

        self.list = QListWidget()
        self.list.setViewMode(QListWidget.IconMode)
        self.list.setFlow(QListWidget.LeftToRight)
        self.list.setWrapping(True)
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.setMovement(QListWidget.Static)
        self.list.setUniformItemSizes(True)
        self.list.setIconSize(QSize(150, 150))
        self.list.setGridSize(QSize(176, 190))
        self.list.setSpacing(8)
        self.list.setStyleSheet(
            f"QListWidget {{ background: {pal['input_bg']}; color: {pal['text']};"
            f" border: 1px solid {pal['card_border']}; border-radius: 8px; font-size: 12px; }}"
            f" QListWidget::item:selected {{ background: {pal['nav_checked_bg']}; color: {pal['primary']}; }}"
        )
        lay.addWidget(self.list, 1)

        self.status_lbl = ui.muted("就绪")
        lay.addWidget(self.status_lbl)

        self.debounce = QTimer(self.panel)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(180)
        self.debounce.timeout.connect(self._reset)
        self.rescan_btn.clicked.connect(lambda: self.rescan(True))
        self.search.textChanged.connect(lambda _: self.debounce.start())
        self.field.currentIndexChanged.connect(lambda _: self._reset())
        self.list.itemClicked.connect(self._open)
        self.list.verticalScrollBar().valueChanged.connect(self._on_scroll)

    # ---------------- 分批加载 ----------------
    def _reset(self) -> None:
        self.st["keyword"] = self.search.text().strip()
        self.st["field"] = str(self.field.currentData() or "all")
        self.st["offset"] = 0
        self.st["has_more"] = True
        self.st["queue"] = []
        self.st["shown"] = 0
        self.st["loading"] = False
        self.list.clear()
        total = gallery_index.count(self.cfg, self.st["keyword"], self.st["field"])
        self.status_lbl.setText(f"共 {total} 项 · 最近索引 {gallery_index.format_stamp(gallery_index.last_scan_stamp(self.cfg))}")
        self._load_more()

    def _load_more(self) -> None:
        if self.st["loading"] or not self.st["has_more"]:
            return
        self.st["loading"] = True
        rows = gallery_index.search(
            self.cfg, self.st["keyword"], self.st["field"], limit=_BATCH, offset=self.st["offset"],
        )
        if len(rows) < _BATCH:
            self.st["has_more"] = False
        self.st["offset"] += len(rows)
        self.st["queue"] = rows
        QTimer.singleShot(0, self._pump)

    def _pump(self) -> None:
        queue = self.st["queue"]
        if not queue:
            self.st["loading"] = False
            if not self.st["shown"]:
                self.status_lbl.setText("图库为空，点击「重新扫描」汇总输出目录的成图")
            return
        chunk = queue[:_CHUNK]
        self.st["queue"] = queue[_CHUNK:]
        for row in chunk:
            self._add_item(row)
        self.st["shown"] += len(chunk)
        self.status_lbl.setText(
            f"已显示 {self.st['shown']} 项 · 滚动到底加载更多 · 最近索引 "
            f"{gallery_index.format_stamp(gallery_index.last_scan_stamp(self.cfg))}"
        )
        if self.st["queue"]:
            QTimer.singleShot(0, self._pump)
        else:
            self.st["loading"] = False

    def _icon(self, row: dict) -> QIcon:
        path = str(row.get("path", "") or "")
        cached = self.cache.get(path)
        if cached is not None:
            return cached
        icon = QIcon()
        if row.get("kind") == "image":
            try:
                reader = QImageReader(path)
                size = reader.size()
                if size.isValid() and size.width() > 0 and size.height() > 0:
                    k = min(150 / size.width(), 150 / size.height())
                    reader.setScaledSize(QSize(max(1, int(size.width() * k)), max(1, int(size.height() * k))))
                    img = reader.read()
                    if not img.isNull():
                        icon = QIcon(QPixmap.fromImage(img))
            except Exception:  # noqa: BLE001
                icon = QIcon()
        if icon.isNull():
            pm = QPixmap(150, 150)
            pm.fill(QColor(self.pal["card_bg"]))
            painter = QPainter(pm)
            painter.setPen(QColor(self.pal["muted"]))
            painter.drawText(pm.rect(), Qt.AlignCenter, "视频" if row.get("kind") == "video" else "图片")
            painter.end()
            icon = QIcon(pm)
        if len(self.cache) > 400:
            self.cache.clear()
        self.cache[path] = icon
        return icon

    def _add_item(self, row: dict) -> None:
        path = str(row.get("path", "") or "")
        title = str(row.get("name", "") or Path(path).name)
        hint = str(row.get("prompt", "") or "")[:22]
        item = QListWidgetItem(self._icon(row), title + ("\n" + hint if hint else ""))
        item.setData(Qt.UserRole, path)
        tip = (
            f"{title}\n模型：{row.get('model', '') or '未知'}\nLoRA：{row.get('loras', '') or '无'}\n"
            f"提示词：{row.get('prompt', '') or '无'}\n排除词：{row.get('negative_prompt', '') or '无'}"
        )
        item.setToolTip(tip[:1200])
        item.setTextAlignment(Qt.AlignHCenter)
        self.list.addItem(item)

    def _on_scroll(self, value: int) -> None:
        bar = self.list.verticalScrollBar()
        if value >= bar.maximum() - 40:
            self._load_more()

    def _open(self, item: QListWidgetItem) -> None:
        path = str(item.data(Qt.UserRole) or "")
        if path and Path(path).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ---------------- 后台扫描 ----------------
    def rescan(self, force: bool) -> None:
        if self.st["scanning"]:
            return
        self.st["scanning"] = True
        self.rescan_btn.setEnabled(False)
        self.status_lbl.setText("正在扫描输出目录并建立索引…")
        self.bg.run(
            lambda: gallery_index.scan(self.cfg, force=force, progress=self.progress_lines.append),
            self._after_scan,
            self._on_error,
        )

    def _drain_progress(self) -> None:
        last = ""
        while self.progress_lines:
            try:
                last = self.progress_lines.popleft()
            except IndexError:
                break
        if last:
            self.status_lbl.setText(last)

    def _after_scan(self, res: dict) -> None:
        self.st["scanning"] = False
        self.rescan_btn.setEnabled(True)
        if not res.get("ok"):
            self.status_lbl.setText(f"扫描未完成：{res.get('error', '未知原因')}")
            return
        self.cache.clear()
        self._reset()
        self.status_lbl.setText(
            f"扫描完成：新增 {res.get('added', 0)}，更新 {res.get('updated', 0)}，"
            f"清理 {res.get('removed', 0)}，共 {res.get('total', 0)} 项"
        )

    def _on_error(self, err: str) -> None:
        self.st["scanning"] = False
        self.rescan_btn.setEnabled(True)
        self.status_lbl.setText(f"扫描失败：{err}")


def register(app, panel) -> None:
    panel._gallery_page = _GalleryPage(app, panel)  # 持有引用，避免定时器与后台桥接被回收
