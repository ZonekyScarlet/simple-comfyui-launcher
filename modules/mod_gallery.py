"""图库：视图侧栏、详情窗（图片/视频/音频解码预览）、多选回收站与双视频对比。"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QPointF,
    QProcess,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
)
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
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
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
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from core import branding, config, gallery_index, plugin, ui
from core.bg import Bg
from core.media import AudioWaveformJob, MediaThumbQueue, fmt_ms

TITLE = "图库"
ORDER = 10
_BATCH = 60
_CHUNK = 20
_THUMB_CACHE_MAX = 3000


def _thumb_key(path: str, extra: str = "") -> str:
    """缩略图缓存键：路径 + 修改时间 + 大小 + 主题；原文件改动后自动换新键。"""
    try:
        st = os.stat(path)
        raw = f"{os.path.normcase(os.path.abspath(path))}|{st.st_mtime_ns}|{st.st_size}|{extra}"
    except OSError:
        raw = f"{os.path.normcase(os.path.abspath(path))}|0|0|{extra}"
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:24]
_KINDS = [("全部类型", "all"), ("图片", "image"), ("视频", "video"), ("音频", "audio")]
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
        self._fit_mode = True
        self.on_key = None

    def set_pixmap(self, pm: QPixmap) -> None:
        self._scene.clear()
        self._item = self._scene.addPixmap(pm) if not pm.isNull() else None
        self._scene.setSceneRect(self._scene.itemsBoundingRect())
        self._fit_mode = True
        self.fit_image()

    def fit_image(self) -> None:
        self._fit_mode = True
        if self._item is not None:
            self.resetTransform()
            self.fitInView(self._item, Qt.KeepAspectRatio)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # 窗口放大/全屏时保持「适应窗口」：按新尺寸重新缩放，图片自动变大
        if self._fit_mode and self._item is not None:
            self.resetTransform()
            self.fitInView(self._item, Qt.KeepAspectRatio)

    def wheelEvent(self, event) -> None:
        self._fit_mode = False
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        self.scale(factor, factor)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in (Qt.Key_Left, Qt.Key_Right) and self.on_key is not None:
            self.on_key(key)
            return
        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.fit_image()
        event.accept()


class _MediaCanvas(QWidget):
    """视频帧 / 音频波形画布：等比居中绘制，无画面时显示占位文字。"""

    def __init__(self, bg: str, muted: str):
        super().__init__()
        self._img: QImage | None = None
        self._placeholder = ""
        self._bg = QColor(bg)
        self._muted = QColor(muted)
        self.setMinimumHeight(240)

    def set_image(self, img: QImage) -> None:
        self._img = img if (img is not None and not img.isNull()) else None
        self.update()

    def clear(self, placeholder: str = "") -> None:
        self._img = None
        self._placeholder = placeholder
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), self._bg)
        if self._img is not None:
            iw, ih = self._img.width(), self._img.height()
            if iw > 0 and ih > 0:
                k = min(w / iw, h / ih)
                tw, th = iw * k, ih * k
                p.drawImage(QRectF((w - tw) / 2, (h - th) / 2, tw, th), self._img)
        elif self._placeholder:
            p.setPen(self._muted)
            p.drawText(self.rect(), Qt.AlignCenter, self._placeholder)
        p.end()


class _DetailDialog(QDialog):
    """非模态详情窗：图片缩放/视频音频播放，←/→ 切换，F 收藏，Delete 回收站，Esc 关闭。"""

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
        self.counter_lbl = ui.muted("")
        hint_lbl = ui.muted("← / → 键切换图片")
        fit_btn = QPushButton("适应窗口")
        ext_btn = QPushButton("外部打开")
        fit_btn.clicked.connect(lambda: self.canvas.fit_image())
        ext_btn.clicked.connect(self._open_external)
        bar.addWidget(self.counter_lbl)
        bar.addWidget(hint_lbl)
        bar.addStretch(1)
        bar.addWidget(fit_btn)
        bar.addWidget(ext_btn)
        left.addLayout(bar)
        self.canvas = _Canvas()
        self.canvas.setStyleSheet(f"background: {self.page.pal['input_bg']}; border: none;")
        left.addWidget(self.canvas, 1)
        self.media_canvas = _MediaCanvas(self.page.pal["input_bg"], self.page.pal["muted"])
        self.media_canvas.hide()
        left.addWidget(self.media_canvas, 1)

        self.media_bar = QWidget()
        mb = QHBoxLayout(self.media_bar)
        mb.setContentsMargins(0, 0, 0, 0)
        mb.setSpacing(8)
        self.play_btn = QPushButton("▶ 播放")
        self.play_btn.setFixedWidth(88)
        self.play_btn.clicked.connect(self._toggle_play)
        self.pos_slider = QSlider(Qt.Horizontal)
        self.pos_slider.setRange(0, 1000)
        self.pos_slider.sliderPressed.connect(self._begin_seek)
        self.pos_slider.sliderReleased.connect(self._end_seek)
        self.pos_slider.valueChanged.connect(self._on_seek_value)
        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setObjectName("Muted")
        self.vol_lbl = QLabel("音量")
        self.vol_lbl.setObjectName("Muted")
        self.vol_slider = QSlider(Qt.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(80)
        self.vol_slider.setFixedWidth(80)
        self.vol_slider.valueChanged.connect(self._on_volume)
        self.mute_chk = QCheckBox("静音")
        self.mute_chk.toggled.connect(self._on_mute)
        mb.addWidget(self.play_btn)
        mb.addWidget(self.pos_slider, 1)
        mb.addWidget(self.time_lbl)
        mb.addWidget(self.vol_lbl)
        mb.addWidget(self.vol_slider)
        mb.addWidget(self.mute_chk)
        self.media_bar.hide()
        left.addWidget(self.media_bar)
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
        scroll.setFixedWidth(324)   # 固定右侧信息栏宽度，窗口放大/全屏时全部留给图片
        root.addWidget(scroll)

        self._media_kind = ""
        self._image_dims: tuple[int, int] | None = None
        self._media_dur = 0
        self._media_size: tuple[int, int] | None = None
        self._media_note = ""
        self._seeking = False
        self._priming = False
        self._wave_job: AudioWaveformJob | None = None
        self._player = QMediaPlayer(self)
        self._aout = QAudioOutput(self)
        self._aout.setVolume(0.8)
        self._sink = QVideoSink(self)
        self._player.setAudioOutput(self._aout)
        self._player.setVideoSink(self._sink)
        self._player.positionChanged.connect(self._on_pos)
        self._player.durationChanged.connect(self._on_dur)
        self._player.playbackStateChanged.connect(self._on_pstate)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.errorOccurred.connect(self._on_media_err)
        self._sink.videoFrameChanged.connect(self._on_vframe)
        self.canvas.on_key = self._on_canvas_key
        for _b in self.findChildren(QPushButton):
            _b.setFocusPolicy(Qt.NoFocus)
        self._load()

    def _stop_media(self) -> None:
        self._priming = False
        self._seeking = False
        self._wave_job = None
        try:
            self._player.stop()
            self._player.setSource(QUrl())
        except Exception:  # noqa: BLE001
            pass
        self.media_canvas.clear("")
        self.play_btn.setText("▶ 播放")
        self.pos_slider.blockSignals(True)
        self.pos_slider.setRange(0, 1000)
        self.pos_slider.setValue(0)
        self.pos_slider.blockSignals(False)
        self.time_lbl.setText("00:00 / 00:00")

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
        self._stop_media()
        kind = str(self.row.get("kind") or "image")
        self._media_kind = kind
        self._media_dur = 0
        self._media_size = None
        self._media_note = ""
        self._image_dims = None
        if kind in ("video", "audio"):
            self.canvas.hide()
            self.media_canvas.show()
            self.media_bar.show()
            self.media_canvas.clear("正在解码…" if kind == "video" else "正在解码音频波形…")
            self._start_media(path, kind)
        else:
            self.media_canvas.hide()
            self.media_bar.hide()
            self.canvas.show()
            pm = QPixmap(path)
            if pm.isNull():
                placeholder = QPixmap(960, 540)
                placeholder.fill(QColor(self.page.pal["card_bg"]))
                painter = QPainter(placeholder)
                painter.setPen(QColor(self.page.pal["muted"]))
                painter.drawText(placeholder.rect(), Qt.AlignCenter, "无法解码的文件\n点击上方「外部打开」查看")
                painter.end()
                pm = placeholder
            else:
                self._image_dims = (pm.width(), pm.height())
            self.canvas.set_pixmap(pm)

        self._refresh_info()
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
        self.counter_lbl.setText(f"{self.idx + 1} / {len(self.paths)}")
        self.setWindowTitle(f"详情 - {self.row.get('name') or Path(path).name}")

    def _refresh_info(self) -> None:
        path = str(self.row.get("path") or "")
        p = Path(path)
        try:
            st = p.stat()
            mtime = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
            size_txt = _fmt_size(st.st_size)
        except OSError:
            mtime, size_txt = "-", "-"
        kind = self._media_kind
        if kind == "video":
            dims = f"{self._media_size[0]} × {self._media_size[1]}" if self._media_size else "视频"
            if self._media_dur:
                dims += f" · {fmt_ms(self._media_dur)}"
        elif kind == "audio":
            dims = "音频" + (f" · {fmt_ms(self._media_dur)}" if self._media_dur else "")
        else:
            dims = f"{self._image_dims[0]} × {self._image_dims[1]}" if self._image_dims else "图片"
        text = f"{dims} · {size_txt}\n修改时间：{mtime}\n路径：{path}"
        if self._media_note:
            text += f"\n{self._media_note}"
        self.info_lbl.setText(text)

    def _start_media(self, path: str, kind: str) -> None:
        self._aout.setMuted(bool(self.mute_chk.isChecked()))
        self._player.setSource(QUrl.fromLocalFile(path))
        if kind == "video":
            self._priming = True
            self._aout.setMuted(True)
            self._player.play()
        else:
            self._priming = False
            job = AudioWaveformJob(path, self, 900, 260, self.page.pal["primary"])
            job.done.connect(lambda img, dur, err, pth=path: self._on_wave_done(pth, img, dur, err))
            self._wave_job = job
            job.start()

    def _on_wave_done(self, path: str, img, dur: int, err: str) -> None:
        if self._media_kind != "audio" or str(self.row.get("path") or "") != path:
            return
        if err:
            self._media_note = f"音频解码失败：{err}"
        elif img is not None:
            self.media_canvas.set_image(img)
            self._media_dur = max(self._media_dur, int(dur or 0))
            self._update_time()
        self._refresh_info()

    def _update_time(self, pos: int | None = None) -> None:
        cur = self._player.position() if pos is None else pos
        self.time_lbl.setText(f"{fmt_ms(cur)} / {fmt_ms(self._media_dur)}")

    def _toggle_play(self) -> None:
        if self._media_kind not in ("video", "audio"):
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
            return
        if self._player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
            self._player.setPosition(0)
        self._player.play()

    def _begin_seek(self) -> None:
        self._seeking = True

    def _end_seek(self) -> None:
        self._seeking = False
        self._player.setPosition(self.pos_slider.value())

    def _on_seek_value(self, value: int) -> None:
        self.time_lbl.setText(f"{fmt_ms(value)} / {fmt_ms(self._media_dur)}")
        if not self._seeking:
            self._player.setPosition(int(value))

    def _on_volume(self, value: int) -> None:
        self._aout.setVolume(max(0.0, min(1.0, value / 100.0)))

    def _on_mute(self, checked: bool) -> None:
        if self._priming:
            return
        self._aout.setMuted(bool(checked))

    def _on_pos(self, pos: int) -> None:
        if self._seeking or self._priming or self._media_kind not in ("video", "audio"):
            return
        self.pos_slider.blockSignals(True)
        self.pos_slider.setValue(min(self.pos_slider.maximum(), max(0, int(pos))))
        self.pos_slider.blockSignals(False)
        self._update_time(pos)

    def _on_dur(self, dur: int) -> None:
        if self._media_kind not in ("video", "audio"):
            return
        self._media_dur = max(self._media_dur, int(dur or 0))
        self.pos_slider.blockSignals(True)
        self.pos_slider.setRange(0, max(1, self._media_dur))
        self.pos_slider.blockSignals(False)
        self._update_time()
        self._refresh_info()

    def _on_pstate(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setText("⏸ 暂停" if playing else "▶ 播放")

    def _on_media_status(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self._media_kind in ("video", "audio"):
            self.play_btn.setText("▶ 播放")

    def _on_media_err(self, _err, msg) -> None:
        if self._media_kind not in ("video", "audio"):
            return
        self._media_note = f"无法解码：{msg or '未知错误'}"
        self.media_canvas.clear("无法解码该文件\n点击上方「外部打开」查看")
        self._refresh_info()

    def _on_vframe(self, frame) -> None:
        if self._media_kind != "video" or not frame.isValid():
            return
        img = frame.toImage()
        if img.isNull():
            return
        self.media_canvas.set_image(img)
        if self._media_size is None:
            self._media_size = (img.width(), img.height())
            self._refresh_info()
        if self._priming:
            self._priming = False
            self._player.pause()
            self._player.setPosition(0)
            self._aout.setMuted(bool(self.mute_chk.isChecked()))

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stop_media()
        super().closeEvent(event)

    def step(self, delta: int) -> None:
        nxt = self.idx + delta
        if 0 <= nxt < len(self.paths):
            self.idx = nxt
            self._load()

    def _on_canvas_key(self, key) -> None:
        self.step(-1 if key == Qt.Key_Left else 1)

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
        if key == Qt.Key_Space and self._media_kind in ("video", "audio"):
            self._toggle_play()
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

    def set_frame(self, side: str, pm: QPixmap) -> None:
        """视频对比逐帧更新单侧画面，不重置缩放。"""
        if side == "a":
            self.pm_a = pm
        else:
            self.pm_b = pm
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


class _VideoCompareDialog(QDialog):
    """双视频同步对比窗：A/B 叠加拉帘，播放、进度、声音与循环同步。"""

    def __init__(self, parent, a: str, b: str, pal: dict):
        super().__init__(parent)
        self.a, self.b = a, b
        self.pal = pal
        self.setWindowFlags(Qt.Window)
        self.setObjectName("CompareDialog")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setModal(False)
        self.resize(1280, 780)
        self.setWindowTitle("视频对比（同步播放 · 左右滑动对比）")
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
        bar.setSpacing(8)
        self.play_btn = QPushButton("▶ 播放")
        self.play_btn.setFixedWidth(88)
        self.play_btn.clicked.connect(self._toggle_play)
        bar.addWidget(self.play_btn)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.slider.sliderReleased.connect(self._end_seek)
        self.slider.valueChanged.connect(self._on_slider_val)
        bar.addWidget(self.slider, 1)
        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setObjectName("Muted")
        bar.addWidget(self.time_lbl)
        self.pct_lbl = QLabel("50%")
        self.pct_lbl.setFixedWidth(40)
        self.pct_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bar.addWidget(self.pct_lbl)
        bar.addWidget(QLabel("声音"))
        self.sound = QComboBox()
        self.sound.addItem("A", "a")
        self.sound.addItem("B", "b")
        self.sound.addItem("静音", "mute")
        self.sound.currentIndexChanged.connect(lambda _i: self._apply_sound())
        bar.addWidget(self.sound)
        self.loop_chk = QCheckBox("循环")
        bar.addWidget(self.loop_chk)
        fit_btn = QPushButton("适应窗口")
        fit_btn.clicked.connect(self._fit)
        bar.addWidget(fit_btn)
        swap_btn = QPushButton("交换 A/B")
        swap_btn.clicked.connect(self._swap)
        bar.addWidget(swap_btn)
        lay.addLayout(bar)

        self._seeking = False
        self._warming = True
        self._prog = False
        self._durations = {"a": 0, "b": 0}
        self._sizes: dict[str, tuple[int, int] | None] = {"a": None, "b": None}
        self._err: dict[str, str] = {"a": "", "b": ""}
        self._primed = {"a": False, "b": False}
        self._players: dict[str, QMediaPlayer] = {}
        self._outputs: dict[str, QAudioOutput] = {}
        self._sinks: dict[str, QVideoSink] = {}
        for side in ("a", "b"):
            p = QMediaPlayer(self)
            out = QAudioOutput(self)
            out.setVolume(0.8)
            sink = QVideoSink(self)
            p.setAudioOutput(out)
            p.setVideoSink(sink)
            p.durationChanged.connect(lambda d, s=side: self._on_dur(s, d))
            p.positionChanged.connect(lambda pos, s=side: self._on_pos(s, pos))
            p.playbackStateChanged.connect(lambda st, s=side: self._on_state(s, st))
            p.mediaStatusChanged.connect(lambda st, s=side: self._on_status(s, st))
            p.errorOccurred.connect(lambda _e, m, s=side: self._on_err(s, m))
            sink.videoFrameChanged.connect(lambda fr, s=side: self._on_frame(s, fr))
            self._players[side] = p
            self._outputs[side] = out
            self._sinks[side] = sink
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(1000)
        self._sync_timer.timeout.connect(self._resync)
        self._sync_timer.start()
        self._load_sources()

    def _load_sources(self) -> None:
        self._warming = True
        self._seeking = False
        self._durations = {"a": 0, "b": 0}
        self._sizes = {"a": None, "b": None}
        self._err = {"a": "", "b": ""}
        self._primed = {"a": False, "b": False}
        self.slider.blockSignals(True)
        self.slider.setRange(0, 1000)
        self.slider.setValue(0)
        self.slider.blockSignals(False)
        self.time_lbl.setText("00:00 / 00:00")
        self.pct_lbl.setText("50%")
        self.canvas.set_ratio(0.5, notify=False)
        self.canvas.set_frame("a", QPixmap())
        self.canvas.set_frame("b", QPixmap())
        self.canvas.set_badges(f"A：{Path(self.a).name}", f"B：{Path(self.b).name}")
        self.play_btn.setText("▶ 播放")
        self._refresh_labels()
        for side, path in (("a", self.a), ("b", self.b)):
            p = self._players[side]
            p.stop()
            p.setSource(QUrl.fromLocalFile(path))
            self._outputs[side].setMuted(True)
            p.play()

    def _refresh_labels(self) -> None:
        for side, path in (("a", self.a), ("b", self.b)):
            name = "对比 A（左侧）" if side == "a" else "对比 B（右侧）"
            parts = [f"{name}：{Path(path).name}"]
            sz = self._sizes[side]
            if sz:
                parts.append(f"[{sz[0]}×{sz[1]}]")
            elif self._err[side]:
                parts.append(f"[无法解码：{self._err[side]}]")
            lbl = self.a_lbl if side == "a" else self.b_lbl
            lbl.setText(" ".join(parts))
            lbl.setToolTip(path)

    def _apply_sound(self) -> None:
        if self._warming:
            self._outputs["a"].setMuted(True)
            self._outputs["b"].setMuted(True)
            return
        mode = str(self.sound.currentData() or "a")
        self._outputs["a"].setMuted(mode != "a")
        self._outputs["b"].setMuted(mode != "b")

    def _max_dur(self) -> int:
        return max(self._durations.values())

    def _update_time(self, cur: int | None = None) -> None:
        pos = self._players["a"].position() if cur is None else cur
        self.time_lbl.setText(f"{fmt_ms(pos)} / {fmt_ms(self._max_dur())}")

    def _on_frame(self, side: str, frame) -> None:
        if not frame.isValid():
            return
        img = frame.toImage()
        if img.isNull():
            return
        self.canvas.set_frame(side, QPixmap.fromImage(img))
        if self._sizes[side] is None:
            self._sizes[side] = (img.width(), img.height())
            self._refresh_labels()
        self._primed[side] = True
        if self._warming and all(self._primed.values()):
            self._warming = False
            for p in self._players.values():
                p.pause()
                p.setPosition(0)
            self._apply_sound()
            self.play_btn.setText("▶ 播放")
            self._update_time(0)

    def _on_dur(self, side: str, dur: int) -> None:
        self._durations[side] = int(dur or 0)
        mx = self._max_dur()
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(1, mx))
        self.slider.blockSignals(False)
        self._update_time()

    def _on_pos(self, side: str, pos: int) -> None:
        if side != "a" or self._seeking or self._warming:
            return
        self._prog = True
        self.slider.setValue(min(self.slider.maximum(), max(0, int(pos))))
        self._prog = False
        self._update_time(int(pos))

    def _on_slider_val(self, value: int) -> None:
        if self._prog:
            return
        self.time_lbl.setText(f"{fmt_ms(value)} / {fmt_ms(self._max_dur())}")
        if not self._seeking:
            self._seek_to(value)

    def _end_seek(self) -> None:
        self._seeking = False
        self._seek_to(self.slider.value())

    def _seek_to(self, value: int) -> None:
        if self._warming:
            return
        for side in ("a", "b"):
            dur = self._durations[side]
            p = self._players[side]
            pos = value if dur <= 0 else max(0, min(value, dur - 50))
            p.setPosition(pos)

    def _toggle_play(self) -> None:
        if self._warming:
            return
        playing = any(p.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                      for p in self._players.values())
        if playing:
            for p in self._players.values():
                p.pause()
            return
        if self._players["a"].mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
            self._seek_to(0)
        for p in self._players.values():
            p.play()

    def _on_state(self, side: str, state) -> None:
        if side != "a" or self._warming:
            return
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setText("⏸ 暂停" if playing else "▶ 播放")

    def _on_status(self, side: str, status) -> None:
        if side != "a" or status != QMediaPlayer.MediaStatus.EndOfMedia or self._warming:
            return
        if self.loop_chk.isChecked():
            self._seek_to(0)
            for p in self._players.values():
                p.play()
        else:
            self.play_btn.setText("▶ 播放")

    def _on_err(self, side: str, msg) -> None:
        self._err[side] = str(msg or "无法解码")
        self._refresh_labels()

    def _resync(self) -> None:
        if self._warming or self._seeking:
            return
        pa, pb = self._players["a"], self._players["b"]
        if (pa.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                and pb.playbackState() == QMediaPlayer.PlaybackState.PlayingState):
            dur_b = self._durations["b"]
            pos_a = pa.position()
            if abs(pos_a - pb.position()) > 250 and (dur_b <= 0 or pos_a < dur_b - 100):
                pb.setPosition(pos_a)

    def _on_canvas_ratio(self, r: float) -> None:
        self.pct_lbl.setText(f"{round(r * 100)}%")

    def _fit(self) -> None:
        self.canvas.zoom = 1.0
        self.canvas.update()

    def _swap(self) -> None:
        self.a, self.b = self.b, self.a
        self._load_sources()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key_Space:
            self._toggle_play()
        elif key == Qt.Key_Left:
            self.slider.setValue(max(0, self.slider.value() - 1000))
        elif key == Qt.Key_Right:
            self.slider.setValue(min(self.slider.maximum(), self.slider.value() + 1000))
        elif key == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._sync_timer.stop()
        for p in self._players.values():
            try:
                p.stop()
                p.setSource(QUrl())
            except Exception:  # noqa: BLE001
                pass
        super().closeEvent(event)


class _SmoothListWidget(QListWidget):
    """滚轮缓动滚动的列表：按像素滚动 + 缓出动画，避免整格跳动。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._scroll_anim = QPropertyAnimation(self.verticalScrollBar(), b"value", self)
        self._scroll_anim.setDuration(160)
        self._scroll_anim.setEasingCurve(QEasingCurve.OutCubic)

    def stop_smooth_scroll(self) -> None:
        self._scroll_anim.stop()

    def wheelEvent(self, event) -> None:  # noqa: N802
        bar = self.verticalScrollBar()
        dy = event.angleDelta().y()
        if dy == 0 or bar.maximum() <= bar.minimum():
            super().wheelEvent(event)
            return
        # 连续滚轮时在当前动画目标值上累加，避免来回抖动
        base = (
            int(self._scroll_anim.endValue())
            if self._scroll_anim.state() == QAbstractAnimation.Running
            else bar.value()
        )
        step = max(60, int(self.viewport().height() * 0.32))
        delta = -int(dy / 120.0 * step)
        target = max(bar.minimum(), min(bar.maximum(), base + delta))
        self._scroll_anim.stop()
        self._scroll_anim.setStartValue(bar.value())
        self._scroll_anim.setEndValue(target)
        self._scroll_anim.start()
        event.accept()


