"""图库：视图侧栏、双击大图详情窗、多选批量删除与右键图片管理、提示词搜索。"""
from __future__ import annotations

import ctypes
import os
import shutil
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import QPointF, QProcess, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QIcon,
    QImage,
    QImageReader,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from core import branding, config, gallery_index, plugin, ui
from core.bg import Bg

TITLE = "图库"
ORDER = 10
_BATCH = 60
_CHUNK = 20
_FIELDS = [("全部", "all"), ("提示词", "prompt"), ("模型", "model"), ("LoRA", "lora"), ("排除词", "negative")]
_KINDS = [("全部类型", "all"), ("图片", "image"), ("视频", "video")]
_VIEWS = [("全部输出", "all"), ("我的收藏", "favorite"), ("含工作流", "workflow")]


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint),
        ("pFrom", ctypes.c_wchar_p),
        ("pTo", ctypes.c_wchar_p),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", ctypes.c_int),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_wchar_p),
    ]


def move_paths_to_recycle_bin(paths: list[str]) -> list[str]:
    """批量移入 Windows 系统回收站，返回实际已从原位置移除的路径。"""
    todo = list(dict.fromkeys(str(Path(p)) for p in paths if Path(p).exists()))
    if not todo:
        return list(dict.fromkeys(paths))
    if os.name == "nt":
        try:
            op = _SHFILEOPSTRUCTW()
            op.wFunc = 3  # FO_DELETE
            op.pFrom = "\0".join(str(Path(p).resolve()) for p in todo) + "\0"
            op.fFlags = 0x0054  # FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO
            ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        except Exception:  # noqa: BLE001
            pass
    return [p for p in paths if not Path(p).exists()]


def move_to_recycle_bin(path: str) -> bool:
    """Windows 系统回收站（FO_DELETE + FOF_ALLOWUNDO），不进回收站则不视为成功。"""
    return bool(move_paths_to_recycle_bin([path]))


def _fmt_size(n: int) -> str:
    size = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _valid_stem(name: str) -> bool:
    return bool(name) and name == name.strip() and not any(c in name for c in '\\/:*?"<>|')


class _Canvas(QGraphicsView):
    def __init__(self):
        super().__init__()
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self._item = None

    def set_pixmap(self, pm: QPixmap) -> None:
        self._scene.clear()
        self._item = self._scene.addPixmap(pm) if not pm.isNull() else None
        self._scene.setSceneRect(self._scene.itemsBoundingRect())
        self.fit_image()

    def fit_image(self) -> None:
        if self._item is not None:
            self.resetTransform()
            self.fitInView(self._item, Qt.KeepAspectRatio)

    def wheelEvent(self, event) -> None:
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        self.scale(factor, factor)

    def mouseDoubleClickEvent(self, event) -> None:
        self.fit_image()
        event.accept()


