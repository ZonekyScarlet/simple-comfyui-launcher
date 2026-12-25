"""第3期工作流助手：C1 拖入 JSON 渲染高清节点图、C2 缺失检测、C3 一键安装、C4 直链下载、C5 跳模型市场。"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import branding, gitops, ui, workflow
from core.bg import Bg
from core.downloader import DownloadManager
from modules import mod_library

TITLE = "工作流"
ORDER = 8

_STATE: dict[int, object] = {}


def _repo_name(url: str) -> str:
    s = str(url or "").strip().rstrip("/")
    if s.endswith(".git"):
        s = s[:-4]
    return s.rsplit("/", 1)[-1] or ""


def _json_files(md) -> list[str]:
    if md is None or not md.hasUrls():
        return []
    return [u.toLocalFile() for u in md.urls() if u.toLocalFile().lower().endswith(".json")]


class _DropArea(QFrame):
    """接受 .json 拖入的节点图画布。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setAcceptDrops(True)
        self.setMinimumHeight(300)
        self.on_file: Callable[[str], None] | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        self.graph_label = QLabel("把 ComfyUI 工作流 JSON 拖到这里，或点击「选择 JSON」")
        self.graph_label.setObjectName("Muted")
        self.graph_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.graph_label.setMinimumHeight(280)
        lay.addWidget(self.graph_label)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if _json_files(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        files = _json_files(event.mimeData())
        if files and self.on_file is not None:
            event.acceptProposedAction()
            self.on_file(files[0])


class _DropEventFilter(QObject):
    """把落在页面空白处的拖放也转发给画布处理。"""

    def __init__(self, on_file: Callable[[str], None], parent=None):
        super().__init__(parent)
        self.on_file = on_file

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        try:
            et = event.type()
            if et == QEvent.Type.DragEnter and _json_files(event.mimeData()):
                event.acceptProposedAction()
                return True
            if et == QEvent.Type.Drop:
                files = _json_files(event.mimeData())
                if files and self.on_file is not None:
                    event.acceptProposedAction()
                    self.on_file(files[0])
                    return True
        except Exception:  # noqa: BLE001
            pass
        return super().eventFilter(obj, event)


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setObjectName("PluginTable")
    t.setHorizontalHeaderLabels(headers)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    t.horizontalHeader().setStretchLastSection(True)
    t.setAlternatingRowColors(True)
    return t


def _section(title: str, parent_layout, body: QWidget):
    btn = QPushButton(title)
    btn.setObjectName("CollapseHeader")
    btn.setCheckable(True)
    btn.setChecked(False)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    body.setVisible(False)
    btn.clicked.connect(lambda checked=False: body.setVisible(btn.isChecked()))
    parent_layout.addWidget(btn)
    parent_layout.addWidget(body)
    return btn


class _WorkflowPage:
    def __init__(self, app, panel):
        self.app = app
        self.panel = panel
        self.bg = Bg(panel)
        self.cfg = app.config
        d = self.cfg.get("defaults", {}) or {}
        self.pal = branding.palette_for(branding.theme_key(self.cfg))
        self.custom_dir = workflow.custom_nodes_dir(self.cfg)
        self.models_root = workflow.models_dir(self.cfg)
        self.git_exe = gitops.find_git(self.cfg)
        try:
            n = int((d.get("models", {}) or {}).get("connections", 4) or 4)
        except (TypeError, ValueError):
            n = 4
        self.connections = max(1, min(8, n))
        self.dm = DownloadManager(default_connections=self.connections)
        self.result: dict = {}
        self.graph_obj = None
        self.install_queue: list[dict] = []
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
        sub = QLabel("拖入工作流 JSON，自动检查缺失节点与模型")
        sub.setObjectName("PageSub")
        tv.addWidget(sub)
        head.addLayout(tv, 1)
        pick_btn = QPushButton("选择 JSON")
        pick_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        export_btn = QPushButton("导出 PNG")
        export_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        head.addWidget(pick_btn)
        head.addWidget(export_btn)
        lay.addLayout(head)

        self.drop = _DropArea(panel)
        self.drop.on_file = self.load_path
        lay.addWidget(self.drop, 1)
        panel.setAcceptDrops(True)
        self._filter = _DropEventFilter(self.load_path, panel)
        panel.installEventFilter(self._filter)

        # 操作条
        actions = QFrame()
        actions.setObjectName("PluginActionBar")
        ar = QHBoxLayout(actions)
        ar.setContentsMargins(12, 8, 12, 8)
        ar.setSpacing(8)
        install_btn = QPushButton("一键安装缺失节点")
        install_btn.setObjectName("RowUpdateBtn")
        install_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ar.addWidget(install_btn)
        ar.addStretch(1)
        self.action_hint = ui.muted("载入工作流后显示检测结果")
        ar.addWidget(self.action_hint)
        lay.addWidget(actions)

        self.node_body = QWidget()
        nb = QVBoxLayout(self.node_body)
        nb.setContentsMargins(0, 0, 0, 0)
        self.node_table = _table(["缺失节点", "插件仓库", "来源"])
        self.node_table.setColumnWidth(0, 240)
        self.node_table.setColumnWidth(1, 380)
        self.node_table.setMaximumHeight(190)
        nb.addWidget(self.node_table)
        self.node_head = _section("缺失节点（0）", lay, self.node_body)

        self.model_body = QWidget()
        mb = QVBoxLayout(self.model_body)
        mb.setContentsMargins(0, 0, 0, 0)
        self.model_table = _table(["缺失模型", "分类", "直链", "操作"])
        self.model_table.setColumnWidth(0, 250)
        self.model_table.setColumnWidth(1, 130)
        self.model_table.setMaximumHeight(210)
        mb.addWidget(self.model_table)
        self.model_head = _section("缺失模型（0）", lay, self.model_body)

        self.warn_body = QWidget()
        wb = QVBoxLayout(self.warn_body)
        wb.setContentsMargins(0, 0, 0, 0)
        self.warn_label = ui.muted("")
        wb.addWidget(self.warn_label)
        self.warn_head = _section("提示", lay, self.warn_body)

        self.status = ui.muted("就绪：拖入 JSON 或点击「选择 JSON」")
        lay.addWidget(self.status)
        lay.addStretch(1)

        pick_btn.clicked.connect(self.on_pick)
        export_btn.clicked.connect(self.on_export)
        install_btn.clicked.connect(self.on_install_nodes)
        self.timer = QTimer(panel)
        self.timer.timeout.connect(self.poll_downloads)
        self.timer.start(600)

    def _say(self, text: str) -> None:
        self.status.setText(text)

    def on_error(self, err) -> None:
        self.busy = False
        self._say(f"分析失败：{err}")

    # ---------------- C1 载入与渲染 ----------------
    def on_pick(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self.panel, "选择工作流 JSON", "", "JSON 文件 (*.json)")
        if path:
            self.load_path(path)

    def load_path(self, path: str) -> None:
        if self.busy:
            return
        self.busy = True
        self._say(f"正在分析 {Path(path).name}…")
        self.bg.run(lambda: workflow.analyze(self.cfg, path), self.after_analyze, self.on_error)

    def after_analyze(self, res) -> None:
        self.busy = False
        self.result = res if isinstance(res, dict) else {}
        graph = self.result.get("graph") or {}
        try:
            self.graph_obj = workflow.render_graph(graph, 1600, 1000, pal=self.pal)
            pm = self.graph_obj.pixmap.scaled(
                max(320, self.drop.graph_label.width() - 10), self.drop.graph_label.height(),
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
            )
            self.drop.graph_label.setPixmap(pm)
        except Exception as e:  # noqa: BLE001
            self._say(f"节点图渲染失败：{e}")
        self._apply_results()

    def on_export(self) -> None:
        if self.graph_obj is None:
            QMessageBox.information(self.panel, "导出节点图", "请先载入一个工作流 JSON")
            return
        path, _ = QFileDialog.getSaveFileName(self.panel, "导出节点图", "工作流节点图.png", "PNG 图片 (*.png)")
        if not path:
            return
        ok = self.graph_obj.export_png(path)
        self._say("节点图已导出" if ok else "导出失败，请换一个保存位置")

    def _apply_results(self) -> None:
        nodes = self.result.get("missing_nodes") or []
        models = self.result.get("missing_models") or []
        warns = self.result.get("warnings") or []
        self.node_head.setText(f"缺失节点（{len(nodes)}）")
        self.model_head.setText(f"缺失模型（{len(models)}）")
        self.warn_head.setText(f"提示（{len(warns)}）")
        self.action_hint.setText(
            f"共 {len(self.result.get('nodes') or [])} 个节点、{len(self.result.get('models') or [])} 个模型引用"
        )
        self.node_table.setRowCount(0)
        for n in nodes:
            i = self.node_table.rowCount()
            self.node_table.insertRow(i)
            for c, key in enumerate(("name", "repo", "source")):
                self.node_table.setItem(i, c, QTableWidgetItem(str(n.get(key) or "-")))
        self.model_table.setRowCount(0)
        for m in models:
            i = self.model_table.rowCount()
            self.model_table.insertRow(i)
            name = str(m.get("name") or "")
            url = str(m.get("url") or "")
            self.model_table.setItem(i, 0, QTableWidgetItem(name))
            self.model_table.setItem(i, 1, QTableWidgetItem(str(m.get("category") or "checkpoints")))
            self.model_table.setItem(i, 2, QTableWidgetItem("有直链" if url else "无直链"))
            btn = QPushButton("直接下载" if url else "去市场搜索")
            btn.setObjectName("RowUpdateBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, item=m: self.on_model_action(item))
            self.model_table.setCellWidget(i, 3, btn)
        self.warn_label.setText("\n".join(str(w) for w in warns) or "无")
        if nodes or models:
            self.node_body.setVisible(self.node_head.isChecked())
            self.model_body.setVisible(self.model_head.isChecked())
        self._say(f"分析完成：缺失节点 {len(nodes)} 个、缺失模型 {len(models)} 个")

    # ---------------- C3 去重一键安装 ----------------
    def on_install_nodes(self) -> None:
        nodes = self.result.get("missing_nodes") or []
        seen: set[str] = set()
        queue: list[dict] = []
        for n in nodes:
            repo = str(n.get("repo") or "").strip()
            if not repo.startswith(("https://", "http://", "git@")) or repo in seen:
                continue
            seen.add(repo)
            name = _repo_name(repo)
            if name:
                queue.append({"repo": repo, "name": name, "nodes": str(n.get("name") or "")})
        if not queue:
            QMessageBox.information(
                self.panel, "一键安装",
                "没有可自动安装的插件仓库。\n可到「插件管理」页输入 Git 地址安装，或检查网络后重新分析。",
            )
            return
        self.install_queue = queue
        self._say(f"共 {len(queue)} 个插件仓库（已按仓库去重），开始安装…")
        self._install_next()

    def _install_next(self) -> None:
        if not self.install_queue:
            self._say("插件安装流程结束，重启 ComfyUI 后生效")
            return
        item = self.install_queue.pop(0)
        self._say(f"正在安装 {item['name']}（剩余 {len(self.install_queue)} 个）…")
        self.bg.run(
            lambda it=item: _install_one(it["repo"], self.custom_dir / it["name"], self.git_exe),
            lambda res, it=item: self._after_install(it, res),
            lambda err, it=item: self._after_install(it, {"ok": False, "msg": str(err)}),
        )

    def _after_install(self, item: dict, res) -> None:
        ok = bool(isinstance(res, dict) and res.get("ok"))
        self._say(f"{item['name']} {'安装完成' if ok else '安装失败'}，继续处理下一个…")
        self._install_next()

    # ---------------- C4 / C5 模型动作 ----------------
    def on_model_action(self, item: dict) -> None:
        name = str(item.get("name") or "")
        url = str(item.get("url") or "")
        if not name:
            return
        if url:
            cat = str(item.get("category") or workflow.category_for_name(name))
            dest = self.models_root / cat / Path(name).name
            self.dm.enqueue(url, dest, connections=self.connections)
            self._say(f"已开始下载 {name} → {cat}")
        else:
            if mod_library.search_file(self.app, name):
                self._say(f"已切到模型库并搜索「{name}」")
            else:
                self._say("模型库页面未就绪，请手动到「模型库」搜索：" + name)

    def poll_downloads(self) -> None:
        snaps = self.dm.observe()
        active = [s for s in snaps if s.get("status") in ("queued", "running", "retrying", "merging", "verifying")]
        if not active:
            return
        s = active[0]
        self._say(f"下载 {s.get('filename')}：{s.get('progress')}% · {s.get('status')} · {s.get('connections')} 连接")


def _install_one(url: str, dest: Path, git_exe: str) -> dict:
    """后台线程内执行单个插件仓库的 clone。"""
    try:
        if dest.exists():
            return {"ok": True, "skipped": True}
        rc, out = gitops.clone(url, dest, depth=1, timeout=300, git_exe=git_exe)
        return {"ok": rc == 0 and dest.exists(), "out": out}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "out": str(e)}


def register(app, panel) -> None:
    page = _WorkflowPage(app, panel)
    try:
        app._workflow_page = page  # noqa: SLF001
    except Exception:  # noqa: BLE001
        pass
    _STATE[id(app)] = page
    panel.destroyed.connect(lambda: _STATE.pop(id(app), None))
