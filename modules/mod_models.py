"""模型管理：浏览整合包模型、打开目录、添加已有模型、联网下载模型。"""
from __future__ import annotations

import os
import re
import stat
import threading
import time
import urllib.parse
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox,
    QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core import updater

TITLE = "模型管理"
ORDER = 3

# 显示的模型类别（与 ComfyUI/models 下子目录同名）
MODEL_CATEGORIES = [
    "checkpoints", "loras", "vae", "controlnet", "upscale_models",
    "embeddings", "clip", "clip_vision", "unet", "diffusion_models",
]
# 「添加已有模型」可选的目标类别
ADD_CATEGORIES = ["checkpoints", "loras", "vae", "controlnet", "upscale_models", "embeddings"]

_MAX_FILES = 8000
_MAX_DEPTH = 4
_FILE_FILTER = (
    "模型文件 (*.safetensors *.ckpt *.pt *.pth *.bin *.gguf *.sft *.onnx);;所有文件 (*.*)"
)

_TABLE_QSS = """
QTableWidget {
    background: #0f1419;
    alternate-background-color: #131a21;
    color: #e6ebf1;
    border: 1px solid #27303b;
    border-radius: 8px;
    gridline-color: #1d252e;
    selection-background-color: #12271f;
    selection-color: #e6ebf1;
    outline: 0;
}
QTableWidget::item { padding: 3px 8px; border: none; }
QHeaderView::section {
    background: #1c242d;
    color: #8794a5;
    border: none;
    border-bottom: 1px solid #27303b;
    padding: 7px 10px;
    font-size: 12px;
    font-weight: 600;
}
QTableCornerButton::section { background: #1c242d; border: none; }
"""

_PROGRESS_QSS = """
QProgressBar {
    background: #0b0e12;
    border: 1px solid #27303b;
    border-radius: 6px;
    min-height: 16px;
    max-height: 16px;
    text-align: center;
    color: #e6ebf1;
    font-size: 11px;
}
QProgressBar::chunk { background: #00b783; border-radius: 5px; }
"""