class _DetailDialog(QDialog):
    """非模态大图次级窗口：←/→ 切换，滚轮缩放，F 收藏，Delete 回收站，Esc 关闭。"""

    def __init__(self, page: _GalleryPage, paths: list[str], index: int):
        super().__init__(page.panel)
        self.page = page
        self.cfg = page.cfg
        self.paths = list(paths)
        self.idx = max(0, min(index, len(self.paths) - 1)) if self.paths else 0
        self.row: dict = {}
        self.setWindowFlags(Qt.Window)
        self.setObjectName("ImageDetailDialog")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setModal(False)
        self.setStyleSheet(f"QDialog#ImageDetailDialog {{ background: {self.page.pal['bg']}; }}")
        self.resize(1180, 780)

        root = QHBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        left = QVBoxLayout()
        bar = QHBoxLayout()
        self.prev_btn = QPushButton("← 上一张")
        self.next_btn = QPushButton("下一张 →")
        self.counter_lbl = ui.muted("")
        fit_btn = QPushButton("适应窗口")
        ext_btn = QPushButton("外部打开")
        self.prev_btn.clicked.connect(lambda: self.step(-1))
        self.next_btn.clicked.connect(lambda: self.step(1))
        fit_btn.clicked.connect(lambda: self.canvas.fit_image())
        ext_btn.clicked.connect(self._open_external)
        bar.addWidget(self.prev_btn)
        bar.addWidget(self.next_btn)
        bar.addWidget(self.counter_lbl)
        bar.addStretch(1)
        bar.addWidget(fit_btn)
        bar.addWidget(ext_btn)
        left.addLayout(bar)
        self.canvas = _Canvas()
        self.canvas.setStyleSheet(f"background: {self.page.pal['input_bg']}; border: none;")
        left.addWidget(self.canvas, 1)
        root.addLayout(left, 1)

        panel_w = QWidget()
        panel_w.setObjectName("GalleryDetailSide")
        panel_w.setMinimumWidth(290)
        panel_w.setMaximumWidth(320)
        pv = QVBoxLayout(panel_w)
        pv.setContentsMargins(10, 10, 10, 10)
        pv.setSpacing(6)
        pal = self.page.pal
        panel_w.setStyleSheet(
            f"QWidget#GalleryDetailSide {{ background: {pal['card_bg']}; border-radius: 8px; }}"
            f"QLabel {{ color: {pal['text']}; background: transparent; }}"
            f"QLabel#Muted {{ color: {pal['muted']}; }}"
            f"QPlainTextEdit {{ background: {pal['input_bg']}; color: {pal.get('input_text', pal['text'])};"
            f" border: 1px solid {pal['card_border']}; border-radius: 6px; padding: 4px; }}"
        )
        self.name_lbl = ui.h2("")
        pv.addWidget(self.name_lbl)
        self.info_lbl = ui.muted("")
        pv.addWidget(self.info_lbl)
        fav_row = QHBoxLayout()
        self.fav_btn = QPushButton("☆ 收藏")
        self.fav_btn.clicked.connect(self._toggle_fav)
        tag_btn = QPushButton("管理标签…")
        tag_btn.clicked.connect(self._edit_tags)
        fav_row.addWidget(self.fav_btn)
        fav_row.addWidget(tag_btn)
        pv.addLayout(fav_row)
        self.tag_lbl = ui.muted("")
        pv.addWidget(self.tag_lbl)

        pv.addWidget(ui.muted("备注"))
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("输入备注，失焦后自动保存")
        self.note_edit.editingFinished.connect(self._save_note)
        pv.addWidget(self.note_edit)

        self.model_lbl = ui.muted("")
        pv.addWidget(self.model_lbl)
        pv.addWidget(ui.muted("正向提示词"))
        self.prompt_text = QPlainTextEdit()
        self.prompt_text.setReadOnly(True)
        self.prompt_text.setMaximumHeight(100)
        pv.addWidget(self.prompt_text)
        cp_btn = QPushButton("复制正向提示词")
        cp_btn.clicked.connect(lambda: self.page._copy_prompt(str(self.row.get("path", ""))))
        pv.addWidget(cp_btn)
        pv.addWidget(ui.muted("负向提示词"))
        self.neg_text = QPlainTextEdit()
        self.neg_text.setReadOnly(True)
        self.neg_text.setMaximumHeight(72)
        pv.addWidget(self.neg_text)

        cmp_grid = QGridLayout()
        cmp_grid.setSpacing(6)
        set_a_btn = QPushButton("设为对比 A")
        set_a_btn.clicked.connect(lambda: self._set_compare_a())
        self.cmp_btn = QPushButton("与对比 A 比对")
        self.cmp_btn.clicked.connect(self._compare_now)
        cmp_grid.addWidget(set_a_btn, 0, 0)
        cmp_grid.addWidget(self.cmp_btn, 0, 1)
        buttons = [
            ("移动到目录…", self._move),
            ("复制到目录…", lambda: self.page._copy_to(str(self.row.get("path", "")))),
            ("重命名…", self._rename),
            ("在文件夹中显示", lambda: self.page._show_in_folder(str(self.row.get("path", "")))),
            ("移至回收站", self._trash),
        ]
        for idx, (text, fn) in enumerate(buttons, start=2):
            b = QPushButton(text)
            b.clicked.connect(fn)
            cmp_grid.addWidget(b, idx // 2, idx % 2)
        pv.addLayout(cmp_grid)
        pv.addStretch(1)

        scroll = QScrollArea()
        scroll.setObjectName("GalleryDetailScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setStyleSheet(f"QScrollArea#GalleryDetailScroll {{ background: {pal['card_bg']}; border: none; }}")
        scroll.viewport().setStyleSheet(f"background: {pal['card_bg']};")
        scroll.setWidget(panel_w)
        root.addWidget(scroll)
        self._load()

    def _load(self) -> None:
        if not self.paths:
            self.close()
            return
        self.idx = max(0, min(self.idx, len(self.paths) - 1))
        path = self.paths[self.idx]
        self.row = gallery_index.get_item(self.cfg, path) or {
            "path": path, "name": Path(path).name, "kind": "image",
            "prompt": "", "negative_prompt": "", "model": "", "loras": "",
            "favorite": False, "note": "", "size": 0,
        }
        pm = QPixmap(path) if self.row.get("kind") != "video" else QPixmap()
        if self.row.get("kind") == "video" or pm.isNull():
            placeholder = QPixmap(960, 540)
            placeholder.fill(QColor(self.page.pal["card_bg"]))
            painter = QPainter(placeholder)
            painter.setPen(QColor(self.page.pal["muted"]))
            painter.drawText(placeholder.rect(), Qt.AlignCenter, "视频或无法解码的文件\n点击上方「外部打开」查看")
            painter.end()
            pm = placeholder
        self.canvas.set_pixmap(pm)

        p = Path(path)
        try:
            st = p.stat()
            mtime = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
            size_txt = _fmt_size(st.st_size)
        except OSError:
            mtime, size_txt = "-", "-"
        dims = f"{pm.width()} × {pm.height()}" if self.row.get("kind") != "video" else "视频"
        self.name_lbl.setText(str(self.row.get("name") or p.name))
        self.info_lbl.setText(f"{dims} · {size_txt}\n修改时间：{mtime}\n路径：{path}")
        fav = bool(self.row.get("favorite"))
        self.fav_btn.setText("★ 已收藏" if fav else "☆ 收藏")
        tags = gallery_index.tags_for(self.cfg, path)
        self.tag_lbl.setText("标签：" + ("、".join(tags) if tags else "无"))
        self.note_edit.blockSignals(True)
        self.note_edit.setText(str(self.row.get("note") or ""))
        self.note_edit.blockSignals(False)
        self.model_lbl.setText(f"模型：{self.row.get('model') or '未知'}\nLoRA：{self.row.get('loras') or '无'}")
        self.prompt_text.setPlainText(str(self.row.get("prompt") or ""))
        self.neg_text.setPlainText(str(self.row.get("negative_prompt") or ""))
        self.cmp_btn.setEnabled(bool(self.page.compare_a and self.page.compare_a != path))
        self.prev_btn.setEnabled(self.idx > 0)
        self.next_btn.setEnabled(self.idx + 1 < len(self.paths))
        self.counter_lbl.setText(f"{self.idx + 1} / {len(self.paths)}")
        self.setWindowTitle(f"图片详情 - {self.row.get('name') or p.name}")

    def step(self, delta: int) -> None:
        nxt = self.idx + delta
        if 0 <= nxt < len(self.paths):
            self.idx = nxt
            self._load()

    def _toggle_fav(self) -> None:
        path = str(self.row.get("path", ""))
        fav = not bool(self.row.get("favorite"))
        if self.page._set_fav(path, fav):
            self.row["favorite"] = fav
            self.fav_btn.setText("★ 已收藏" if fav else "☆ 收藏")

    def _edit_tags(self) -> None:
        path = str(self.row.get("path", ""))
        if self.page._manage_tags(path):
            self._load()

    def _save_note(self) -> None:
        path = str(self.row.get("path", ""))
        if path:
            gallery_index.set_note(self.cfg, path, self.note_edit.text())

    def _open_external(self) -> None:
        path = str(self.row.get("path", ""))
        if path and Path(path).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _set_compare_a(self) -> None:
        self.page.compare_a = str(self.row.get("path", ""))
        self._load()

    def _compare_now(self) -> None:
        path = str(self.row.get("path", ""))
        if self.page.compare_a and self.page.compare_a != path:
            self.page._show_compare(self.page.compare_a, path)

    def _move(self) -> None:
        path = str(self.row.get("path", ""))
        new_path = self.page._move(path)
        if new_path:
            self.paths[self.idx] = new_path
            self._load()

    def _rename(self) -> None:
        path = str(self.row.get("path", ""))
        new_path = self.page._rename(path)
        if new_path:
            self.paths[self.idx] = new_path
            self._load()

    def _trash(self) -> None:
        path = str(self.row.get("path", ""))
        if self.page._trash(path):
            self.paths = [p for p in self.paths if p != path]
            if not self.paths:
                self.close()
            else:
                self._load()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key_Escape:
            self.close()
            return
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QPlainTextEdit)):
            super().keyPressEvent(event)
            return
        if key == Qt.Key_Left:
            self.step(-1)
        elif key == Qt.Key_Right:
            self.step(1)
        elif key == Qt.Key_F:
            self._toggle_fav()
        elif key == Qt.Key_C:
            self.page._copy_prompt(str(self.row.get("path", "")))
        elif key == Qt.Key_Delete:
            self._trash()
        else:
            super().keyPressEvent(event)