class _ListDelegate(QStyledItemDelegate):
    """列表模式委托：左侧小缩略图 + 右侧名称与尺寸/类型两行文字。"""

    def __init__(self, parent, pal: dict):
        super().__init__(parent)
        self._pal = pal

    def paint(self, painter, option, index) -> None:  # noqa: N802
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        selected = bool(opt.state & QStyle.State_Selected)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        if selected:
            painter.setPen(QColor(self._pal.get("primary", "#00b783")))
            painter.setBrush(QColor(self._pal.get("nav_checked_bg", "#12271f")))
            painter.drawRoundedRect(opt.rect.adjusted(1, 1, -1, -1), 6, 6)
        elif opt.state & QStyle.State_MouseOver:
            hover = QColor(self._pal.get("text", "#e6ebf1"))
            hover.setAlpha(18)
            painter.setPen(Qt.NoPen)
            painter.setBrush(hover)
            painter.drawRoundedRect(opt.rect.adjusted(1, 1, -1, -1), 6, 6)
        icon_rect = opt.rect.adjusted(10, 5, 0, -5)
        icon_rect.setWidth(opt.rect.height() - 10)
        if not opt.icon.isNull():
            opt.icon.paint(painter, icon_rect, Qt.AlignCenter)
        text_rect = opt.rect.adjusted(icon_rect.width() + 22, 0, -8, 0)
        lines = str(opt.text or "").split("\n")
        f = painter.font()
        f.setPixelSize(13)
        f.setBold(selected)
        painter.setFont(f)
        painter.setPen(QColor(self._pal.get("primary", "#00b783") if selected else self._pal.get("text", "#e6e6e6")))
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, lines[0] if lines else "")
        if len(lines) > 1 and lines[1]:
            f2 = painter.font()
            f2.setPixelSize(11)
            f2.setBold(False)
            painter.setFont(f2)
            painter.setPen(QColor(self._pal.get("muted", "#8794a5")))
            painter.drawText(text_rect.adjusted(0, 0, 0, -2), Qt.AlignBottom | Qt.AlignLeft, lines[1])
        painter.restore()

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(360, 64)