_DIALOG_QSS = """
#DownloadDialog { background: #10151b; }
QLabel#DialogHint { color: #8794a5; font-size: 12px; }
"""


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _fmt_size(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "-"
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{int(n)} B"


def _fmt_date(ts: float) -> str:
    try:
        return time.strftime("%Y-%m-%d", time.localtime(ts))
    except (TypeError, ValueError, OSError):
        return "-"


def _fmt_speed(bps: float) -> str:
    if bps >= 1024 ** 2:
        return f"{bps / 1024 ** 2:.1f} MB/s"
    if bps >= 1024:
        return f"{bps / 1024:.0f} KB/s"
    return f"{max(0, int(bps))} B/s"


def _safe_name(name: str) -> str:
    """只保留最后一段文件名并过滤 Windows 非法字符。"""
    s = (name or "").strip()
    if not s:
        return ""
    s = s.replace("\\", "/").split("/")[-1]
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")
    if s in ("", ".", ".."):
        return ""
    return s


def _filename_from_url(url: str) -> str:
    try:
        path = urllib.parse.urlsplit((url or "").strip()).path
    except Exception:  # noqa: BLE001
        path = ""
    seg = path.rstrip("/").split("/")[-1] if path else ""
    return _safe_name(urllib.parse.unquote(seg))


def _models_root(app) -> Path:
    d = (getattr(app, "config", None) or {}).get("defaults", {}) or {}
    base = str(d.get("comfyui_root", "") or "").strip()
    if base:
        return Path(base) / "ComfyUI" / "models"
    return Path("ComfyUI") / "models"


# ---------------------------------------------------------------------------
# 跨线程信号桥（worker 线程只 emit，不碰控件）
# ---------------------------------------------------------------------------

class _Bridge(QObject):
    scan_done = Signal(int, object)          # (generation, result dict)
    task_progress = Signal(float, object, object)  # (percent, done, total)
    task_done = Signal(bool, str)            # (ok, payload / reason)


# ---------------------------------------------------------------------------
# 下载模型对话框
# ---------------------------------------------------------------------------

class _DownloadDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DownloadDialog")
        self.setWindowTitle("下载模型")
        self.setModal(True)
        self.setMinimumWidth(580)
        self.setStyleSheet(_DIALOG_QSS)
        self._url = ""
        self._cat = MODEL_CATEGORIES[0]
        self._name = ""
        self._name_touched = False

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        title = QLabel("从网络下载模型")
        title.setObjectName("H2")
        root.addWidget(title)

        sub = QLabel(
            "粘贴模型文件的直链地址（http:// 或 https:// 开头），选好类别后点「开始下载」。\n"
            "支持断点续传：同名文件下载中断后，再下载一次会自动接着下。"
        )
        sub.setObjectName("DialogHint")
        sub.setWordWrap(True)
        root.addWidget(sub)

        form = QGridLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)
        form.setColumnStretch(1, 1)

        l_url = QLabel("模型 URL")
        l_url.setObjectName("DialogHint")
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://.../model.safetensors")
        self.url_edit.setClearButtonEnabled(True)

        l_cat = QLabel("类别")
        l_cat.setObjectName("DialogHint")
        self.cat_combo = QComboBox()
        self.cat_combo.addItems(MODEL_CATEGORIES)

        l_name = QLabel("保存文件名")
        l_name.setObjectName("DialogHint")
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("默认取地址里的文件名，可修改")

        form.addWidget(l_url, 0, 0)
        form.addWidget(self.url_edit, 0, 1)
        form.addWidget(l_cat, 1, 0)
        form.addWidget(self.cat_combo, 1, 1)
        form.addWidget(l_name, 2, 0)
        form.addWidget(self.name_edit, 2, 1)
        root.addLayout(form)

        tip = QLabel(
            "国内下载慢时：HuggingFace 链接把 huggingface.co 换成 hf-mirror.com；"
            "也可优先用 ModelScope 的模型地址。"
        )
        tip.setObjectName("DialogHint")
        tip.setWordWrap(True)
        root.addWidget(tip)

        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch(1)
        cancel_btn = QPushButton("取消")
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("开始下载")
        ok_btn.setObjectName("PrimaryButton")
        ok_btn.setCursor(Qt.PointingHandCursor)
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_ok)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        root.addLayout(btns)

        self.url_edit.textChanged.connect(self._on_url_changed)
        self.name_edit.textEdited.connect(self._on_name_edited)

    def _on_url_changed(self, text: str) -> None:
        if not self._name_touched:
            self.name_edit.setText(_filename_from_url(text))

    def _on_name_edited(self, _text: str) -> None:
        self._name_touched = True

    def _on_ok(self) -> None:
        url = self.url_edit.text().strip()
        if not url:
            QMessageBox.warning(self, "还缺下载地址", "请先粘贴模型的下载地址（以 http:// 或 https:// 开头）。")
            return
        low = url.lower()
        if not (low.startswith("http://") or low.startswith("https://")):
            QMessageBox.warning(self, "地址格式不对", "下载地址需要以 http:// 或 https:// 开头，请检查后再试。")
            return
        name = _safe_name(self.name_edit.text()) or _filename_from_url(url)
        if not name:
            name = "model.bin"
        self._url = url
        self._cat = self.cat_combo.currentText() or MODEL_CATEGORIES[0]
        self._name = name
        self.accept()

    def values(self) -> tuple[str, str, str]:
        return self._url, self._cat, self._name


# ---------------------------------------------------------------------------
# 页面控制器
# ---------------------------------------------------------------------------