class _WipeCanvas(QWidget):
    """叠加拉帘画布：B 铺底，A 裁左半，尺寸不同也按共同中轴对齐。"""

    def __init__(self, on_ratio=None, bg: str = "#0b0e12", accent: str = "#00b783"):
        super().__init__()
        self.pm_a = QPixmap()
        self.pm_b = QPixmap()
        self.ratio = 0.5
        self.zoom = 1.0
        self._on_ratio = on_ratio
        self._bg = QColor(bg)
        self._accent = QColor(accent)
        self.setCursor(Qt.SplitHCursor)
        self.lbl_a = self._badge("A")
        self.lbl_b = self._badge("B")

    def _badge(self, text: str) -> QLabel:
        lbl = QLabel(text, self)
        lbl.setStyleSheet("background: rgba(10, 14, 18, 190); color: #ffffff; padding: 4px 8px; border-radius: 4px;")
        return lbl

    def set_badges(self, text_a: str, text_b: str) -> None:
        self.lbl_a.setText(text_a)
        self.lbl_b.setText(text_b)
        self._place_badges()

    def _place_badges(self) -> None:
        for lbl in (self.lbl_a, self.lbl_b):
            lbl.adjustSize()
        self.lbl_a.move(12, 12)
        self.lbl_b.move(max(12, self.width() - self.lbl_b.width() - 12), 12)

    def set_images(self, pm_a: QPixmap, pm_b: QPixmap) -> None:
        self.pm_a = pm_a
        self.pm_b = pm_b
        self.zoom = 1.0
        self.update()

    def set_ratio(self, r: float, notify: bool = True) -> None:
        self.ratio = max(0.0, min(1.0, float(r)))
        if notify and self._on_ratio is not None:
            self._on_ratio(self.ratio)
        self.update()

    def _scale(self) -> float:
        mw = max(1, self.pm_a.width(), self.pm_b.width())
        mh = max(1, self.pm_a.height(), self.pm_b.height())
        return min(self.width() / mw, self.height() / mh) * self.zoom

    def target_rect(self, pm: QPixmap) -> QRectF:
        s = self._scale()
        w, h = pm.width() * s, pm.height() * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), self._bg)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        if not self.pm_b.isNull():
            r = self.target_rect(self.pm_b)
            p.drawPixmap(r, self.pm_b, QRectF(self.pm_b.rect()))
        div_x = self.ratio * self.width()
        if not self.pm_a.isNull():
            p.save()
            p.setClipRect(QRectF(0, 0, div_x, self.height()))
            r = self.target_rect(self.pm_a)
            p.drawPixmap(r, self.pm_a, QRectF(self.pm_a.rect()))
            p.restore()

        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(self._accent, 2))
        p.drawLine(QPointF(div_x, 0), QPointF(div_x, self.height()))
        cy = self.height() / 2
        p.setPen(Qt.NoPen)
        p.setBrush(self._accent)
        p.drawEllipse(QPointF(div_x, cy), 18, 18)
        p.setBrush(QColor("#ffffff"))
        p.drawPolygon(QPolygonF([QPointF(div_x - 10, cy), QPointF(div_x - 4, cy - 5), QPointF(div_x - 4, cy + 5)]))
        p.drawPolygon(QPolygonF([QPointF(div_x + 10, cy), QPointF(div_x + 4, cy - 5), QPointF(div_x + 4, cy + 5)]))

    def resizeEvent(self, event) -> None:
        self._place_badges()
        super().resizeEvent(event)

    def _drag_to(self, x: float) -> None:
        self.set_ratio(x / max(1, self.width()))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_to(event.position().x())
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.LeftButton:
            self._drag_to(event.position().x())

    def wheelEvent(self, event) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.zoom = max(0.2, min(8.0, self.zoom * factor))
        self.update()