class _GridDelegate(QStyledItemDelegate):
    """图库网格委托：选中/悬停背景完全自绘，避免系统样式把选中色画进图标区域。

    Windows 原样式的 IconMode 会在选中时于图标矩形上叠加高亮底色，表现为
    缩略图「只显示一半/被色块遮盖」；这里禁用系统选中绘制，改为底部圆角条
    + 文字变色，图标始终完整显示。
    """

    def __init__(self, parent, pal: dict):
        super().__init__(parent)
        self._pal = pal

    def paint(self, painter, option, index) -> None:  # noqa: N802
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        selected = bool(opt.state & QStyle.State_Selected)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        # 圆角选中框（自绘，不调用系统 PE_PanelItemViewItem）
        if selected:
            painter.setPen(QColor(self._pal.get("primary", "#00b783")))
            painter.setBrush(QColor(self._pal.get("nav_checked_bg", "#12271f")))
            painter.drawRoundedRect(opt.rect.adjusted(1, 1, -1, -1), 8, 8)
        elif opt.state & QStyle.State_MouseOver:
            hover = QColor(self._pal.get("text", "#e6ebf1"))
            hover.setAlpha(18)
            painter.setPen(Qt.NoPen)
            painter.setBrush(hover)
            painter.drawRoundedRect(opt.rect.adjusted(1, 1, -1, -1), 8, 8)
        # 画图标：完整绘制，不做选中态裁切
        icon_rect = opt.rect.adjusted(
            (opt.rect.width() - opt.decorationSize.width()) // 2, 0,
            -(opt.rect.width() - opt.decorationSize.width()) // 2, 0,
        ).adjusted(0, 4, 0, 4)
        icon_rect.setHeight(opt.decorationSize.height())
        if not opt.icon.isNull():
            opt.icon.paint(painter, icon_rect, Qt.AlignCenter)
        # 画文字（最多两行：名称 + 尺寸/类型）
        text_rect = opt.rect.adjusted(2, opt.decorationSize.height() + 8, -2, -2)
        painter.setPen(QColor(self._pal.get("primary", "#00b783") if selected else self._pal.get("text", "#e6e6e6")))
        painter.drawText(text_rect, Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, opt.text)
        painter.restore()

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        # 与 gridSize(182, 204) 对齐
        return QSize(174, 196)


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
            "mode": "grid",
        }
        self.cache: dict[str, QIcon] = {}
        self._thumb_saves = 0
        self.sizes: dict[str, tuple[int, int] | None] = {}
        self._media_info: dict[str, dict] = {}
        self._thumbs = MediaThumbQueue(panel)
        self._thumbs.done.connect(self._on_thumb)
        self.progress_lines: deque[str] = deque()
        self.compare_a: str | None = None
        self._detail = None
        self._cmp = None
        self._build()
        self._refresh_facets()
        self._apply_view_mode(str((self.cfg.get("ui", {}) or {}).get("gallery_view") or "grid"))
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
        sub = QLabel("自动汇总输出、输入与自定义目录的图片、视频与音频；双击查看详情，右键管理文件")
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
        side = QWidget()
        side.setFixedWidth(250)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(4, 0, 4, 0)
        sv.setSpacing(6)
        self.side_list = _SmoothListWidget()
        self.side_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.side_list.setContextMenuPolicy(Qt.CustomContextMenu)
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
        self.kind = QComboBox()
        for label, key in _KINDS:
            self.kind.addItem(label, key)
        # 展示方式选项：网格 / 列表
        self.view_combo = QComboBox()
        for label, key in (("网格", "grid"), ("列表", "list")):
            self.view_combo.addItem(f"{label} ▾", key)
        self.view_combo.setFixedWidth(110)
        self.view_combo.setToolTip("切换展示方式：网格 / 列表")
        bar.addWidget(self.view_combo)
        bar.addWidget(self.kind)
        bar.addStretch(1)
        rv.addLayout(bar)

        self.list = _SmoothListWidget()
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
        self.list.setItemDelegate(_GridDelegate(self.list, pal))
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self._apply_styles()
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
        self.kind.currentIndexChanged.connect(lambda _: self._reset())
        self.view_combo.currentIndexChanged.connect(
            lambda _i: self._set_view_mode(str(self.view_combo.currentData() or "grid")))
        self.side_list.itemSelectionChanged.connect(self._on_side_changed)
        self.side_list.itemClicked.connect(self._on_side_clicked)
        self.side_list.customContextMenuRequested.connect(self._on_side_menu)
        self.list.itemDoubleClicked.connect(self._open_detail)
        self.list.customContextMenuRequested.connect(self._on_menu)
        self.list.verticalScrollBar().valueChanged.connect(self._on_scroll)
        del_sc = QShortcut(QKeySequence("Delete"), self.list)
        del_sc.setContext(Qt.WidgetWithChildrenShortcut)
        del_sc.activated.connect(self._trash_selected)

    # ---------------- 展示方式（网格 / 列表） ----------------
    def _apply_styles(self) -> None:
        """按当前主题套用图库内联样式（皮肤切换时也会重新调用）。"""
        pal = self.pal
        self.side_list.setStyleSheet(
            f"QListWidget {{ background: transparent; border: none; font-size: 13px; }}"
            f" QListWidget::item {{ padding: 8px 10px; border-radius: 9px; }}"
            f" QListWidget::item:selected {{ background: {pal['nav_checked_bg']}; color: {pal['nav_checked_text']}; font-weight: 600; }}"
        )
        self.list.setStyleSheet(
            f"QListWidget {{ background: {pal['input_bg']}; color: {pal['text']};"
            f" border: 1px solid {pal['card_border']}; border-radius: 12px; font-size: 12px; }}"
            f" QListWidget::item:selected {{ background: {pal['nav_checked_bg']}; color: {pal['nav_checked_text']}; }}"
        )
        # 系统 windowsvista/windows11 样式在浅色模式下会用白色填充滚动区视口，
        # 忽略 QSS 背景；显式给视口上色避免网格出现纯白底。
        self.list.viewport().setStyleSheet(f"background: {pal['input_bg']};")
        self.side_list.viewport().setStyleSheet("background: transparent;")

    def apply_theme(self) -> None:
        """皮肤切换后让图库背景、自绘文字与缩略图底色跟随新主题。"""
        pal = branding.palette_for(branding.theme_key(self.cfg))
        if pal == self.pal:
            return
        self.pal = pal
        self.cache.clear()
        try:
            self._thumbs.reset()
        except Exception:  # noqa: BLE001
            pass
        self._apply_styles()
        lst = self.list
        if str(self.st.get("mode") or "grid") == "list":
            lst.setItemDelegate(_ListDelegate(lst, self.pal))
        else:
            lst.setItemDelegate(_GridDelegate(lst, self.pal))
        for i in range(lst.count()):
            it = lst.item(i)
            row = it.data(Qt.UserRole + 1)
            if isinstance(row, dict):
                it.setIcon(self._icon(row))
                it.setText(self._item_text(row))
        lst.viewport().update()
        self.side_list.viewport().update()

    def _set_view_mode(self, mode: str) -> None:
        if mode not in ("grid", "list"):
            mode = "grid"
        self.st["mode"] = mode
        ui_cfg = self.cfg.setdefault("ui", {})
        if isinstance(ui_cfg, dict):
            ui_cfg["gallery_view"] = mode
        try:
            config.save_config(self.cfg)
        except Exception:  # noqa: BLE001
            pass
        self._apply_view_mode(mode)

    def _apply_view_mode(self, mode: str) -> None:
        """切换展示方式：改委托、图标与网格尺寸。"""
        if mode not in ("grid", "list"):
            mode = "grid"
        self.st["mode"] = mode
        lst = self.list
        lst.stop_smooth_scroll()
        keep_sel = [str(lst.item(i).data(Qt.UserRole) or "") for i in range(lst.count())
                    if lst.item(i).isSelected()]
        top = lst.verticalScrollBar().value()
        if mode == "list":
            lst.setViewMode(QListWidget.ListMode)
            lst.setFlow(QListWidget.TopToBottom)
            lst.setWrapping(False)
            lst.setSpacing(2)
            lst.setIconSize(QSize(48, 48))
            lst.setItemDelegate(_ListDelegate(lst, self.pal))
            # ListMode 下 gridSize 必须给出行高，否则所有项会叠在 y=0 只显示一条
            lst.setGridSize(QSize(0, 68))
        else:
            lst.setViewMode(QListWidget.IconMode)
            lst.setFlow(QListWidget.LeftToRight)
            lst.setWrapping(True)
            lst.setIconSize(QSize(150, 150))
            lst.setItemDelegate(_GridDelegate(lst, self.pal))
            lst.setGridSize(QSize(182, 204))
            lst.setSpacing(8)
        idx = self.view_combo.findData(mode)
        if idx >= 0 and idx != self.view_combo.currentIndex():
            self.view_combo.blockSignals(True)
            self.view_combo.setCurrentIndex(idx)
            self.view_combo.blockSignals(False)
        # 重新套用选中态并尽量保持滚动位置
        for i in range(lst.count()):
            path = str(lst.item(i).data(Qt.UserRole) or "")
            if path in keep_sel:
                lst.item(i).setSelected(True)
        lst.verticalScrollBar().setValue(min(top, lst.verticalScrollBar().maximum()))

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
                ui.info(self.panel, "提示", "该目录已是内置的输出/输入目录，无需重复添加。")
                return
        if not gallery_index.add_custom_dir(self.cfg, norm):
            ui.info(self.panel, "提示", "该目录已在自定义目录中，或目录不存在。")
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
        if ui.confirm(
            self.panel, "移除自定义目录",
            f"从图库移除该目录的索引吗？（不会删除磁盘上的图片）\n\n{path}",
        ):
            self._remove_custom_dir(path)

    # ---------------- 分批加载 ----------------
    def _reset(self) -> None:
        self.st["keyword"] = self.search.text().strip()
        self.st["field"] = "all"
        self.st["kind"] = str(self.kind.currentData() or "all")
        self.st["offset"] = 0
        self.st["has_more"] = True
        self.st["queue"] = []
        self.st["shown"] = 0
        self.st["loading"] = False
        self.list.stop_smooth_scroll()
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

    def _placeholder_icon(self, kind: str) -> QPixmap:
        pm = QPixmap(150, 150)
        pm.fill(QColor(self.pal["card_bg"]))
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setPen(QColor(self.pal["muted"]))
        if kind == "video":
            painter.drawText(pm.rect().adjusted(0, 0, 0, -18), Qt.AlignCenter, "▶ 视频")
        elif kind == "audio":
            painter.drawText(pm.rect().adjusted(0, 0, 0, -18), Qt.AlignCenter, "♪ 音频")
        else:
            painter.drawText(pm.rect().adjusted(0, 0, 0, -18), Qt.AlignCenter, "图片")
        painter.end()
        return pm

    # ---------------- 缩略图磁盘缓存 ----------------
    def _thumb_dir(self) -> Path:
        return gallery_index.db_path(self.cfg).parent / "thumbs"

    def _thumb_files(self, path: str) -> tuple[Path, Path] | None:
        try:
            key = _thumb_key(path, branding.theme_key(self.cfg))
            d = self._thumb_dir()
            return d / f"{key}.png", d / f"{key}.json"
        except Exception:  # noqa: BLE001
            return None

    def _load_thumb_cache(self, path: str, kind: str) -> QIcon | None:
        files = self._thumb_files(path)
        if not files:
            return None
        png, meta_f = files
        if not png.is_file():
            return None
        pm = QPixmap(str(png))
        if pm.isNull():
            return None
        meta: dict = {}
        try:
            raw = json.loads(meta_f.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                meta = raw
        except Exception:  # noqa: BLE001
            meta = {}
        w, h = meta.get("w"), meta.get("h")
        if kind in ("image", "video") and isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0:
            self.sizes[path] = (w, h)
        elif kind == "audio":
            self.sizes.setdefault(path, None)
        dur = int(meta.get("duration_ms") or 0)
        if kind in ("video", "audio"):
            info = self._media_info.setdefault(path, {})
            info["kind"] = kind
            if dur:
                info["duration_ms"] = dur
        return QIcon(pm)

    def _save_thumb_cache(self, path: str, kind: str, pm: QPixmap, meta: dict | None = None) -> None:
        if pm.isNull():
            return
        files = self._thumb_files(path)
        if not files:
            return
        png, meta_f = files
        try:
            png.parent.mkdir(parents=True, exist_ok=True)
            if not png.exists():
                pm.save(str(png), "PNG")
            data = {"kind": kind, "path": path}
            data.update(meta or {})
            meta_f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            self._thumb_saves += 1
            if self._thumb_saves % 100 == 1:
                self._prune_thumb_cache()
        except Exception:  # noqa: BLE001
            pass

    def _prune_thumb_cache(self) -> None:
        try:
            d = self._thumb_dir()
            pngs = sorted(d.glob("*.png"), key=lambda p: p.stat().st_mtime)
            if len(pngs) <= _THUMB_CACHE_MAX:
                return
            for p in pngs[: len(pngs) - _THUMB_CACHE_MAX]:
                try:
                    p.unlink()
                    p.with_suffix(".json").unlink(missing_ok=True)
                except OSError:
                    pass
        except Exception:  # noqa: BLE001
            pass

    def _icon(self, row: dict) -> QIcon:
        path = str(row.get("path", "") or "")
        cached = self.cache.get(path)
        if cached is not None:
            return cached
        kind = str(row.get("kind") or "image")
        if kind == "audio":
            # 音频统一用同一张占位图，不逐个解码波形、不落磁盘缓存
            icon = QIcon(self._placeholder_icon("audio"))
            self.sizes.setdefault(path, None)
            if len(self.cache) > 400:
                self.cache.clear()
            self.cache[path] = icon
            return icon
        icon = self._load_thumb_cache(path, kind)
        if icon is not None:
            if len(self.cache) > 400:
                self.cache.clear()
            self.cache[path] = icon
            return icon
        icon = QIcon()
        if kind == "image":
            try:
                reader = QImageReader(path)
                size = reader.size()
                if size.isValid() and size.width() > 0 and size.height() > 0:
                    self.sizes[path] = (size.width(), size.height())
                    k = min(150 / size.width(), 150 / size.height())
                    reader.setScaledSize(QSize(max(1, int(size.width() * k)), max(1, int(size.height() * k))))
                    img = reader.read()
                    if not img.isNull():
                        pm = QPixmap.fromImage(img)
                        icon = QIcon(pm)
                        self._save_thumb_cache(path, kind, pm, {"w": size.width(), "h": size.height()})
            except Exception:  # noqa: BLE001
                icon = QIcon()
        elif kind == "video":
            self._thumbs.request(path, kind)
        self.sizes.setdefault(path, None)
        if icon.isNull():
            icon = QIcon(self._placeholder_icon(kind))
        if len(self.cache) > 400:
            self.cache.clear()
        self.cache[path] = icon
        return icon

    def _on_thumb(self, path: str, img, info: dict) -> None:
        info = dict(info or {})
        kind = str(info.get("kind") or "")
        self._media_info[path] = info
        if img is None or img.isNull():
            return
        dur = int(info.get("duration_ms") or 0)
        pm = QPixmap(150, 150)
        pm.fill(QColor(self.pal["card_bg"]))
        p = QPainter(pm)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        if kind == "video":
            k = min(150 / max(1, img.width()), 150 / max(1, img.height()))
            w2, h2 = max(1, int(img.width() * k)), max(1, int(img.height() * k))
            scaled = img.scaled(w2, h2, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            p.drawImage((150 - w2) // 2, (150 - h2) // 2, scaled)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(10, 14, 18, 170))
            p.drawEllipse(QPointF(75, 75), 16, 16)
            p.setBrush(QColor("#ffffff"))
            p.drawPolygon(QPolygonF([QPointF(70, 67), QPointF(70, 83), QPointF(84, 75)]))
            if dur:
                p.setPen(QColor("#ffffff"))
                p.drawText(pm.rect().adjusted(0, 0, -6, -4), Qt.AlignRight | Qt.AlignBottom, fmt_ms(dur))
            self.sizes[path] = (img.width(), img.height())
        else:
            wv = img.scaled(132, 110, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            p.drawImage((150 - wv.width()) // 2, (150 - wv.height()) // 2, wv)
            if dur:
                p.setPen(QColor(self.pal["muted"]))
                p.drawText(pm.rect().adjusted(0, 0, 0, -6), Qt.AlignHCenter | Qt.AlignBottom, fmt_ms(dur))
            self.sizes[path] = None
        p.end()
        self.cache[path] = QIcon(pm)
        meta: dict = {"duration_ms": dur}
        dims = self.sizes.get(path)
        if kind == "video" and dims:
            meta["w"], meta["h"] = dims
        self._save_thumb_cache(path, kind, pm, meta)
        it = self._find_item(path)
        if it is not None:
            it.setIcon(self.cache[path])
            row = it.data(Qt.UserRole + 1) or {}
            it.setText(self._item_text(row if isinstance(row, dict) else {}))

    def _item_text(self, row: dict) -> str:
        path = str(row.get("path", "") or "")
        star = "★ " if row.get("favorite") else ""
        kind = str(row.get("kind") or "image")
        info = self._media_info.get(path) or {}
        dur = int(info.get("duration_ms") or 0)
        if kind == "video":
            dims = self.sizes.get(path)
            sub = f"{dims[0]} × {dims[1]}" if dims else "视频"
            if dur:
                sub += f" · {fmt_ms(dur)}"
        elif kind == "audio":
            sub = f"音频 · {fmt_ms(dur)}" if dur else "音频"
        else:
            dims = self.sizes.get(path)
            sub = f"{dims[0]} × {dims[1]}" if dims else "图片"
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
        self.status_lbl.setText(f"已设为对比 A：{Path(path).name}，再对同类型的另一项右键「与对比 A 比对」")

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
        ka = str((gallery_index.get_item(self.cfg, a) or {}).get("kind") or "image")
        kb = str((gallery_index.get_item(self.cfg, b) or {}).get("kind") or "image")
        if ka == "video" and kb == "video":
            dlg = _VideoCompareDialog(self.panel, a, b, self.pal)
        elif ka == "image" and kb == "image":
            dlg = _CompareDialog(self.panel, a, b, self.pal)
        else:
            ui.info(self.panel, "无法对比", "只能对比同类型文件：图片与图片，或视频与视频。")
            return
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
            self._after_fs_change([path])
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
        if not ui.confirm(self.panel, "移至回收站", msg, default_yes=True):
            return False
        done = move_paths_to_recycle_bin(todo)
        if done:
            gallery_index.remove_paths(self.cfg, done)
            for p in done:
                self.cache.pop(p, None)
            self._after_fs_change(done)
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

    def _remove_listed(self, paths: list[str]) -> None:
        """删除后直接从列表移除对应项，保持当前滚动位置不回到顶部。"""
        gone = {str(p) for p in paths if p}
        if not gone:
            return
        lst = self.list
        lst.stop_smooth_scroll()
        bar = lst.verticalScrollBar()
        top = bar.value()
        removed = 0
        for i in range(lst.count() - 1, -1, -1):
            it = lst.item(i)
            if str(it.data(Qt.UserRole) or "") in gone:
                lst.takeItem(i)
                removed += 1
        if removed:
            self.st["shown"] = max(0, int(self.st.get("shown") or 0) - removed)
            self.st["offset"] = max(0, int(self.st.get("offset") or 0) - removed)
        bar.setValue(min(top, bar.maximum()))
        if removed and self.st.get("has_more") and bar.maximum() == 0 and not self.st.get("loading"):
            self._load_more()

    def _after_fs_change(self, removed: list[str] | None = None) -> None:
        self._refresh_facets()
        if removed:
            self._remove_listed(removed)
            return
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
        self._media_info.clear()
        self._thumbs.reset()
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
    page = _GalleryPage(app, panel)  # 持有引用，避免定时器与后台桥接被回收
    panel._gallery_page = page
    panel._on_theme_changed = page.apply_theme