class _ModelsPage(QObject):
    def __init__(self, app, panel):
        super().__init__(panel)
        self.app = app
        self.panel = panel

        self._items: list[tuple[str, str, int, float]] = []
        self._root_exists = False
        self._truncated = False
        self._scan_gen = 0

        self._busy = False
        self._task_kind = ""
        self._cancel_event: threading.Event | None = None
        self._speed_t0 = 0.0
        self._speed_b0 = 0
        self._speed_bps = 0.0

        self._bridge = _Bridge(self)
        self._bridge.scan_done.connect(self._on_scan_done)
        self._bridge.task_progress.connect(self._on_task_progress)
        self._bridge.task_done.connect(self._on_task_done)

        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        lay = self.panel.layout()

        title = QLabel("模型管理")
        title.setObjectName("PageTitle")
        lay.addWidget(title)

        sub = QLabel("查看整合包里的模型文件，把已有的模型添加进来，或直接联网下载")
        sub.setObjectName("PageSub")
        sub.setWordWrap(True)
        lay.addWidget(sub)

        # ---------- 工具条 ----------
        bar = QFrame()
        bar.setObjectName("Card")
        bl = QVBoxLayout(bar)
        bl.setContentsMargins(20, 14, 20, 14)
        bl.setSpacing(10)

        row = QHBoxLayout()
        row.setSpacing(8)
        cat_lbl = QLabel("类别")
        cat_lbl.setObjectName("Muted")
        self.cat_combo = QComboBox()
        self.cat_combo.setMinimumWidth(170)
        self.cat_combo.addItem("全部类别", "")
        self.cat_combo.currentIndexChanged.connect(self._on_cat_changed)
        row.addWidget(cat_lbl)
        row.addWidget(self.cat_combo)
        row.addSpacing(6)

        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        self.refresh_btn.setToolTip("重新读取模型目录里的文件")
        self.refresh_btn.clicked.connect(self.refresh)
        row.addWidget(self.refresh_btn)

        self.open_btn = QPushButton("打开模型目录")
        self.open_btn.setCursor(Qt.PointingHandCursor)
        self.open_btn.setToolTip("在文件资源管理器中打开模型文件夹")
        self.open_btn.clicked.connect(self._open_dir)
        row.addWidget(self.open_btn)

        self.add_btn = QPushButton("添加已有模型…")
        self.add_btn.setCursor(Qt.PointingHandCursor)
        self.add_btn.setToolTip("把电脑里已有的模型文件复制到整合包的模型目录")
        self.add_btn.clicked.connect(self._add_existing)
        row.addWidget(self.add_btn)

        self.dl_btn = QPushButton("下载模型…")
        self.dl_btn.setCursor(Qt.PointingHandCursor)
        self.dl_btn.setToolTip("粘贴下载地址，把模型直接下载到模型目录")
        self.dl_btn.clicked.connect(self._download_model)
        row.addWidget(self.dl_btn)
        row.addStretch(1)
        bl.addLayout(row)

        self.path_label = QLabel("模型目录位置：-")
        self.path_label.setObjectName("Muted")
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bl.addWidget(self.path_label)
        lay.addWidget(bar)

        # ---------- 列表 ----------
        list_card = QFrame()
        list_card.setObjectName("Card")
        ll = QVBoxLayout(list_card)
        ll.setContentsMargins(20, 14, 20, 16)
        ll.setSpacing(10)

        head = QHBoxLayout()
        h2 = QLabel("模型文件")
        h2.setObjectName("H2")
        head.addWidget(h2)
        head.addStretch(1)
        self.summary = QLabel("正在读取…")
        self.summary.setObjectName("Muted")
        head.addWidget(self.summary)
        ll.addLayout(head)

        self.empty_label = QLabel("暂无模型")
        self.empty_label.setObjectName("Muted")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setMinimumHeight(160)
        self.empty_label.setVisible(False)
        ll.addWidget(self.empty_label)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["类别", "文件", "大小", "修改日期"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setStyleSheet(_TABLE_QSS)
        hh = self.table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(0, QHeaderView.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.Fixed)
        hh.setSectionResizeMode(3, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 140)
        self.table.setColumnWidth(2, 100)
        self.table.setColumnWidth(3, 110)
        ll.addWidget(self.table, 1)
        lay.addWidget(list_card, 1)

        # ---------- 进度卡片（默认隐藏） ----------
        self.prog_card = QFrame()
        self.prog_card.setObjectName("Card")
        self.prog_card.setVisible(False)
        pl = QVBoxLayout(self.prog_card)
        pl.setContentsMargins(20, 12, 20, 12)
        pl.setSpacing(8)

        prow = QHBoxLayout()
        prow.setSpacing(10)
        self.prog_title = QLabel("正在下载模型…")
        self.prog_title.setObjectName("H2")
        self.prog_title.setWordWrap(True)
        prow.addWidget(self.prog_title, 1)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setCursor(Qt.PointingHandCursor)
        self.cancel_btn.clicked.connect(self._cancel_task)
        prow.addWidget(self.cancel_btn)
        pl.addLayout(prow)

        self.prog_bar = QProgressBar()
        self.prog_bar.setStyleSheet(_PROGRESS_QSS)
        self.prog_bar.setRange(0, 0)
        self.prog_bar.setTextVisible(True)
        pl.addWidget(self.prog_bar)

        self.prog_detail = QLabel("正在准备…")
        self.prog_detail.setObjectName("Muted")
        self.prog_detail.setWordWrap(True)
        pl.addWidget(self.prog_detail)
        lay.addWidget(self.prog_card)

        # ---------- 底部提示 ----------
        tip = QLabel(
            "国内下载慢时：HuggingFace 链接把 huggingface.co 换成 hf-mirror.com；"
            "也可优先用 ModelScope 的模型地址"
        )
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        lay.addWidget(tip)

    # ------------------------------------------------------------- 扫描逻辑
    def _root(self) -> Path:
        return _models_root(self.app)

    def refresh(self) -> None:
        self._scan_gen += 1
        gen = self._scan_gen
        root = self._root()
        self.path_label.setText(f"模型目录位置：{root}")
        self.summary.setText("正在读取…")
        threading.Thread(
            target=self._scan_worker, args=(gen, str(root)), daemon=True
        ).start()

    def _scan_worker(self, gen: int, root_str: str) -> None:
        res = {"exists": False, "items": [], "cats": [], "truncated": False}
        try:
            root = Path(root_str)
            if root.is_dir():
                res["exists"] = True
                items: list[tuple[str, str, int, float]] = []
                cats: list[str] = []
                truncated = False
                for cat in MODEL_CATEGORIES:
                    cdir = root / cat
                    if not cdir.is_dir():
                        continue
                    cats.append(cat)
                    for dirpath, dirnames, filenames in os.walk(cdir):
                        dp = Path(dirpath)
                        try:
                            depth = len(dp.relative_to(cdir).parts)
                        except ValueError:
                            depth = 0
                        if depth >= _MAX_DEPTH:
                            dirnames[:] = []
                        else:
                            dirnames[:] = sorted(
                                d for d in dirnames
                                if not d.startswith(".") and d != "__pycache__"
                            )
                        for fn in sorted(filenames):
                            low = fn.lower()
                            if fn.startswith(".") or low.endswith((".part", ".tmp")):
                                continue
                            fp = dp / fn
                            try:
                                st = fp.stat()
                                if not stat.S_ISREG(st.st_mode):
                                    continue
                                rel = fp.relative_to(cdir).as_posix()
                            except (OSError, ValueError):
                                continue
                            items.append((cat, rel, int(st.st_size), float(st.st_mtime)))
                            if len(items) >= _MAX_FILES:
                                truncated = True
                                break
                        if truncated:
                            break
                    if truncated:
                        break
                res["items"] = items
                res["cats"] = cats
                res["truncated"] = truncated
        except Exception:  # noqa: BLE001 - 扫描失败按空目录处理，不向用户抛 traceback
            res = {"exists": False, "items": [], "cats": [], "truncated": False}
        self._bridge.scan_done.emit(gen, res)

    def _on_scan_done(self, gen: int, res: dict) -> None:
        if gen != self._scan_gen:
            return
        res = res or {}
        self._root_exists = bool(res.get("exists"))
        self._items = list(res.get("items") or [])
        self._truncated = bool(res.get("truncated"))
        cats = list(res.get("cats") or [])

        cur = self.cat_combo.currentData() or ""
        self.cat_combo.blockSignals(True)
        self.cat_combo.clear()
        self.cat_combo.addItem("全部类别", "")
        for c in cats:
            self.cat_combo.addItem(c, c)
        idx = self.cat_combo.findData(cur)
        self.cat_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.cat_combo.blockSignals(False)

        self.path_label.setText(f"模型目录位置：{self._root()}")
        self._apply_filter()

    def _on_cat_changed(self, _idx: int) -> None:
        self._apply_filter()

    def _apply_filter(self) -> None:
        cat = self.cat_combo.currentData() or ""
        root = self._root()

        if not self._root_exists:
            self.table.setRowCount(0)
            self.table.setVisible(False)
            self.empty_label.setText(
                f"未找到模型目录：\n{root}\n\n"
                "请先启动一次 ComfyUI（会自动创建），或手动新建这个文件夹后点「刷新」。"
            )
            self.empty_label.setVisible(True)
            self.summary.setText("未找到模型目录")
            return

        rows = [it for it in self._items if not cat or it[0] == cat]
        self.table.setColumnHidden(0, bool(cat))
        if not rows:
            self.table.setRowCount(0)
            self.table.setVisible(False)
            self.empty_label.setText("暂无模型")
            self.empty_label.setVisible(True)
            self.summary.setText("共 0 个文件 · 暂无模型")
            return

        self.table.setUpdatesEnabled(False)
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        for r, (c, rel, size, mtime) in enumerate(rows):
            it0 = QTableWidgetItem(c)
            it0.setToolTip(c)
            it1 = QTableWidgetItem(rel)
            it1.setToolTip(f"{c}/{rel}")
            it2 = QTableWidgetItem(_fmt_size(size))
            it2.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            it3 = QTableWidgetItem(_fmt_date(mtime))
            it3.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(r, 0, it0)
            self.table.setItem(r, 1, it1)
            self.table.setItem(r, 2, it2)
            self.table.setItem(r, 3, it3)
        self.table.setUpdatesEnabled(True)
        self.table.setVisible(True)
        self.empty_label.setVisible(False)

        total = sum(x[2] for x in rows)
        summary = f"共 {len(rows)} 个文件 · 合计 {_fmt_size(total)}"
        if self._truncated and len(self._items) >= _MAX_FILES:
            summary += f"（最多显示前 {_MAX_FILES} 个）"
        self.summary.setText(summary)

    # ------------------------------------------------------------ 打开目录
    def _open_dir(self) -> None:
        root = self._root()
        if not root.exists():
            QMessageBox.information(
                self.panel,
                "还没有模型目录",
                f"没有找到模型目录：\n{root}\n\n"
                "请先启动一次 ComfyUI，它会自动创建；也可以手动新建这个文件夹。",
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    # ------------------------------------------------------- 添加已有模型
    def _add_existing(self) -> None:
        if self._busy:
            return
        root = self._root()
        start_dir = str(root) if root.exists() else str(Path.home())
        files, _ = QFileDialog.getOpenFileNames(
            self.panel, "选择要添加的模型文件", start_dir, _FILE_FILTER
        )
        if not files:
            return
        cat, ok = QInputDialog.getItem(
            self.panel,
            "选择目标类别",
            "要把选中的模型放到哪个文件夹？",
            ADD_CATEGORIES,
            0,
            False,
        )
        if not ok or not cat:
            return
        dest_dir = root / cat
        tasks: list[tuple[str, str]] = []
        for f in files:
            src = Path(f)
            if not src.is_file():
                continue
            dst = dest_dir / src.name
            if dst.exists():
                try:
                    cur_sz = dst.stat().st_size
                    new_sz = src.stat().st_size
                except OSError:
                    cur_sz = new_sz = 0
                box = QMessageBox(self.panel)
                box.setIcon(QMessageBox.Question)
                box.setWindowTitle("已有同名文件")
                box.setText(f"{cat} 里已经有一个同名文件：\n{src.name}")
                box.setInformativeText(
                    f"现有文件 {_fmt_size(cur_sz)}，要添加的文件 {_fmt_size(new_sz)}。\n要覆盖它吗？"
                )
                yes_btn = box.addButton("覆盖", QMessageBox.YesRole)
                skip_btn = box.addButton("跳过这个", QMessageBox.NoRole)
                cancel_btn = box.addButton("取消全部", QMessageBox.RejectRole)
                box.setDefaultButton(skip_btn)
                box.exec()
                clicked = box.clickedButton()
                if clicked is cancel_btn:
                    return
                if clicked is not yes_btn:
                    continue
            tasks.append((str(src), str(dst)))

        if not tasks:
            self.prog_card.setVisible(True)
            self.prog_title.setText("没有需要添加的文件")
            self.prog_detail.setText("同名文件都选择了跳过，模型目录没有变化。")
            self.prog_bar.setRange(0, 100)
            self.prog_bar.setValue(0)
            self.prog_bar.setFormat("")
            self.cancel_btn.setVisible(False)
            return

        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            QMessageBox.warning(
                self.panel,
                "无法创建文件夹",
                f"无法创建目标文件夹：\n{dest_dir}\n\n请检查磁盘空间或文件夹权限。",
            )
            return

        self._start_task(
            "copy",
            "正在添加模型…",
            f"准备复制 {len(tasks)} 个文件到 {cat}",
            lambda bridge, ev: self._copy_worker(tasks, bridge, ev),
        )

    def _copy_worker(self, tasks: list[tuple[str, str]], bridge: _Bridge, ev: threading.Event) -> None:
        total_all = 0
        for src, _dst in tasks:
            try:
                total_all += os.path.getsize(src)
            except OSError:
                pass
        done_base = 0
        ok_count = 0
        for src, dst in tasks:
            dst_p = Path(dst)
            part = dst_p.with_name(dst_p.name + ".part")
            try:
                size = os.path.getsize(src)
                copied = 0
                with open(src, "rb") as fi, open(part, "wb") as fo:
                    while True:
                        if ev.is_set():
                            raise updater.DownloadCancelled()
                        buf = fi.read(2 * 1024 * 1024)
                        if not buf:
                            break
                        fo.write(buf)
                        copied += len(buf)
                        done = done_base + copied
                        total = max(total_all, done)
                        pct = done * 100.0 / total if total > 0 else 0.0
                        bridge.task_progress.emit(float(min(pct, 100.0)), int(done), int(total))
                if ev.is_set():
                    raise updater.DownloadCancelled()
                os.replace(part, dst_p)
                ok_count += 1
                done_base += size
            except updater.DownloadCancelled:
                try:
                    part.unlink()
                except OSError:
                    pass
                bridge.task_done.emit(False, "cancelled")
                return
            except Exception:  # noqa: BLE001
                try:
                    part.unlink()
                except OSError:
                    pass
                bridge.task_done.emit(False, f"copy_failed:{ok_count}")
                return
        bridge.task_done.emit(True, str(ok_count))

    # ----------------------------------------------------------- 下载模型
    def _download_model(self) -> None:
        if self._busy:
            return
        dlg = _DownloadDialog(self.panel)
        if dlg.exec() != QDialog.Accepted:
            return
        url, cat, fname = dlg.values()
        if not url or not cat or not fname:
            return
        dest_dir = self._root() / cat
        final = dest_dir / fname
        if final.exists():
            try:
                sz = final.stat().st_size
            except OSError:
                sz = 0
            ret = QMessageBox.question(
                self.panel,
                "已有同名文件",
                f"{cat} 里已经存在同名文件：\n{fname}（{_fmt_size(sz)}）\n\n"
                "继续下载会覆盖它，要继续吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ret != QMessageBox.Yes:
                return
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            QMessageBox.warning(
                self.panel,
                "无法创建文件夹",
                f"无法创建目标文件夹：\n{dest_dir}\n\n请检查磁盘空间或文件夹权限。",
            )
            return
        self._start_task(
            "download",
            "正在下载模型…",
            f"准备下载：{fname}  →  {cat}",
            lambda bridge, ev: self._download_worker(url, str(dest_dir), fname, bridge, ev),
        )

    def _download_worker(self, url: str, dest_dir: str, filename: str, bridge: _Bridge, ev: threading.Event) -> None:
        try:
            path = updater.download_file(
                url,
                dest_dir,
                filename=filename,
                progress=lambda pct, done, total: bridge.task_progress.emit(
                    float(pct), int(done), int(total)
                ),
                cancel_event=ev,
            )
            bridge.task_done.emit(True, path)
        except updater.DownloadCancelled:
            bridge.task_done.emit(False, "cancelled")
        except Exception:  # noqa: BLE001 - 不把 traceback 暴露给学生
            bridge.task_done.emit(False, "download_failed")

    # ------------------------------------------------------------ 任务控制
    def _start_task(self, kind: str, title: str, detail: str, target) -> None:
        self._busy = True
        self._task_kind = kind
        self._cancel_event = threading.Event()
        self._speed_t0 = 0.0
        self._speed_b0 = 0
        self._speed_bps = 0.0

        self.prog_card.setVisible(True)
        self.prog_title.setText(title)
        self.prog_detail.setText(detail)
        self.prog_bar.setRange(0, 0)
        self.prog_bar.setFormat("")
        self.cancel_btn.setVisible(True)
        self.cancel_btn.setEnabled(True)
        self.cancel_btn.setText("取消")
        self.dl_btn.setEnabled(False)
        self.add_btn.setEnabled(False)
        self.refresh_btn.setEnabled(False)

        ev = self._cancel_event
        threading.Thread(target=target, args=(self._bridge, ev), daemon=True).start()

    def _cancel_task(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self.cancel_btn.setEnabled(False)
            self.cancel_btn.setText("正在取消…")
            self.prog_title.setText("正在取消，请稍候…")

    def _on_task_progress(self, pct, done, total) -> None:
        done = int(done)
        total = int(total)
        now = time.monotonic()
        if self._speed_t0 <= 0:
            self._speed_t0 = now
            self._speed_b0 = done
        else:
            dt = now - self._speed_t0
            if dt >= 0.5:
                inst = max(0.0, (done - self._speed_b0) / dt)
                self._speed_bps = inst if self._speed_bps <= 0 else self._speed_bps * 0.6 + inst * 0.4
                self._speed_t0 = now
                self._speed_b0 = done

        verb = "已下载" if self._task_kind == "download" else "已复制"
        if total > 0:
            val = max(0, min(100, int(pct)))
            self.prog_bar.setRange(0, 100)
            self.prog_bar.setValue(val)
            self.prog_bar.setFormat(f"{val}%")
            parts = [f"{verb} {_fmt_size(done)} / {_fmt_size(total)}"]
        else:
            self.prog_bar.setRange(0, 0)
            self.prog_bar.setFormat("")
            parts = [f"{verb} {_fmt_size(done)}"]
        if self._speed_bps > 0:
            parts.append(_fmt_speed(self._speed_bps))
        self.prog_detail.setText(" · ".join(parts))

    def _on_task_done(self, ok: bool, payload: str) -> None:
        kind = self._task_kind
        self._busy = False
        self._task_kind = ""
        self._cancel_event = None
        self.dl_btn.setEnabled(True)
        self.add_btn.setEnabled(True)
        self.refresh_btn.setEnabled(True)
        self.cancel_btn.setVisible(False)

        if kind == "download":
            if ok:
                p = Path(payload)
                self.prog_card.setVisible(True)
                self.prog_title.setText("下载完成")
                self.prog_bar.setRange(0, 100)
                self.prog_bar.setValue(100)
                self.prog_bar.setFormat("100%")
                try:
                    size = p.stat().st_size
                except OSError:
                    size = 0
                self.prog_detail.setText(f"已保存：{p}（{_fmt_size(size)}）")
                self.refresh()
                QMessageBox.information(self.panel, "下载完成", f"模型已下载到：\n{p}")
            elif payload == "cancelled":
                self.prog_title.setText("已取消下载")
                self.prog_bar.setRange(0, 100)
                self.prog_bar.setValue(0)
                self.prog_bar.setFormat("")
                self.prog_detail.setText("已取消下载，未完成的临时文件已清理。")
            else:
                self.prog_title.setText("下载失败")
                self.prog_bar.setRange(0, 100)
                self.prog_bar.setValue(0)
                self.prog_bar.setFormat("")
                self.prog_detail.setText("下载失败，请检查网络或换个镜像地址。")
                QMessageBox.warning(
                    self.panel,
                    "下载失败",
                    "下载失败，请检查网络或换个镜像地址。\n\n"
                    "小提示：HuggingFace 链接可把 huggingface.co 换成 hf-mirror.com 再试；"
                    "已下载的部分会保留，重试时自动续传。",
                )
            return

        # kind == "copy"
        if ok:
            try:
                cnt = int(payload)
            except (TypeError, ValueError):
                cnt = 0
            self.prog_card.setVisible(False)
            self.refresh()
            QMessageBox.information(self.panel, "添加完成", f"已添加 {cnt} 个模型文件到模型目录。")
        elif payload == "cancelled":
            self.prog_title.setText("已取消添加")
            self.prog_bar.setRange(0, 100)
            self.prog_bar.setValue(0)
            self.prog_bar.setFormat("")
            self.prog_detail.setText("已取消，未完成的文件已清理。")
            self.refresh()
        else:
            self.prog_title.setText("添加失败")
            self.prog_bar.setRange(0, 100)
            self.prog_bar.setValue(0)
            self.prog_bar.setFormat("")
            self.prog_detail.setText("添加失败，请检查磁盘空间或文件是否被占用。")
            self.refresh()
            QMessageBox.warning(
                self.panel,
                "添加失败",
                "添加失败，请检查磁盘空间是否充足，或目标文件是否正被其它程序占用。",
            )


def register(app, panel) -> None:
    ctrl = _ModelsPage(app, panel)
    panel._models_ctrl = ctrl
    app.models_page = ctrl