class _CompareDialog(QDialog):
    """叠加拉帘对比窗：左右拖动分隔线或滑块对比 A/B。"""

    def __init__(self, parent, a: str, b: str, pal: dict):
        super().__init__(parent)
        self.a, self.b = a, b
        self.setWindowFlags(Qt.Window)
        self.setObjectName("CompareDialog")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setModal(False)
        self.resize(1280, 780)
        self.setWindowTitle("图片对比（左右滑动对比）")
        self.setStyleSheet(f"QDialog#CompareDialog {{ background: {pal['bg']}; }}")
        lay = QVBoxLayout(self)

        info_row = QHBoxLayout()
        self.a_lbl = ui.h2("")
        self.b_lbl = ui.h2("")
        self.a_lbl.setWordWrap(True)
        self.b_lbl.setWordWrap(True)
        info_row.addWidget(self.a_lbl, 1)
        info_row.addWidget(self.b_lbl, 1)
        lay.addLayout(info_row)

        self.canvas = _WipeCanvas(self._on_canvas_ratio, bg=pal["input_bg"], accent=pal["primary"])
        lay.addWidget(self.canvas, 1)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        bar.addWidget(QLabel("A"))
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.setValue(500)
        self.slider.valueChanged.connect(lambda v: self._on_slider(v))
        bar.addWidget(self.slider, 1)
        bar.addWidget(QLabel("B"))
        self.pct_lbl = QLabel("50%")
        self.pct_lbl.setFixedWidth(44)
        self.pct_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bar.addWidget(self.pct_lbl)
        fit_btn = QPushButton("适应窗口")
        fit_btn.clicked.connect(self._fit)
        swap_btn = QPushButton("交换 A/B")
        swap_btn.clicked.connect(self._swap)
        bar.addWidget(fit_btn)
        bar.addWidget(swap_btn)
        lay.addLayout(bar)
        self._reload()

    def _load_pm(self, path: str) -> QPixmap:
        pm = QPixmap(path)
        if pm.isNull():
            pm = QPixmap(640, 400)
            pm.fill(QColor("#161c23"))
        return pm

    def _reload(self) -> None:
        pm_a, pm_b = self._load_pm(self.a), self._load_pm(self.b)
        self.canvas.set_images(pm_a, pm_b)
        self.a_lbl.setText(f"对比 A（左侧）：{Path(self.a).name}  [{pm_a.width()}×{pm_a.height()}]")
        self.b_lbl.setText(f"对比 B（右侧）：{Path(self.b).name}  [{pm_b.width()}×{pm_b.height()}]")
        self.a_lbl.setToolTip(self.a)
        self.b_lbl.setToolTip(self.b)
        self.canvas.set_badges(f"A：{Path(self.a).name}", f"B：{Path(self.b).name}")

    def _on_slider(self, value: int) -> None:
        self.canvas.set_ratio(value / 1000.0, notify=False)
        self.pct_lbl.setText(f"{round(value / 10)}%")

    def _on_canvas_ratio(self, r: float) -> None:
        v = int(round(r * 1000))
        self.slider.blockSignals(True)
        self.slider.setValue(v)
        self.slider.blockSignals(False)
        self.pct_lbl.setText(f"{round(v / 10)}%")

    def _fit(self) -> None:
        self.canvas.zoom = 1.0
        self.canvas.update()

    def _swap(self) -> None:
        self.a, self.b = self.b, self.a
        self._reload()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key_Left:
            self.slider.setValue(max(0, self.slider.value() - 10))
        elif key == Qt.Key_Right:
            self.slider.setValue(min(1000, self.slider.value() + 10))
        elif key == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)


