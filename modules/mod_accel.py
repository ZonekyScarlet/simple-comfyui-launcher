"""加速组件：预编译轮子自动匹配、常用组件内置管理与装完一键启用。"""
from __future__ import annotations

from collections import deque

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from core import accel, branding, changelog, config, plugin, ui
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
        self._build()
        self._poll = QTimer(panel)
        self._poll.timeout.connect(self._drain_log)
        self._poll.start(150)
        plugin.on_first_show(panel, self.refresh)

    # ---------------- 界面 ----------------
    def apply_theme(self) -> None:
        self.pal = branding.palette_for(branding.theme_key(self.cfg))

    def _build(self) -> None:
        lay = self.panel.layout()
        head_row = QHBoxLayout()
        head_row.setSpacing(10)
        head_row.addWidget(ui.muted("自动按 Python / Torch / CUDA 匹配预编译轮子，支持安装、卸载与一键启用"))
        head_row.addStretch(1)
        self.env_lbl = ui.muted("环境检测中…")
        head_row.addWidget(self.env_lbl)
        self.refresh_btn = QPushButton("刷新检测")
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        head_row.addWidget(self.refresh_btn)
        lay.addLayout(head_row)

        act = QHBoxLayout()
        act.setSpacing(8)
        self.install_btn = QPushButton("安装/修复所选")
        self.install_btn.setObjectName("CompactPrimary")
        self.force_btn = QPushButton("强制重装")
        self.uninstall_btn = QPushButton("卸载所选")
        self.abort_btn = QPushButton("强行终止")
        self.abort_btn.setObjectName("CompactStopButton")
        self.abort_btn.setEnabled(False)
        self.install_btn.setToolTip("先用主 PyPI 镜像，失败自动切备用镜像与默认源")
        self.force_btn.setToolTip("重新安装所选组件，覆盖已安装版本")
        self.uninstall_btn.setToolTip("卸载所选且已安装的组件，并关闭对应启用开关")
        self.abort_btn.setToolTip("终止正在进行的安装或卸载任务")
        self.xformers_chk = QCheckBox("同时安装 xformers")
        self.xformers_chk.setToolTip("安装时把与 Torch/CUDA 配套的 xformers 一起装上")
        for b in (self.install_btn, self.force_btn, self.uninstall_btn, self.abort_btn):
            b.setCursor(Qt.PointingHandCursor)
            act.addWidget(b)
        act.addWidget(self.xformers_chk)
        act.addStretch(1)
        lay.addLayout(act)

        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setObjectName("VersionsTable")
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setMinimumHeight(260)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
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
        log_head.addWidget(ui.h2("操作日志"))
        log_head.addStretch(1)
        self.status_lbl = ui.muted("就绪")
        log_head.addWidget(self.status_lbl)
        lay.addLayout(log_head)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.log.setFixedHeight(105)
        self.log.setPlaceholderText("安装/卸载日志会实时显示在这里")
        lay.addWidget(self.log)

        self.refresh_btn.clicked.connect(self.refresh)
        self.install_btn.clicked.connect(lambda: self._install(False))
        self.force_btn.clicked.connect(lambda: self._install(True))
        self.uninstall_btn.clicked.connect(lambda: self._uninstall())
        self.abort_btn.clicked.connect(self._abort)
        self._apply_enabled()

    def _apply_enabled(self) -> None:
        busy = self.st["busy"] or self.st["installing"]
        self.refresh_btn.setEnabled(not busy)
        self.install_btn.setEnabled(not busy)
        self.force_btn.setEnabled(not busy)
        self.uninstall_btn.setEnabled(not busy)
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
        self._set_status(f"检测完成，共 {len(rows)} 个常用加速组件")

    def _on_toggle(self, name: str, checked: bool) -> None:
        ac = self.cfg.setdefault("defaults", {}).setdefault("accel", {})
        en = ac.setdefault("enabled", {})
        en[name] = bool(checked)
        try:
            config.save_config(self.cfg)
        except Exception as e:  # noqa: BLE001
            self._set_status(f"保存失败：{e}")
            return
        self._set_status(f"已保存「{name}」启用状态，重启 ComfyUI 后生效")

    # ---------------- 安装 ----------------
    def _selected(self) -> list[str]:
        out: list[str] = []
        for i in range(self.table.rowCount()):
            item = self.table.item(i, 0)
            if item is not None and item.checkState() == Qt.Checked:
                out.append(str(item.data(Qt.UserRole) or ""))
        return [x for x in out if x]

    def _is_installed(self, name: str) -> bool:
        return bool((self.st["installed"].get(name) or {}).get("installed"))

    def _table_menu(self, pos) -> None:
        row = self.table.indexAt(pos).row()
        if row < 0:
            return
        item = self.table.item(row, 0)
        name = str(item.data(Qt.UserRole) or "") if item is not None else ""
        if not name:
            cell = self.table.item(row, 1)
            name = cell.text() if cell is not None else ""
        if not name:
            return
        menu = QMenu(self.table)
        act_install = menu.addAction("安装/修复该组件")
        act_force = menu.addAction("强制重装该组件")
        act_uninstall = menu.addAction("卸载该组件")
        act_uninstall.setEnabled(self._is_installed(name))
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is act_install:
            self._install(False, [name])
        elif chosen is act_force:
            self._install(True, [name])
        elif chosen is act_uninstall:
            self._uninstall([name])

    def _install(self, force: bool, target_names: list[str] | None = None) -> None:
        if self.st["installing"] or self.st["busy"]:
            return
        names = list(target_names) if target_names is not None else self._selected()
        if target_names is None and self.xformers_chk.isChecked() and "xformers" not in names:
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
        ok_names = [name for name, r in results if r.get("ok")]
        if ok_names:
            changelog.record_accel_change(self.cfg, "安装加速组件", ok_names)
        ok = len(ok_names)
        self._set_status(f"安装结束：成功 {ok}/{len(results)}，重启 ComfyUI 后生效")
        for name, res in results:
            self.log.appendPlainText(f"===== {name}：{res.get('message', '')} =====")
        self.refresh()

    # ---------------- 卸载 ----------------
    def _uninstall(self, target_names: list[str] | None = None) -> None:
        if self.st["installing"] or self.st["busy"]:
            return
        names = list(target_names) if target_names is not None else self._selected()
        if not names:
            QMessageBox.information(self.panel, "提示", "请先勾选要卸载的组件。")
            return
        names = [n for n in names if self._is_installed(n)]
        if not names:
            QMessageBox.information(self.panel, "提示", "所选组件均未安装，无需卸载")
            return
        text = (
            "确定要卸载以下加速组件吗？\n\n"
            + "\n".join(f"· {n}" for n in names)
            + "\n\n卸载后会自动关闭对应启用开关，重启 ComfyUI 生效。"
        )
        if not ui.confirm(self.panel, "确认卸载", text):
            return
        self.st["installing"] = True
        self.holder["killed"] = False
        self._apply_enabled()
        self._set_status("正在卸载，可点「强行终止」中止…")
        self.bg.run(lambda: self._do_uninstall(names), self._after_uninstall, self._on_error)

    def _do_uninstall(self, names: list[str]) -> list[tuple[str, dict]]:
        out: list[tuple[str, dict]] = []
        for name in names:
            if self.holder.get("killed"):
                break
            row = next((r for r in self.st["rows"] if r.get("name") == name), None)
            item = {**(row or {"name": name}), "holder": self.holder}
            self.lines.append(f"===== 开始卸载 {name} =====")
            res = accel.uninstall_wheel(self.cfg, item, progress=self.lines.append)
            out.append((name, res))
        return out

    def _after_uninstall(self, results: list[tuple[str, dict]]) -> None:
        self.st["installing"] = False
        self._apply_enabled()
        ok_names = [name for name, r in results if r.get("ok")]
        if ok_names:
            ac = self.cfg.setdefault("defaults", {}).setdefault("accel", {})
            en = ac.setdefault("enabled", {})
            for name in ok_names:
                en[name] = False
            try:
                config.save_config(self.cfg)
            except Exception as e:  # noqa: BLE001
                self._set_status(f"保存启用状态失败：{e}")
            changelog.record_accel_change(self.cfg, "卸载加速组件", ok_names)
        self._set_status(f"卸载结束：成功 {len(ok_names)}/{len(results)}，重启 ComfyUI 后生效")
        for name, res in results:
            self.log.appendPlainText(f"===== {name}：{res.get('message', '')} =====")
        self.refresh()

    def _abort(self) -> None:
        if not self.st["installing"]:
            return
        self._set_status("正在终止操作…")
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
