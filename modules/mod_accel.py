"""加速组件：预编译轮子自动匹配、常用组件内置管理与装完一键启用。"""
from __future__ import annotations

from collections import deque

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import accel, branding, config, plugin, ui
from core.bg import Bg

TITLE = "加速组件"
ORDER = 9
_HEADERS = ["", "组件", "当前版本", "匹配到的轮子", "匹配状态", "启用"]


class _AccelPage:
    def __init__(self, app, panel):
        self.app = app
        self.panel = panel
        self.cfg = app.config
        self.pal = branding.palette_for(branding.theme_key(self.cfg))
        self.bg = Bg(panel)
        self.st: dict = {"rows": [], "installed": {}, "busy": False, "installing": False}
        self.holder: dict = {"proc": None, "killed": False}
        self.lines: deque[str] = deque()
        self._stat_refs: list[tuple[QLabel, QLabel, str]] = []
        self._build()
        self._poll = QTimer(panel)
        self._poll.timeout.connect(self._drain_log)
        self._poll.start(150)
        plugin.on_first_show(panel, self.refresh)

    # ---------------- 界面 ----------------
    def _stat_card(self, parent: QHBoxLayout, label: str, color_key: str) -> QLabel:
        color = self.pal.get(color_key, self.pal["primary"])
        box = QFrame()
        box.setObjectName("PluginStatCard")
        v = QVBoxLayout(box)
        v.setContentsMargins(16, 12, 16, 12)
        v.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(8)
        dot = QLabel()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f"background: {color}; border-radius: 4px;")
        lbl = QLabel(label)
        lbl.setObjectName("PluginStatLabel")
        top.addWidget(dot)
        top.addWidget(lbl)
        top.addStretch(1)
        v.addLayout(top)
        val = QLabel("0")
        val.setObjectName("PluginStatValue")
        val.setStyleSheet(f"color: {color}; font-size: 23px; font-weight: 700;")
        v.addWidget(val)
        parent.addWidget(box, 1)
        self._stat_refs.append((dot, val, color_key))
        return val

    def apply_theme(self) -> None:
        self.pal = branding.palette_for(branding.theme_key(self.cfg))
        for dot, val, key in self._stat_refs:
            color = self.pal.get(key, self.pal["primary"])
            dot.setStyleSheet(f"background: {color}; border-radius: 4px;")
            val.setStyleSheet(f"color: {color}; font-size: 23px; font-weight: 700;")

    def _build(self) -> None:
        lay = self.panel.layout()
        head_row = QHBoxLayout()
        head_v = QVBoxLayout()
        head_v.setSpacing(2)
        title = QLabel(TITLE)
        title.setObjectName("PageTitle")
        sub = QLabel("自动按 Python / Torch / CUDA 匹配预编译轮子，装完可一键启用加速参数")
        sub.setObjectName("PageSub")
        head_v.addWidget(title)
        head_v.addWidget(sub)
        head_row.addLayout(head_v)
        head_row.addStretch(1)
        self.refresh_btn = QPushButton("刷新检测")
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        head_row.addWidget(self.refresh_btn)
        lay.addLayout(head_row)

        stats = QHBoxLayout()
        stats.setSpacing(12)
        self.stat_installed = self._stat_card(stats, "已装组件", "primary")
        self.stat_matched = self._stat_card(stats, "可匹配轮子", "success")
        self.stat_enabled = self._stat_card(stats, "已启用", "muted")
        lay.addLayout(stats)

        act = QHBoxLayout()
        act.setSpacing(8)
        self.install_btn = QPushButton("安装/修复所选")
        self.install_btn.setObjectName("CompactPrimary")
        self.force_btn = QPushButton("强制重装")
        self.abort_btn = QPushButton("强行终止")
        self.abort_btn.setObjectName("CompactStopButton")
        self.abort_btn.setEnabled(False)
        self.install_btn.setToolTip("先用主 PyPI 镜像，失败自动切备用镜像与默认源")
        self.force_btn.setToolTip("重新安装所选组件，覆盖已安装版本")
        self.abort_btn.setToolTip("终止正在进行的安装任务")
        self.xformers_chk = QCheckBox("同时安装 xformers")
        self.xformers_chk.setToolTip("安装时把与 Torch/CUDA 配套的 xformers 一起装上")
        for b in (self.install_btn, self.force_btn, self.abort_btn):
            b.setCursor(Qt.PointingHandCursor)
            act.addWidget(b)
        act.addWidget(self.xformers_chk)
        act.addStretch(1)
        self.env_lbl = ui.muted("环境检测中…")
        act.addWidget(self.env_lbl)
        lay.addLayout(act)

        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setObjectName("VersionsTable")
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 34)
        self.table.setColumnWidth(5, 60)
        lay.addWidget(self.table, 1)

        log_head = QHBoxLayout()
        log_head.addWidget(ui.h2("安装日志"))
        log_head.addStretch(1)
        self.status_lbl = ui.muted("就绪")
        log_head.addWidget(self.status_lbl)
        lay.addLayout(log_head)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.log.setFixedHeight(140)
        self.log.setPlaceholderText("安装日志会实时显示在这里")
        lay.addWidget(self.log)

        self.refresh_btn.clicked.connect(self.refresh)
        self.install_btn.clicked.connect(lambda: self._install(False))
        self.force_btn.clicked.connect(lambda: self._install(True))
        self.abort_btn.clicked.connect(self._abort)
        self._apply_enabled()

    def _apply_enabled(self) -> None:
        busy = self.st["busy"] or self.st["installing"]
        self.refresh_btn.setEnabled(not busy)
        self.install_btn.setEnabled(not busy)
        self.force_btn.setEnabled(not busy)
        self.abort_btn.setEnabled(bool(self.st["installing"]))

    def _set_status(self, text: str) -> None:
        self.status_lbl.setText(text)

    # ---------------- 检测与表格 ----------------
    def on_root_changed(self) -> None:
        if self.st["busy"] or self.st["installing"]:
            return
        self.refresh()

    def refresh(self) -> None:
        if self.st["busy"] or self.st["installing"]:
            return
        self.st["busy"] = True
        self._apply_enabled()
        self._set_status("正在检测 Python / Torch / CUDA 与已安装组件…")
        self.bg.run(self._detect, self._after_detect, self._on_error)

    def _detect(self) -> dict:
        return {"rows": accel.match_wheels(self.cfg), "installed": accel.detect_installed(self.cfg)}

    def _on_error(self, err: str) -> None:
        self.st["busy"] = False
        self.st["installing"] = False
        self._apply_enabled()
        self._set_status(f"操作失败：{err}")

    def _after_detect(self, res: dict) -> None:
        self.st["busy"] = False
        self._apply_enabled()
        rows = res.get("rows") or []
        installed = res.get("installed") or {}
        self.st["rows"] = rows
        self.st["installed"] = installed
        env = (rows[0].get("env") if rows else {}) or {}
        self.env_lbl.setText(
            f"Python {env.get('py', '?')} · Torch {env.get('torch_full') or '未检测'} · CUDA {env.get('cuda') or '未检测'}"
        )
        enabled = ((self.cfg.get("defaults", {}) or {}).get("accel", {}) or {}).get("enabled", {}) or {}
        self.table.setRowCount(0)
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            name = str(row.get("name", "") or "")
            info = installed.get(name, {}) or {}
            c0 = QTableWidgetItem()
            c0.setFlags(c0.flags() | Qt.ItemIsUserCheckable)
            c0.setCheckState(Qt.Unchecked)
            c0.setData(Qt.UserRole, name)
            self.table.setItem(i, 0, c0)
            c1 = QTableWidgetItem(name)
            c1.setToolTip(f"{name}\n{row.get('desc', '')}")
            self.table.setItem(i, 1, c1)
            self.table.setItem(i, 2, QTableWidgetItem(f"已装 {info['version']}" if info.get("installed") else "未安装"))
            wheel = str(row.get("wheel", "") or "")
            c3 = QTableWidgetItem(wheel or "按包名从镜像安装")
            c3.setToolTip(str(row.get("url", "") or "") or wheel or "PyPI 主备源")
            self.table.setItem(i, 3, c3)
            c4 = QTableWidgetItem("匹配" if row.get("match") else "不匹配")
            c4.setToolTip(str(row.get("reason", "") or ""))
            self.table.setItem(i, 4, c4)
            chk = QCheckBox()
            chk.blockSignals(True)  # 回填状态不应触发配置写入
            chk.setChecked(bool(enabled.get(name)))
            chk.blockSignals(False)
            chk.setToolTip("打开后写入配置，重启 ComfyUI 后生效")
            chk.toggled.connect(lambda checked, n=name: self._on_toggle(n, checked))
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.addStretch(1)
            hl.addWidget(chk)
            hl.addStretch(1)
            self.table.setCellWidget(i, 5, holder)
        self._update_stats()
        self._set_status(f"检测完成，共 {len(rows)} 个常用加速组件")

    def _update_stats(self) -> None:
        rows = self.st["rows"]
        installed = self.st["installed"]
        enabled = ((self.cfg.get("defaults", {}) or {}).get("accel", {}) or {}).get("enabled", {}) or {}
        self.stat_installed.setText(str(sum(1 for r in rows if (installed.get(r.get("name"), {}) or {}).get("installed"))))
        self.stat_matched.setText(str(sum(1 for r in rows if r.get("match"))))
        self.stat_enabled.setText(str(sum(1 for n, v in enabled.items() if v)))

    def _on_toggle(self, name: str, checked: bool) -> None:
        ac = self.cfg.setdefault("defaults", {}).setdefault("accel", {})
        en = ac.setdefault("enabled", {})
        en[name] = bool(checked)
        try:
            config.save_config(self.cfg)
        except Exception as e:  # noqa: BLE001
            self._set_status(f"保存失败：{e}")
            return
        self._update_stats()
        self._set_status(f"已保存「{name}」启用状态，重启 ComfyUI 后生效")

    # ---------------- 安装 ----------------
    def _selected(self) -> list[str]:
        out: list[str] = []
        for i in range(self.table.rowCount()):
            item = self.table.item(i, 0)
            if item is not None and item.checkState() == Qt.Checked:
                out.append(str(item.data(Qt.UserRole) or ""))
        return [x for x in out if x]

    def _install(self, force: bool) -> None:
        if self.st["installing"] or self.st["busy"]:
            return
        names = self._selected()
        if self.xformers_chk.isChecked() and "xformers" not in names:
            names.append("xformers")
        if not names:
            QMessageBox.information(self.panel, "提示", "请先在表格第一列勾选要安装或修复的组件。")
            return
        items = [{**r, "holder": self.holder} for r in self.st["rows"] if r.get("name") in names]
        if not items:
            return
        self.st["installing"] = True
        self.holder["killed"] = False
        self._apply_enabled()
        self._set_status("正在安装，可点「强行终止」中止…")
        self.bg.run(lambda: self._do_install(items, force), self._after_install, self._on_error)

    def _do_install(self, items: list[dict], force: bool) -> list[tuple[str, dict]]:
        out: list[tuple[str, dict]] = []
        for item in items:
            if self.holder.get("killed"):
                break
            name = str(item.get("name", ""))
            self.lines.append(f"===== 开始安装 {name} =====")
            res = accel.install_wheel(self.cfg, item, progress=self.lines.append, force=force)
            out.append((name, res))
        return out

    def _after_install(self, results: list[tuple[str, dict]]) -> None:
        self.st["installing"] = False
        self._apply_enabled()
        ok = sum(1 for _, r in results if r.get("ok"))
        self._set_status(f"安装结束：成功 {ok}/{len(results)}，重启 ComfyUI 后生效")
        for name, res in results:
            self.log.appendPlainText(f"===== {name}：{res.get('message', '')} =====")
        self.refresh()

    def _abort(self) -> None:
        if not self.st["installing"]:
            return
        self._set_status("正在终止安装…")
        accel.abort_install(self.holder)

    def _drain_log(self) -> None:
        for _ in range(200):
            if not self.lines:
                break
            try:
                self.log.appendPlainText(self.lines.popleft())
            except IndexError:
                break


def register(app, panel) -> None:
    page = _AccelPage(app, panel)  # 持有引用，避免后台任务与定时器被回收
    panel._accel_page = page
    panel._on_theme_changed = page.apply_theme
    panel._on_root_changed = page.on_root_changed