class _GalleryPage:
    def __init__(self, app, panel):
        self.app = app
        self.panel = panel
        self.cfg = app.config
        gallery_index.init_db(self.cfg)
        self.pal = branding.palette_for(branding.theme_key(self.cfg))
        self.bg = Bg(panel)
        self.st: dict = {
            "offset": 0, "has_more": True, "loading": False, "scanning": False,
            "keyword": "", "field": "all", "queue": [], "shown": 0,
            "view": "all", "kind": "all", "source": "",
        }
        self.cache: dict[str, QIcon] = {}
        self.sizes: dict[str, tuple[int, int] | None] = {}
        self.progress_lines: deque[str] = deque()
        self.compare_a: str | None = None
        self._detail = None
        self._cmp = None
        self._build()
        self._refresh_facets()
        self._poll = QTimer(panel)
        self._poll.timeout.connect(self._drain_progress)
        self._poll.start(150)
        plugin.on_first_show(panel, self._first_show)

    def _first_show(self) -> None:
        self._reset()
        self.rescan(False)

    def _build(self) -> None:
        lay = self.panel.layout()
        pal = self.pal
        head = QHBoxLayout()
        head.setSpacing(10)
        hv = QVBoxLayout()
        hv.setSpacing(2)
        title = QLabel(TITLE)
        title.setObjectName("PageTitle")
        sub = QLabel("自动汇总输出、输入与自定义目录的图片；双击查看大图，右键管理图片")
        sub.setObjectName("PageSub")
        hv.addWidget(title)
        hv.addWidget(sub)
        head.addLayout(hv)
        head.addStretch(1)
        self.rescan_btn = QPushButton("重新扫描")
        self.rescan_btn.setCursor(Qt.PointingHandCursor)
        self.rescan_btn.setToolTip("重新读取输出/输入/自定义目录并解析 PNG 中的 ComfyUI 元数据")
        head.addWidget(self.rescan_btn)
        lay.addLayout(head)

        body = QHBoxLayout()
        side = ui.card()
        side.setFixedWidth(205)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(10, 12, 10, 12)
        sv.setSpacing(6)
        self.side_list = QListWidget()
        self.side_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.side_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.side_list.setStyleSheet(
            f"QListWidget {{ background: transparent; border: none; font-size: 12px; }}"
            f" QListWidget::item {{ padding: 6px 6px; border-radius: 5px; }}"
            f" QListWidget::item:selected {{ background: {pal['nav_checked_bg']}; color: {pal['primary']}; }}"
        )
        sv.addWidget(self.side_list, 1)
        body.addWidget(side)

        right_w = QWidget()
        rv = QVBoxLayout(right_w)
        rv.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("输入关键词即时搜索，多个词用空格分隔")
        self.search.setClearButtonEnabled(True)
        self.field = QComboBox()
        for label, key in _FIELDS:
            self.field.addItem(label, key)
        self.kind = QComboBox()
        for label, key in _KINDS:
            self.kind.addItem(label, key)
        bar.addWidget(self.search, 1)
        bar.addWidget(self.field)
        bar.addWidget(self.kind)
        rv.addLayout(bar)

        self.list = QListWidget()
        self.list.setSelectionMode(QListWidget.ExtendedSelection)
        self.list.setSelectionRectVisible(True)
        self.list.setViewMode(QListWidget.IconMode)
        self.list.setFlow(QListWidget.LeftToRight)
        self.list.setWrapping(True)
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.setMovement(QListWidget.Static)
        self.list.setUniformItemSizes(True)
        self.list.setIconSize(QSize(150, 150))
        self.list.setGridSize(QSize(182, 204))
        self.list.setSpacing(8)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.setStyleSheet(
            f"QListWidget {{ background: {pal['input_bg']}; color: {pal['text']};"
            f" border: 1px solid {pal['card_border']}; border-radius: 8px; font-size: 12px; }}"
            f" QListWidget::item:selected {{ background: {pal['nav_checked_bg']}; color: {pal['primary']}; }}"
        )
        rv.addWidget(self.list, 1)
        self.status_lbl = ui.muted("就绪")
        rv.addWidget(self.status_lbl)
        body.addWidget(right_w, 1)
        lay.addLayout(body, 1)

        self.debounce = QTimer(self.panel)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(180)
        self.debounce.timeout.connect(self._reset)
        self.rescan_btn.clicked.connect(lambda: self.rescan(True))
        self.search.textChanged.connect(lambda _: self.debounce.start())
        self.field.currentIndexChanged.connect(lambda _: self._reset())
        self.kind.currentIndexChanged.connect(lambda _: self._reset())
        self.side_list.itemSelectionChanged.connect(self._on_side_changed)
        self.side_list.itemClicked.connect(self._on_side_clicked)
        self.side_list.customContextMenuRequested.connect(self._on_side_menu)
        self.list.itemDoubleClicked.connect(self._open_detail)
        self.list.customContextMenuRequested.connect(self._on_menu)
        self.list.verticalScrollBar().valueChanged.connect(self._on_scroll)
        del_sc = QShortcut(QKeySequence("Delete"), self.list)
        del_sc.setContext(Qt.WidgetWithChildrenShortcut)
        del_sc.activated.connect(self._trash_selected)

    # ---------------- 侧栏与筛选 ----------------
    def _side_key(self) -> tuple[str, str]:
        if self.st.get("source"):
            return "source", str(self.st["source"])
        return "view", str(self.st.get("view") or "all")

    def _add_side_item(self, text: str, kind: str, value: str = "", selectable: bool = True,
                       color: str | None = None, tooltip: str = "") -> QListWidgetItem:
        it = QListWidgetItem(text)
        it.setData(Qt.UserRole, kind)
        it.setData(Qt.UserRole + 1, value)
        if not selectable:
            it.setFlags(Qt.ItemIsEnabled)
        if color:
            it.setForeground(QColor(color))
        if tooltip:
            it.setToolTip(tooltip)
        self.side_list.addItem(it)
        return it

    def _refresh_facets(self) -> None:
        f = gallery_index.facets(self.cfg)
        counts = {"all": f["all"], "favorite": f["favorite"], "workflow": f["workflow"]}
        src_counts = f.get("sources") or {}
        pal = self.pal
        cur_kind, cur_val = self._side_key()

        def sc(path) -> int:
            return int(src_counts.get(os.path.normcase(os.path.normpath(str(path))), 0))

        out_dir = str(gallery_index.output_dir(self.cfg))
        in_dir = str(gallery_index.input_dir(self.cfg))
        custom = gallery_index.custom_dirs(self.cfg)
        self.side_list.blockSignals(True)
        self.side_list.clear()
        selected_item = None
        self._add_side_item("视图", "header", color=pal["muted"], selectable=False)
        for label, key in _VIEWS:
            it = self._add_side_item(f"{label}  ({counts.get(key, 0)})", "view", key)
            if cur_kind == "view" and key == cur_val:
                selected_item = it
        self._add_side_item("应用目录", "header", color=pal["muted"], selectable=False)
        for label, path in (("输出目录", out_dir), ("输入目录", in_dir)):
            it = self._add_side_item(f"{label}  ({sc(path)})", "source", path, tooltip=path)
            if cur_kind == "source" and os.path.normcase(path) == os.path.normcase(cur_val):
                selected_item = it
        self._add_side_item("自定义目录", "header", color=pal["muted"], selectable=False)
        self._add_side_item("＋ 添加目录…", "add", color=pal["primary"], selectable=False)
        for d in custom:
            it = self._add_side_item(f"{Path(d).name}  ({sc(d)})", "source", d, tooltip=d)
            if cur_kind == "source" and os.path.normcase(d) == os.path.normcase(cur_val):
                selected_item = it
        if selected_item is not None:
            self.side_list.setCurrentItem(selected_item)
        self.side_list.blockSignals(False)

    def _on_side_changed(self) -> None:
        it = self.side_list.currentItem()
        if it is None:
            return
        kind = str(it.data(Qt.UserRole) or "")
        val = str(it.data(Qt.UserRole + 1) or "")
        if kind == "view":
            self.st["view"] = val or "all"
            self.st["source"] = ""
        elif kind == "source":
            self.st["source"] = val
            self.st["view"] = "all"
        else:
            return
        self._reset()

    def _on_side_clicked(self, item: QListWidgetItem) -> None:
        if str(item.data(Qt.UserRole) or "") == "add":
            self._add_custom_dir()

    def _add_custom_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self.panel, "选择要查看的图片文件夹", "")
        if not chosen:
            return
        norm = os.path.normpath(chosen)
        for builtin in (gallery_index.output_dir(self.cfg), gallery_index.input_dir(self.cfg)):
            if os.path.normcase(os.path.normpath(str(builtin))) == os.path.normcase(norm):
                QMessageBox.information(self.panel, "提示", "该目录已是内置的输出/输入目录，无需重复添加。")
                return
        if not gallery_index.add_custom_dir(self.cfg, norm):
            QMessageBox.information(self.panel, "提示", "该目录已在自定义目录中，或目录不存在。")
            return
        try:
            config.save_config(self.cfg)
        except Exception:  # noqa: BLE001
            pass
        self.st["view"] = "all"
        self.st["source"] = norm
        self._refresh_facets()
        self._reset()
        if not self.st["scanning"]:
            self.rescan(False)

    def _remove_custom_dir(self, path: str) -> None:
        if not gallery_index.remove_custom_dir(self.cfg, path):
            return
        try:
            config.save_config(self.cfg)
        except Exception:  # noqa: BLE001
            pass
        gallery_index.remove_source(self.cfg, path)
        if os.path.normcase(str(self.st.get("source") or "")) == os.path.normcase(path):
            self.st["source"] = ""
            self.st["view"] = "all"
        self._refresh_facets()
        self._reset()
        self.status_lbl.setText(f"已移除自定义目录（磁盘文件未删除）：{Path(path).name}")

    def _on_side_menu(self, pos) -> None:
        item = self.side_list.itemAt(pos)
        if item is None or str(item.data(Qt.UserRole) or "") != "source":
            return
        path = str(item.data(Qt.UserRole + 1) or "")
        custom = gallery_index.custom_dirs(self.cfg)
        if not any(os.path.normcase(x) == os.path.normcase(path) for x in custom):
            return
        menu = QMenu(self.panel)
        act = menu.addAction("移除此自定义目录")
        act.triggered.connect(lambda _checked=False: self._confirm_remove_custom_dir(path))
        menu.exec(self.side_list.viewport().mapToGlobal(pos))

    def _confirm_remove_custom_dir(self, path: str) -> None:
        ans = QMessageBox.question(
            self.panel, "移除自定义目录",
            f"从图库移除该目录的索引吗？（不会删除磁盘上的图片）\n\n{path}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans == QMessageBox.Yes:
            self._remove_custom_dir(path)

    # ---------------- 分批加载 ----------------
    def _reset(self) -> None:
        self.st["keyword"] = self.search.text().strip()
        self.st["field"] = str(self.field.currentData() or "all")
        self.st["kind"] = str(self.kind.currentData() or "all")
        self.st["offset"] = 0
        self.st["has_more"] = True
        self.st["queue"] = []
        self.st["shown"] = 0
        self.st["loading"] = False
        self.list.clear()
        total = gallery_index.count(
            self.cfg, self.st["keyword"], self.st["field"],
            view=self.st["view"], kind=self.st["kind"], source=self.st["source"],
        )
        stamp = gallery_index.format_stamp(gallery_index.last_scan_stamp(self.cfg))
        self.status_lbl.setText(f"共 {total} 项 · 双击查看大图，右键管理图片 · 最近索引 {stamp}")
        self._load_more()

    def _load_more(self) -> None:
        if self.st["loading"] or not self.st["has_more"]:
            return
        self.st["loading"] = True
        rows = gallery_index.search(
            self.cfg, self.st["keyword"], self.st["field"], limit=_BATCH, offset=self.st["offset"],
            view=self.st["view"], kind=self.st["kind"], source=self.st["source"],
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
                self.status_lbl.setText("当前视图无内容；可切换左侧「全部输出」或点击「重新扫描」")
            return
        chunk = queue[:_CHUNK]
        self.st["queue"] = queue[_CHUNK:]
        for row in chunk:
            self._add_item(row)
        self.st["shown"] += len(chunk)
        self.status_lbl.setText(
            f"已显示 {self.st['shown']} 项 · 滚动到底加载更多 · 双击查看大图，右键管理图片"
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
                    self.sizes[path] = (size.width(), size.height())
                    k = min(150 / size.width(), 150 / size.height())
                    reader.setScaledSize(QSize(max(1, int(size.width() * k)), max(1, int(size.height() * k))))
                    img = reader.read()
                    if not img.isNull():
                        icon = QIcon(QPixmap.fromImage(img))
            except Exception:  # noqa: BLE001
                icon = QIcon()
        self.sizes.setdefault(path, None)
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

    def _item_text(self, row: dict) -> str:
        path = str(row.get("path", "") or "")
        star = "★ " if row.get("favorite") else ""
        dims = self.sizes.get(path)
        sub = f"{dims[0]} × {dims[1]}" if dims else ("视频" if row.get("kind") == "video" else "图片")
        return f"{star}{row.get('name') or Path(path).name}\n{sub}"

    def _add_item(self, row: dict) -> None:
        path = str(row.get("path", "") or "")
        item = QListWidgetItem(self._icon(row), self._item_text(row))
        item.setData(Qt.UserRole, path)
        item.setData(Qt.UserRole + 1, row)
        tags = gallery_index.tags_for(self.cfg, path)
        tip = (
            f"{row.get('name', '')}\n标签：{'、'.join(tags) or '无'}\n"
            f"模型：{row.get('model', '') or '未知'}\nLoRA：{row.get('loras', '') or '无'}\n"
            f"提示词：{row.get('prompt', '') or '无'}\n排除词：{row.get('negative_prompt', '') or '无'}"
        )
        item.setToolTip(tip[:1200])
        item.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.list.addItem(item)

    def _find_item(self, path: str) -> QListWidgetItem | None:
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(Qt.UserRole) == path:
                return it
        return None

    def _sync_item(self, path: str) -> None:
        it = self._find_item(path)
        if it is None:
            return
        row = gallery_index.get_item(self.cfg, path)
        if row is None:
            self.list.takeItem(self.list.row(it))
            return
        self.sizes.pop(path, None)
        it.setIcon(self._icon(row))
        it.setText(self._item_text(row))
        it.setData(Qt.UserRole + 1, row)

    def _on_scroll(self, value: int) -> None:
        bar = self.list.verticalScrollBar()
        if value >= bar.maximum() - 40:
            self._load_more()

    def _open_detail(self, item: QListWidgetItem, *_args) -> None:
        if item is None:
            return
        path = str(item.data(Qt.UserRole) or "")
        if not path or not Path(path).exists():
            return
        paths = [str(self.list.item(i).data(Qt.UserRole) or "") for i in range(self.list.count())]
        if self._detail is not None:
            self._detail.close()
            self._detail = None
        dlg = _DetailDialog(self, paths, max(0, paths.index(path) if path in paths else 0))
        self._detail = dlg
        dlg.destroyed.connect(lambda *_: setattr(self, "_detail", None))
        dlg.show()

    # ---------------- 右键菜单与管理操作 ----------------
    def _on_menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        if item is None:
            return
        if not item.isSelected():
            self.list.clearSelection()
            self.list.setCurrentItem(item)
            item.setSelected(True)
        self.list.setFocus()
        self._build_menu(item).exec(self.list.viewport().mapToGlobal(pos))

    def _selected_paths(self) -> list[str]:
        return [str(it.data(Qt.UserRole) or "") for it in self.list.selectedItems() if it.data(Qt.UserRole)]

    def _build_menu(self, item: QListWidgetItem) -> QMenu:
        path = str(item.data(Qt.UserRole) or "")
        paths = self._selected_paths()
        if path not in paths:
            paths = [path]
        menu = QMenu(self.panel)
        if len(paths) > 1:
            act = menu.addAction(f"移至回收站（{len(paths)} 个文件）")
            act.triggered.connect(lambda _checked=False: self._trash_many(paths))
            return menu

        row = gallery_index.get_item(self.cfg, path) or item.data(Qt.UserRole + 1) or {}

        def add(label: str, fn, enabled: bool = True):
            act = menu.addAction(label)
            act.setEnabled(enabled)
            if enabled:
                act.triggered.connect(lambda _checked=False: fn())
            return act

        add("查看大图", lambda: self._open_detail(item))
        add("取消收藏" if row.get("favorite") else "收藏", lambda: self._set_fav(path))
        add("管理标签...", lambda: self._manage_tags(path))
        menu.addSeparator()
        add("复制图片", lambda: self._copy_image(path), row.get("kind") == "image")
        add("复制正向提示词", lambda: self._copy_prompt(path), bool(row.get("prompt")))
        if self.compare_a and self.compare_a == path:
            add("取消对比 A", lambda: setattr(self, "compare_a", None))
        elif self.compare_a:
            cmp_a = self.compare_a
            add("与对比 A 比对", lambda: self._show_compare(cmp_a, path))
        else:
            add("设为对比 A", lambda: self._set_compare_a(path))
        menu.addSeparator()
        add("移动到目录...", lambda: self._move(path))
        add("复制到目录...", lambda: self._copy_to(path))
        add("重命名...", lambda: self._rename(path))
        add("在文件夹中显示", lambda: self._show_in_folder(path))
        menu.addSeparator()
        add("移至回收站", lambda: self._trash(path))
        return menu

    def _set_fav(self, path: str, fav: bool | None = None) -> bool:
        if not path:
            return False
        if fav is None:
            cur = gallery_index.get_item(self.cfg, path) or {}
            fav = not bool(cur.get("favorite"))
        ok = gallery_index.set_favorite(self.cfg, path, bool(fav))
        self._sync_item(path)
        self._refresh_facets()
        self.status_lbl.setText("已更新收藏状态" if ok else "收藏状态保存失败")
        return ok

    def _set_compare_a(self, path: str) -> None:
        self.compare_a = path
        self.status_lbl.setText(f"已设为对比 A：{Path(path).name}，再对另一张图右键「与对比 A 比对」")

    def _manage_tags(self, path: str) -> bool:
        dlg = QDialog(self.panel)
        dlg.setWindowTitle("管理标签")
        dlg.resize(360, 440)
        lay = QVBoxLayout(dlg)
        lay.addWidget(ui.muted(f"文件：{Path(path).name}"))
        lw = QListWidget()
        current = set(gallery_index.tags_for(self.cfg, path))

        def add_tag(name: str, checked: bool = True) -> None:
            name = name.strip()
            if not name:
                return
            for i in range(lw.count()):
                if lw.item(i).data(Qt.UserRole) == name:
                    if checked:
                        lw.item(i).setCheckState(Qt.Checked)
                    return
            it = QListWidgetItem(name)
            it.setData(Qt.UserRole, name)
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            lw.addItem(it)

        for name, _n in gallery_index.facets(self.cfg)["tags"]:
            add_tag(name, name in current)
        lay.addWidget(lw, 1)
        input_row = QHBoxLayout()
        edit = QLineEdit()
        edit.setPlaceholderText("新标签名（多个用逗号分隔）")

        def add_from_edit() -> None:
            for part in edit.text().replace("，", ",").split(","):
                add_tag(part, True)
            edit.clear()

        add_btn = QPushButton("添加")
        add_btn.clicked.connect(add_from_edit)
        edit.returnPressed.connect(add_from_edit)
        input_row.addWidget(edit, 1)
        input_row.addWidget(add_btn)
        lay.addLayout(input_row)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        lay.addWidget(box)
        if dlg.exec() != QDialog.Accepted:
            return False
        add_from_edit()
        names = [
            str(lw.item(i).data(Qt.UserRole))
            for i in range(lw.count()) if lw.item(i).checkState() == Qt.Checked
        ]
        ok = gallery_index.set_tags(self.cfg, path, names)
        self._refresh_facets()
        return ok

    def _copy_image(self, path: str) -> None:
        img = QImage(path)
        if img.isNull():
            img = QImageReader(path).read()
        if not img.isNull():
            QApplication.clipboard().setImage(img)
            self.status_lbl.setText("已复制图片到剪贴板")
        else:
            self.status_lbl.setText("无法读取该图片到剪贴板")

    def _copy_prompt(self, path: str) -> None:
        row = gallery_index.get_item(self.cfg, path) or {}
        prompt = str(row.get("prompt") or "")
        if prompt:
            QApplication.clipboard().setText(prompt)
            self.status_lbl.setText("已复制正向提示词")

    def _show_compare(self, a: str, b: str) -> None:
        if self._cmp is not None:
            self._cmp.close()
            self._cmp = None
        dlg = _CompareDialog(self.panel, a, b, self.pal)
        self._cmp = dlg
        dlg.destroyed.connect(lambda *_: setattr(self, "_cmp", None))
        dlg.show()

    def _move(self, path: str) -> str | None:
        if not path or not Path(path).exists():
            return None
        target_dir = QFileDialog.getExistingDirectory(self.panel, "移动到目录", str(Path(path).parent))
        if not target_dir:
            return None
        src = Path(path)
        dest = Path(target_dir) / src.name
        if dest.resolve() == src.resolve():
            return path
        if dest.exists():
            QMessageBox.warning(self.panel, "移动失败", "目标目录已存在同名文件，未覆盖。")
            return None
        try:
            shutil.move(str(src), str(dest))
        except OSError as e:
            QMessageBox.warning(self.panel, "移动失败", str(e))
            return None
        gallery_index.update_path(self.cfg, path, str(dest))
        self.cache.pop(path, None)
        self._after_fs_change()
        self.status_lbl.setText(f"已移动到 {dest}")
        return str(dest)

    def _copy_to(self, path: str) -> bool:
        if not path or not Path(path).exists():
            return False
        target_dir = QFileDialog.getExistingDirectory(self.panel, "复制到目录", str(Path(path).parent))
        if not target_dir:
            return False
        src = Path(path)
        dest = Path(target_dir) / src.name
        if dest.resolve() == src.resolve():
            return False
        if dest.exists():
            QMessageBox.warning(self.panel, "复制失败", "目标目录已存在同名文件，未覆盖。")
            return False
        try:
            shutil.copy2(str(src), str(dest))
        except OSError as e:
            QMessageBox.warning(self.panel, "复制失败", str(e))
            return False
        self.status_lbl.setText(f"已复制到 {dest}")
        return True

    def _rename(self, path: str) -> str | None:
        src = Path(path)
        if not src.exists():
            return None
        text, ok = QInputDialog.getText(self.panel, "重命名", "新文件名（保留原扩展名）:", text=src.stem)
        if not ok:
            return None
        stem = text.strip()
        if not _valid_stem(stem):
            QMessageBox.warning(self.panel, "重命名失败", "文件名不能为空，且不能包含 \\ / : * ? \" < > | 或首尾空格。")
            return None
        if stem == src.stem:
            return path
        dest = src.with_name(stem + src.suffix)
        if dest.exists():
            QMessageBox.warning(self.panel, "重命名失败", "已存在同名文件。")
            return None
        try:
            src.rename(dest)
        except OSError as e:
            QMessageBox.warning(self.panel, "重命名失败", str(e))
            return None
        gallery_index.update_path(self.cfg, path, str(dest))
        self.cache.pop(path, None)
        self._after_fs_change()
        return str(dest)

    def _show_in_folder(self, path: str) -> None:
        p = Path(path)
        if p.exists():
            QProcess.startDetached("explorer.exe", ["/select,", str(p)])
        elif p.parent.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.parent)))

    def _trash(self, path: str) -> bool:
        if not path:
            return False
        if not Path(path).exists():
            gallery_index.remove_paths(self.cfg, [path])
            self._after_fs_change()
            return True
        return self._trash_many([path])

    def _trash_selected(self) -> None:
        paths = self._selected_paths()
        if paths:
            self._trash_many(paths)

    def _trash_many(self, paths: list[str]) -> bool:
        todo = list(dict.fromkeys(p for p in paths if p))
        if not todo:
            return False
        if len(todo) > 1:
            names = "、".join(Path(p).name for p in todo[:5]) + ("…" if len(todo) > 5 else "")
            msg = f"确定将选中的 {len(todo)} 个文件移至系统回收站吗？\n\n{names}"
        else:
            msg = f"确定将以下文件移至系统回收站吗？\n\n{todo[0]}"
        ans = QMessageBox.question(
            self.panel, "移至回收站", msg, QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return False
        done = move_paths_to_recycle_bin(todo)
        if done:
            gallery_index.remove_paths(self.cfg, done)
            for p in done:
                self.cache.pop(p, None)
            self._after_fs_change()
            self.status_lbl.setText(
                f"已移至回收站 {len(done)} 个文件" if len(done) > 1 else f"已移至回收站：{Path(done[0]).name}"
            )
        failed = [p for p in todo if p not in done]
        if failed:
            QMessageBox.warning(
                self.panel, "部分文件未移除",
                f"有 {len(failed)} 个文件未能移入回收站（可能正被占用），对应索引已保留。",
            )
        return not failed

    def _after_fs_change(self) -> None:
        self._refresh_facets()
        self._reset()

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
        self._refresh_facets()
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
