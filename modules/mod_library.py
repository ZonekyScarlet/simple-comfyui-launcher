"""F5 本地模型库统计 + F2 HF 镜像搜索 + F3 下载队列界面。

对外契约：search_file(app, filename) 切到「模型库」页、填入文件名并触发搜索（供 C5 调用）。
"""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import branding, hf_market, ui, workflow
from core.bg import Bg
from core.downloader import DownloadManager

TITLE = "模型库"
ORDER = 3

# 页面实例索引：避免改动 core/app.py，用模块级引用 + panel.destroyed 清理
_STATE: dict[int, object] = {}


def search_file(app, filename: str) -> bool:
    """C5 落点：切换到模型库页并把文件名填入搜索框触发搜索。"""
    page = _STATE.get(id(app))
    if page is None:
        return False
    try:
        for i, pg in enumerate(getattr(app, "pages", []) or []):
            if pg.get("name") == "mod_library" or pg.get("title") == TITLE:
                app.stack.setCurrentIndex(i)
                break
        return bool(page.goto_search(str(filename or "")))  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return False


def _fmt_size(n) -> str:
    try:
        v = float(n or 0)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return "0 B"


def _stat_card(label: str):
    f = ui.card()
    f.setObjectName("PluginStatCard")
    v = QVBoxLayout(f)
    v.setContentsMargins(16, 10, 16, 10)
    v.setSpacing(2)
    name = QLabel(label)
    name.setObjectName("PluginStatLabel")
    val = QLabel("0")
    val.setObjectName("PluginStatValue")
    v.addWidget(name)
    v.addWidget(val)
    return f, val


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setObjectName("PluginTable")
    t.setHorizontalHeaderLabels(headers)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    t.horizontalHeader().setStretchLastSection(True)
    t.setAlternatingRowColors(True)
    return t


def _scan_local(models_root: Path) -> list[dict]:
    """后台执行：统计 models 下每个分类的文件数与容量。"""
    rows: list[dict] = []
    if not models_root.is_dir():
        return rows
    try:
        entries = sorted([p for p in models_root.iterdir() if p.is_dir() and not p.name.startswith(".")],
                         key=lambda p: p.name.lower())
    except OSError:
        return rows
    for cat in entries:
        count, size = 0, 0
        for _cur, dirs, files in os.walk(cat):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
            for fn in files:
                count += 1
                try:
                    size += (Path(_cur) / fn).stat().st_size
                except OSError:
                    pass
        rows.append({"category": cat.name, "count": count, "size": size, "path": str(cat)})
    return rows


class _LibraryPage:
    def __init__(self, app, panel):
        self.app = app
        self.panel = panel
        self.bg = Bg(panel)
        cfg = app.config
        d = cfg.get("defaults", {}) or {}
        self.cfg = cfg
        self.pal = branding.palette_for(branding.theme_key(cfg))
        self.models_root = workflow.models_dir(cfg)
        self.categories = list(workflow.CATEGORIES)
        try:
            n = int((d.get("models", {}) or {}).get("connections", 4) or 4)
        except (TypeError, ValueError):
            n = 4
        self.connections = max(1, min(8, n))
        self.dm = DownloadManager(default_connections=self.connections)
        self.repos: list[dict] = []
        self.files: list[dict] = []
        self.rows: dict[str, dict] = {}
        self.busy = False

        lay = panel.layout()
        lay.setContentsMargins(0, 0, 0, 10)
        lay.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(10)
        tv = QVBoxLayout()
        tv.setSpacing(2)
        title = QLabel(TITLE)
        title.setObjectName("PageTitle")
        tv.addWidget(title)
        sub = QLabel("统计本机模型、搜索 HF 镜像源并多线程下载")
        sub.setObjectName("PageSub")
        tv.addWidget(sub)
        head.addLayout(tv, 1)
        self.mirror_lbl = ui.muted(f"镜像源：{hf_market.mirror(cfg)}")
        head.addWidget(self.mirror_lbl)
        lay.addLayout(head)

        # 四张统计卡
        stats = QHBoxLayout()
        stats.setSpacing(12)
        self.stat_vals: dict[str, QLabel] = {}
        for key, label in (("files", "总文件数"), ("size", "总容量"), ("cats", "分类数"), ("tasks", "下载任务数")):
            card, val = _stat_card(label)
            self.stat_vals[key] = val
            stats.addWidget(card)
        lay.addLayout(stats)

        # 本地模型库
        local_card = ui.card()
        lv = QVBoxLayout(local_card)
        lv.setContentsMargins(14, 12, 14, 12)
        lv.setSpacing(8)
        lr = QHBoxLayout()
        lr.addWidget(ui.h2("本地模型库"))
        lr.addStretch(1)
        scan_btn = QPushButton("重新扫描")
        scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        lr.addWidget(scan_btn)
        lv.addLayout(lr)
        self.local_table = _table(["分类", "文件数", "容量", "路径"])
        self.local_table.setColumnWidth(0, 170)
        self.local_table.setColumnWidth(1, 90)
        self.local_table.setColumnWidth(2, 110)
        self.local_table.setMinimumHeight(150)
        lv.addWidget(self.local_table)
        lay.addWidget(local_card)

        # HF 镜像搜索
        market = ui.card()
        mv = QVBoxLayout(market)
        mv.setContentsMargins(14, 12, 14, 12)
        mv.setSpacing(8)
        mv.addWidget(ui.h2("模型市场（HF 镜像）"))
        sr = QHBoxLayout()
        sr.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("输入模型名或关键词，例如 flux / sd_xl_base_1.0.safetensors")
        self.search_edit.returnPressed.connect(self.on_search)
        sr.addWidget(self.search_edit, 1)
        search_btn = QPushButton("搜索")
        search_btn.setObjectName("PrimaryButton")
        search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        sr.addWidget(search_btn)
        mv.addLayout(sr)
        self.repo_table = _table(["仓库", "下载量", "类型"])
        self.repo_table.setMaximumHeight(140)
        self.repo_table.setColumnWidth(0, 420)
        mv.addWidget(self.repo_table)
        self.file_table = _table(["文件", "大小", "分类"])
        self.file_table.setMaximumHeight(160)
        self.file_table.setColumnWidth(0, 440)
        mv.addWidget(self.file_table)
        ar = QHBoxLayout()
        ar.setSpacing(8)
        ar.addWidget(ui.row_label("保存到", 56))
        self.cat_combo = QComboBox()
        self.cat_combo.addItems(self.categories)
        ar.addWidget(self.cat_combo)
        ar.addWidget(ui.row_label("SHA256", 56))
        self.hash_edit = QLineEdit()
        self.hash_edit.setPlaceholderText("可选，用于校验")
        ar.addWidget(self.hash_edit, 1)
        enqueue_btn = QPushButton("加入下载队列")
        enqueue_btn.setObjectName("RowUpdateBtn")
        enqueue_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ar.addWidget(enqueue_btn)
        mv.addLayout(ar)
        lay.addWidget(market)

        # 下载任务
        tasks = ui.card()
        tv2 = QVBoxLayout(tasks)
        tv2.setContentsMargins(14, 12, 14, 12)
        tv2.setSpacing(6)
        tv2.addWidget(ui.h2("下载任务"))
        self.task_box = QVBoxLayout()
        self.task_box.setSpacing(6)
        tv2.addLayout(self.task_box)
        lay.addWidget(tasks)

        self.status = ui.muted("就绪")
        lay.addWidget(self.status)
        lay.addStretch(1)

        search_btn.clicked.connect(self.on_search)
        scan_btn.clicked.connect(self.on_scan)
        enqueue_btn.clicked.connect(self.on_enqueue)
        self.repo_table.itemSelectionChanged.connect(self.on_repo_selected)
        self.file_table.itemSelectionChanged.connect(self.on_file_selected)
        self.timer = QTimer(panel)
        self.timer.timeout.connect(self.poll_downloads)
        self.timer.start(500)
        self.on_scan()

    # ---------------- 对外 ----------------
    def goto_search(self, filename: str) -> bool:
        self.search_edit.setText(filename)
        self.on_search()
        return True

    def _say(self, text: str) -> None:
        self.status.setText(text)

    # ---------------- 本地扫描 ----------------
    def on_scan(self) -> None:
        if self.busy:
            return
        self._say("正在扫描本地模型库…")
        self.bg.run(lambda: _scan_local(self.models_root), self.after_scan, self.on_error)

    def after_scan(self, rows) -> None:
        data = rows if isinstance(rows, list) else []
        self.local_table.setRowCount(0)
        total_files, total_size = 0, 0
        for r in data:
            i = self.local_table.rowCount()
            self.local_table.insertRow(i)
            for c, key in enumerate(("category", "count", "size", "path")):
                v = r.get(key, "")
                text = _fmt_size(v) if key == "size" else str(v)
                cell = QTableWidgetItem(text)
                self.local_table.setItem(i, c, cell)
            total_files += int(r.get("count") or 0)
            total_size += int(r.get("size") or 0)
        self.stat_vals["files"].setText(str(total_files))
        self.stat_vals["size"].setText(_fmt_size(total_size))
        self.stat_vals["cats"].setText(str(len(data)))
        self.categories = sorted({*self.categories, *[str(r["category"]) for r in data]})
        cur = self.cat_combo.currentText()
        self.cat_combo.clear()
        self.cat_combo.addItems(self.categories)
        if cur in self.categories:
            self.cat_combo.setCurrentText(cur)
        self._say(f"扫描完成：{len(data)} 个分类，{total_files} 个文件，共 {_fmt_size(total_size)}")

    def on_error(self, err) -> None:
        self._say(f"操作失败：{err}")

    # ---------------- 市场搜索 ----------------
    def on_search(self) -> None:
        kw = self.search_edit.text().strip()
        if not kw:
            self._say("请先输入模型名或关键词")
            return
        self._say(f"正在搜索「{kw}」…")
        self.bg.run(lambda: hf_market.search(self.cfg, kw), self.after_search, self.on_error)

    def after_search(self, rows) -> None:
        data = rows if isinstance(rows, list) else []
        if data and isinstance(data[0], dict) and data[0].get("error"):
            self._say(str(data[0]["error"]))
            return
        self.repos = [r for r in data if isinstance(r, dict) and r.get("id")]
        self.repo_table.setRowCount(0)
        for r in self.repos:
            i = self.repo_table.rowCount()
            self.repo_table.insertRow(i)
            for c, key in enumerate(("id", "downloads", "pipeline_tag")):
                self.repo_table.setItem(i, c, QTableWidgetItem(str(r.get(key) or "-")))
        self.file_table.setRowCount(0)
        self.files = []
        self._say(f"找到 {len(self.repos)} 个仓库，点选仓库后列出文件" if self.repos else "没有找到匹配的仓库，换个关键词试试")

    def on_repo_selected(self) -> None:
        row = self.repo_table.currentRow()
        if row < 0 or row >= len(self.repos):
            return
        rid = str(self.repos[row].get("id") or "")
        if not rid:
            return
        self._say(f"正在读取仓库 {rid} 的文件…")
        self.bg.run(lambda: hf_market.list_files(self.cfg, rid), self.after_files, self.on_error)

    def after_files(self, rows) -> None:
        data = rows if isinstance(rows, list) else []
        if data and isinstance(data[0], dict) and data[0].get("error"):
            self._say(str(data[0]["error"]))
            return
        self.files = [r for r in data if isinstance(r, dict) and r.get("filename")]
        self.file_table.setRowCount(0)
        for r in self.files:
            i = self.file_table.rowCount()
            self.file_table.insertRow(i)
            self.file_table.setItem(i, 0, QTableWidgetItem(str(r.get("filename"))))
            self.file_table.setItem(i, 1, QTableWidgetItem(_fmt_size(r.get("size"))))
            self.file_table.setItem(i, 2, QTableWidgetItem(str(r.get("category") or "checkpoints")))
        self._say(f"列出 {len(self.files)} 个文件，选中文件并选择分类后可加入下载队列")

    def on_file_selected(self) -> None:
        row = self.file_table.currentRow()
        if 0 <= row < len(self.files):
            cat = str(self.files[row].get("category") or "checkpoints")
            if cat in self.categories:
                self.cat_combo.setCurrentText(cat)

    # ---------------- 下载队列 ----------------
    def on_enqueue(self) -> None:
        row = self.file_table.currentRow()
        if row < 0 or row >= len(self.files):
            self._say("请先在上方选中一个模型文件")
            return
        f = self.files[row]
        cat = self.cat_combo.currentText().strip() or "checkpoints"
        name = str(f.get("name") or Path(str(f.get("filename"))).name)
        if not name or name.startswith((".", "\\", "/")):
            self._say("文件名不合法，无法下载")
            return
        dest = self.models_root / cat / name
        url = str(f.get("url") or "")
        if not url:
            self._say("该文件没有可用直链")
            return
        sha = self.hash_edit.text().strip() or None
        tid = self.dm.enqueue(url, dest, sha256=sha, connections=self.connections)
        self._add_row(tid, name)
        self._say(f"已加入下载队列：{name}")

    def _add_row(self, tid: str, name: str) -> None:
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        lbl = QLabel(name)
        lbl.setObjectName("Muted")
        lbl.setMinimumWidth(220)
        lbl.setToolTip(name)
        bar = QProgressBar()
        bar.setObjectName("ResBar")
        bar.setRange(0, 100)
        bar.setTextVisible(False)
        bar.setFixedHeight(8)
        info = QLabel("排队中")
        info.setObjectName("Muted")
        info.setMinimumWidth(150)
        cancel = QPushButton("取消")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        retry = QPushButton("重试")
        retry.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(lambda checked=False, t=tid: self.dm.cancel(t))
        retry.clicked.connect(lambda checked=False, t=tid: self.dm.retry(t))
        h.addWidget(lbl, 1)
        h.addWidget(bar, 2)
        h.addWidget(info, 1)
        h.addWidget(cancel)
        h.addWidget(retry)
        self.task_box.addWidget(row)
        self.rows[tid] = {"widget": row, "bar": bar, "info": info, "cancel": cancel, "retry": retry}

    def poll_downloads(self) -> None:
        snaps = self.dm.observe()
        for s in snaps:
            tid = str(s.get("id") or "")
            r = self.rows.get(tid)
            if r is None:
                self._add_row(tid, str(s.get("filename") or tid))
                r = self.rows.get(tid)
            if r is None:
                continue
            bar: QProgressBar = r["bar"]
            info: QLabel = r["info"]
            bar.setValue(int(s.get("progress") or 0))
            st = str(s.get("status") or "")
            text = {
                "queued": "排队中", "running": f"下载中 {s.get('progress')}% · {_fmt_size(s.get('speed'))}/s · {s.get('connections')} 连接",
                "retrying": f"重试中（第 {s.get('attempts')} 次）", "merging": "合并分片中", "verifying": "SHA256 校验中",
                "done": "已完成" + (" · 校验通过" if s.get("verified") else ""),
                "error": f"失败：{s.get('error') or ''}", "canceled": "已取消",
            }.get(st, st)
            info.setText(text)
            info.setToolTip(str(s.get("error") or s.get("dest") or ""))
            r["cancel"].setEnabled(st not in ("done", "canceled", "error"))
            r["retry"].setEnabled(st in ("error", "canceled"))
        self.stat_vals["tasks"].setText(str(len(snaps)))


def register(app, panel) -> None:
    page = _LibraryPage(app, panel)
    _STATE[id(app)] = page
    try:
        app._library_page = page  # noqa: SLF001
    except Exception:  # noqa: BLE001
        pass
    panel.destroyed.connect(lambda: _STATE.pop(id(app), None))
