"""版本切换：稳定版（tags）/ 开发版（提交）表格，每个版本一键切换。

规则：
- 所有 git 操作在后台线程执行，结果经队列交回主线程 QTimer 处理，不跨线程操作控件；
- 只影响 ComfyUI 内核源码目录，不动模型与工作流；
- 面向不懂代码的学生：失败只给中文友好提示，不展示 traceback。
"""
from __future__ import annotations

import queue
import socket
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from core import gitops

TITLE = "版本切换"
ORDER = 4

_TAG_LIMIT = 60
_COMMIT_LIMIT = 40
_HEADERS = ["版本 ID", "更新内容", "日期", "当前", "操作"]


class _Bg:
    """后台任务：线程内只做 git 操作，结果由主线程的 QTimer 取回。"""

    def __init__(self, parent):
        self._q: "queue.Queue" = queue.Queue()
        self._timer = QTimer(parent)
        self._timer.timeout.connect(self._drain)
        self._timer.start(100)

    def run(self, fn, callback, on_error=None) -> None:
        def _target():
            try:
                res = fn()
                self._q.put((callback, res, None))
            except Exception as e:  # noqa: BLE001
                self._q.put((on_error, None, str(e)))

        threading.Thread(target=_target, daemon=True).start()

    def _drain(self) -> None:
        while True:
            try:
                cb, res, err = self._q.get_nowait()
            except queue.Empty:
                break
            try:
                if err is not None:
                    if cb is not None:
                        cb(err)
                elif cb is not None:
                    cb(res)
            except Exception:  # noqa: BLE001
                traceback.print_exc()


# ---------------- 后台线程里的纯函数 ----------------

def _fetch_info(comfy_dir: Path, git_exe: str) -> dict:
    """读取 ComfyUI 内核目录的 git 信息；任何失败都转成友好原因，不抛异常。"""
    try:
        if not git_exe:
            return {"is_repo": False, "reason": "未找到 Git 程序，无法读取版本信息，请让助手协助处理。"}
        if not gitops.is_repo(comfy_dir):
            return {"is_repo": False, "reason": "当前整合包未启用 git 版本信息，无法切换版本。"}
        head = gitops.head_detail(comfy_dir, git_exe=git_exe) or {}
        tags = gitops.recent_tags(comfy_dir, _TAG_LIMIT, git_exe=git_exe)
        commits = gitops.recent_commits_detailed(comfy_dir, _COMMIT_LIMIT, git_exe=git_exe)
        branch = gitops.current_branch(comfy_dir, git_exe=git_exe)
        branches = gitops.branches(comfy_dir, git_exe=git_exe)
        remote = gitops.remote_url(comfy_dir, git_exe=git_exe)
        up = gitops.upstream_info(comfy_dir, git_exe=git_exe)
        if not head.get("hash") and not commits:
            return {"is_repo": False, "reason": "无法读取 Git 版本信息，可能是仓库损坏或没有提交记录，请让助手协助处理。"}
        return {
            "is_repo": True,
            "branch": branch,
            "head": head,
            "tags": tags,
            "commits": commits,
            "branches": branches,
            "remote": remote,
            "upstream": up,
        }
    except Exception:  # noqa: BLE001
        return {"is_repo": False, "reason": "读取版本信息失败，请稍后重试或请助手协助处理。"}


def _do_checkout(comfy_dir: Path, ref: str, git_exe: str) -> dict:
    prev = gitops.current_commit(comfy_dir, git_exe=git_exe)
    rc, out = gitops.checkout(comfy_dir, ref, git_exe=git_exe)
    return {"rc": rc, "out": out, "prev": prev}


def _do_fetch(comfy_dir: Path, git_exe: str) -> dict:
    rc, out = gitops.fetch_all(comfy_dir, timeout=180, git_exe=git_exe)
    return {"rc": rc, "out": out}


def _do_pull(comfy_dir: Path, git_exe: str) -> dict:
    rc, out = gitops.pull_ff_only(comfy_dir, timeout=240, git_exe=git_exe)
    return {"rc": rc, "out": out}


# ---------------- 页面 ----------------

def register(app, panel) -> None:
    lay = panel.layout()
    cfg = app.config
    d = cfg.get("defaults", {}) or {}
    root = Path(str(d.get("comfyui_root", "") or ""))
    comfy_dir = root / "ComfyUI"
    port = int(d.get("port", 8188) or 8188)

    # ---------- 标题 ----------
    head = QLabel("版本切换")
    head.setObjectName("PageTitle")
    lay.addWidget(head)
    sub = QLabel("选择稳定版或开发版，一键切换 ComfyUI 内核版本")
    sub.setObjectName("PageSub")
    lay.addWidget(sub)
    hint = QLabel("切换版本前请先停止 ComfyUI；只影响 ComfyUI 内核源码，不会改动你的模型和工作流。")
    hint.setObjectName("Muted")
    hint.setWordWrap(True)
    lay.addWidget(hint)

    # ---------- 顶部信息卡（仿小珠光版本页） ----------
    info_card = QFrame()
    info_card.setObjectName("Card")
    iv = QVBoxLayout(info_card)
    iv.setContentsMargins(20, 14, 20, 14)
    iv.setSpacing(6)
    grid = QGridLayout()
    grid.setHorizontalSpacing(16)
    grid.setVerticalSpacing(7)
    grid.setColumnStretch(1, 1)
    rows: dict[str, QLabel] = {}
    labels = [
        ("remote", "远端地址"),
        ("branch", "当前分支"),
        ("head", "当前版本"),
        ("upstream", "远程状态"),
    ]
    for i, (key, text) in enumerate(labels):
        k = QLabel(text)
        k.setObjectName("Muted")
        k.setFixedWidth(64)
        v = QLabel("—")
        v.setWordWrap(True)
        v.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        v.setTextInteractionFlags(Qt.TextSelectableByMouse)
        grid.addWidget(k, i, 0, Qt.AlignTop)
        grid.addWidget(v, i, 1)
        rows[key] = v
    iv.addLayout(grid)
    lay.addWidget(info_card)

    # ---------- 主卡片：标签页 + 工具栏 + 表格 + 底部操作 ----------
    card = QFrame()
    card.setObjectName("Card")
    cv = QVBoxLayout(card)
    cv.setContentsMargins(20, 14, 20, 16)
    cv.setSpacing(10)

    top = QHBoxLayout()
    top.setSpacing(8)
    tab_stable = QPushButton("稳定版")
    tab_stable.setObjectName("TabButton")
    tab_stable.setCheckable(True)
    tab_stable.setChecked(True)
    tab_stable.setCursor(Qt.PointingHandCursor)
    tab_dev = QPushButton("开发版")
    tab_dev.setObjectName("TabButton")
    tab_dev.setCheckable(True)
    tab_dev.setCursor(Qt.PointingHandCursor)
    top.addWidget(tab_stable)
    top.addWidget(tab_dev)
    top.addSpacing(6)
    tab_hint = QLabel("")
    tab_hint.setObjectName("Muted")
    top.addWidget(tab_hint)
    top.addStretch(1)
    refresh_btn = QPushButton("刷新")
    refresh_btn.setCursor(Qt.PointingHandCursor)
    fetch_btn = QPushButton("检查更新")
    fetch_btn.setCursor(Qt.PointingHandCursor)
    fetch_btn.setToolTip("从远程获取最新的分支与版本信息，不会改动本地文件")
    pull_btn = QPushButton("拉取最新")
    pull_btn.setCursor(Qt.PointingHandCursor)
    pull_btn.setToolTip("把当前分支更新到远程最新（仅快进合并，不会改动你的模型和工作流）")
    for b in (refresh_btn, fetch_btn, pull_btn):
        top.addWidget(b)
    cv.addLayout(top)

    table = QTableWidget(0, len(_HEADERS))
    table.setObjectName("VersionsTable")
    table.setHorizontalHeaderLabels(_HEADERS)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(36)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setSortingEnabled(False)
    table.setToolTip("点击行末的「切换」即可切换版本；「✓」表示当前所在版本")
    hh = table.horizontalHeader()
    hh.setHighlightSections(False)
    hh.setSectionResizeMode(0, QHeaderView.Fixed)
    hh.setSectionResizeMode(1, QHeaderView.Stretch)
    hh.setSectionResizeMode(2, QHeaderView.Fixed)
    hh.setSectionResizeMode(3, QHeaderView.Fixed)
    hh.setSectionResizeMode(4, QHeaderView.Fixed)
    table.setColumnWidth(0, 92)
    table.setColumnWidth(2, 150)
    table.setColumnWidth(3, 46)
    table.setColumnWidth(4, 78)
    cv.addWidget(table, 1)

    status_lbl = QLabel("就绪")
    status_lbl.setObjectName("Muted")
    cv.addWidget(status_lbl)

    foot1 = QHBoxLayout()
    foot1.setSpacing(8)
    foot1.addStretch(1)
    back_prev_btn = QPushButton("返回切换前")
    back_prev_btn.setCursor(Qt.PointingHandCursor)
    back_prev_btn.setToolTip("回到上一次切换之前所在的版本")
    foot1.addWidget(back_prev_btn)
    cv.addLayout(foot1)

    foot2 = QHBoxLayout()
    foot2.setSpacing(8)
    branch_lbl = QLabel("切换分支")
    branch_lbl.setObjectName("Muted")
    foot2.addWidget(branch_lbl)
    branch_combo = QComboBox()
    branch_combo.setMinimumWidth(180)
    branch_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    branch_combo.setToolTip("选择要切换到的分支")
    foot2.addWidget(branch_combo)
    switch_branch_btn = QPushButton("切换分支")
    switch_branch_btn.setCursor(Qt.PointingHandCursor)
    foot2.addWidget(switch_branch_btn)
    back_latest_btn = QPushButton("回到最新")
    back_latest_btn.setCursor(Qt.PointingHandCursor)
    back_latest_btn.setToolTip("切回当前分支的最新提交")
    foot2.addWidget(back_latest_btn)
    foot2.addStretch(1)
    cv.addLayout(foot2)
    lay.addWidget(card, 1)

    bg = _Bg(panel)
    git_exe = gitops.find_git(cfg)
    st: dict = {
        "busy": False,
        "is_repo": False,
        "git_ok": False,
        "tab": "stable",       # stable=稳定版(tags) / dev=开发版(commits)
        "branch": "",
        "head": {},
        "tags": [],
        "commits": [],
        "branches": [],
        "remote": "",
        "upstream": None,
        "prev": "",            # 切换前版本记录（仅内存）
        "last_branch": "",     # 最近一次得知的分支名（游离状态下用于「回到最新」）
    }

    mono = QFont("Consolas")
    mono.setPointSize(9)

    # ---------- 小工具 ----------
    def _set_status(text: str) -> None:
        status_lbl.setText(text)

    def _comfy_running() -> bool:
        try:
            if getattr(getattr(app, "proc", None), "state", "") == "running":
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            return False

    def _restart_suffix() -> str:
        return "建议重启 ComfyUI 后生效" if _comfy_running() else "重启 ComfyUI 后生效"

    def _apply_enabled() -> None:
        busy = st["busy"]
        ok = bool(st["is_repo"] and st["git_ok"]) and not busy
        refresh_btn.setEnabled(not busy)
        fetch_btn.setEnabled(ok)
        pull_btn.setEnabled(ok)
        tab_stable.setEnabled(not busy)
        tab_dev.setEnabled(not busy)
        rows_now = st["tags"] if st["tab"] == "stable" else st["commits"]
        table.setEnabled(ok and bool(rows_now))
        has_branches = bool(st["branches"])
        branch_combo.setEnabled(ok and has_branches)
        switch_branch_btn.setEnabled(ok and has_branches)
        back_latest_btn.setEnabled(ok and (has_branches or st["branch"] not in ("", "HEAD")))
        back_prev_btn.setEnabled(ok and bool(st["prev"]))

    # ---------- 表格渲染（仅主线程） ----------
    def _render_table() -> None:
        items = st["tags"] if st["tab"] == "stable" else st["commits"]
        head_hash = str(st["head"].get("hash") or "")
        table.setRowCount(0)
        table.setRowCount(len(items))
        for r, it in enumerate(items):
            item_hash = str(it.get("hash") or "")
            is_cur = bool(head_hash) and (item_hash == head_hash or head_hash.startswith(item_hash) or it.get("short") == st["head"].get("short"))
            short = str(it.get("short") or item_hash[:7])
            if st["tab"] == "stable":
                tag = str(it.get("tag") or "")
                subject = str(it.get("subject") or "")
                if tag and subject and tag not in subject:
                    content = f"{tag} · {subject}"
                else:
                    content = tag or subject
                ref = str(it.get("ref") or tag)
                label = tag or short
            else:
                content = str(it.get("subject") or "")
                ref = item_hash
                label = short
            date_text = str(it.get("date") or "")
            vals = [short, content, date_text, "✓" if is_cur else ""]
            for c, text in enumerate(vals):
                cell = QTableWidgetItem(text)
                cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
                if c == 0:
                    cell.setFont(mono)
                    cell.setData(Qt.UserRole, item_hash)
                if is_cur:
                    f = cell.font()
                    f.setBold(True)
                    cell.setFont(f)
                    cell.setToolTip("当前所在版本")
                if c == 1:
                    cell.setToolTip(content)
                table.setItem(r, c, cell)

            # 操作列按钮
            if is_cur:
                btn = QPushButton("当前")
                btn.setEnabled(False)
            else:
                btn = QPushButton("切换")
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(
                    lambda checked=False, _ref=ref, _label=label, _short=short: _confirm_switch(_ref, _label, _short)
                )
            btn.setFixedHeight(24)
            btn.setStyleSheet("padding: 2px 10px; font-size: 12px;")
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(4, 2, 4, 2)
            hl.setAlignment(Qt.AlignCenter)
            hl.addWidget(btn)
            table.setCellWidget(r, 4, holder)

        # 标签文字与提示
        tab_stable.setText(f"稳定版（{len(st['tags'])}）" if st["is_repo"] else "稳定版")
        tab_dev.setText(f"开发版（{len(st['commits'])}）" if st["is_repo"] else "开发版")
        if st["is_repo"]:
            if st["tab"] == "stable":
                tab_hint.setText("显示最近 %d 个稳定版标签" % len(st["tags"]) if st["tags"] else "该仓库没有稳定版标签，可切到开发版")
            else:
                tab_hint.setText("显示最近 %d 条提交" % len(st["commits"]))
        else:
            tab_hint.setText("")

    def _switch_tab(which: str) -> None:
        if st["busy"]:
            return
        st["tab"] = which
        tab_stable.setChecked(which == "stable")
        tab_dev.setChecked(which == "dev")
        _render_table()
        _apply_enabled()

    # ---------- 信息填充（仅主线程） ----------
    def _fill_branches() -> None:
        branch_combo.blockSignals(True)
        branch_combo.clear()
        cur = st["branch"]
        sel = -1
        for name in st["branches"]:
            label = f"{name}（当前）" if name == cur else name
            branch_combo.addItem(label, name)
            if name == cur and sel < 0:
                sel = branch_combo.count() - 1
        if sel >= 0:
            branch_combo.setCurrentIndex(sel)
        branch_combo.blockSignals(False)

    def _apply_info(data: dict, notice: str | None = None) -> None:
        st["busy"] = False
        if data.get("is_repo"):
            st["is_repo"] = True
            st["git_ok"] = True
            st["branch"] = str(data.get("branch") or "")
            st["head"] = dict(data.get("head") or {})
            st["tags"] = list(data.get("tags") or [])
            st["commits"] = list(data.get("commits") or [])
            st["branches"] = list(data.get("branches") or [])
            st["remote"] = str(data.get("remote") or "")
            st["upstream"] = data.get("upstream")
            if st["branch"] and st["branch"] != "HEAD":
                st["last_branch"] = st["branch"]

            rows["remote"].setText(st["remote"] or "未配置远程仓库")
            rows["remote"].setToolTip(st["remote"] or "")
            b = st["branch"]
            rows["branch"].setText("未在分支上（单独提交状态）" if b == "HEAD" else (b or "—"))
            h = st["head"]
            if h.get("hash"):
                rows["head"].setText(f"{h['hash']}  （{h.get('date', '')}）")
                rows["head"].setToolTip(str(h.get("subject") or ""))
            else:
                rows["head"].setText("—")
                rows["head"].setToolTip("")
            up = st["upstream"]
            if up is None:
                rows["upstream"].setText("未关联远程分支，暂时无法比较更新")
            elif up.get("behind", 0) > 0:
                rows["upstream"].setText(f"落后远程 {up['behind']} 个提交，可点「拉取最新」")
            elif up.get("ahead", 0) > 0:
                rows["upstream"].setText(f"本地比远程多 {up['ahead']} 个提交")
            else:
                rows["upstream"].setText("与远程一致")
            rows["upstream"].setToolTip(str(up.get("upstream") if up else "") or "")

            _fill_branches()
            _render_table()
        else:
            reason = str(data.get("reason") or "当前整合包未启用 git 版本信息，无法切换版本。")
            st["is_repo"] = False
            st["git_ok"] = False
            st["branch"] = ""
            st["head"] = {}
            st["tags"] = []
            st["commits"] = []
            st["branches"] = []
            st["remote"] = ""
            st["upstream"] = None
            rows["remote"].setText("—")
            rows["remote"].setToolTip("")
            rows["branch"].setText("—")
            rows["head"].setText(reason)
            rows["head"].setToolTip("")
            rows["upstream"].setText("—")
            rows["upstream"].setToolTip("")
            branch_combo.blockSignals(True)
            branch_combo.clear()
            branch_combo.blockSignals(False)
            _render_table()
        _apply_enabled()
        if not st["busy"]:
            _set_status(notice if notice is not None else "就绪")

    # ---------- 读取信息（后台） ----------
    def _load_info(notice: str | None = None) -> None:
        if st["busy"]:
            return
        st["busy"] = True
        _set_status("正在读取版本信息…")
        _apply_enabled()
        bg.run(
            lambda: _fetch_info(comfy_dir, git_exe),
            lambda data: _apply_info(data, notice),
            lambda err: _apply_info({"is_repo": False, "reason": "读取版本信息失败，请稍后重试或请助手协助处理。"}, notice),
        )

    # ---------- 通用切换（后台执行 checkout） ----------
    def _run_checkout(ref: str, ok_notice: str) -> None:
        if st["busy"] or not (st["is_repo"] and st["git_ok"]):
            return
        st["busy"] = True
        _set_status("正在切换版本，请稍候…")
        _apply_enabled()
        bg.run(
            lambda: _do_checkout(comfy_dir, ref, git_exe),
            lambda res: _after_checkout(res, ok_notice),
            lambda err: _after_checkout({"rc": 1, "out": "", "prev": ""}, ok_notice),
        )

    def _after_checkout(res: dict, ok_notice: str) -> None:
        if not isinstance(res, dict):
            res = {"rc": 1, "out": "", "prev": ""}
        st["busy"] = False
        prev = str(res.get("prev") or "")
        if res.get("rc") == 0:
            if prev:
                st["prev"] = prev
            _load_info(notice=f"{ok_notice}，{_restart_suffix()}")
            return
        _apply_enabled()
        _set_status("切换失败")
        low = str(res.get("out") or "").lower()
        if ("local changes" in low or "would be overwritten" in low
                or "untracked working tree files" in low or "please commit your changes" in low):
            msg = ("切换失败：当前有未保存的本地修改会被覆盖。\n"
                   "请先停止 ComfyUI，并让助手协助处理（不要手动删除文件）。")
        elif ("did not match" in low or "unknown revision" in low
              or "pathspec" in low or "not a valid" in low):
            msg = "切换失败：找不到目标版本，请点「刷新」后重试；若仍失败请让助手协助处理。"
        else:
            msg = "切换失败：可能有本地修改或冲突。请先停止 ComfyUI，并让助手协助处理。"
        QMessageBox.warning(panel, "切换失败", msg)
        _load_info(notice="切换失败，请重试或请助手处理")

    def _confirm_switch(ref: str, label: str, short: str) -> None:
        if st["busy"] or not (st["is_repo"] and st["git_ok"]):
            return
        h = st["head"]
        if h.get("hash") and (h["hash"] == ref or h.get("short") == short):
            QMessageBox.information(panel, "提示", "当前已经在这个版本上，无需切换。")
            return
        ans = QMessageBox.question(
            panel, "切换版本",
            f"确定切换到 {label}（{short}）吗？\n\n"
            "切换后可能影响插件兼容性。\n"
            "操作前请先停止 ComfyUI；只影响内核源码，不动模型和工作流。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        _run_checkout(ref, f"已切换到 {label}")

    # ---------- 按钮动作 ----------
    def _on_fetch() -> None:
        if st["busy"] or not (st["is_repo"] and st["git_ok"]):
            return
        st["busy"] = True
        _set_status("正在检查更新…")
        _apply_enabled()
        bg.run(
            lambda: _do_fetch(comfy_dir, git_exe),
            _after_fetch,
            lambda err: _after_fetch({"rc": 1, "out": str(err)}),
        )

    def _after_fetch(res: dict) -> None:
        st["busy"] = False
        if res.get("rc") == 0:
            _load_info(notice="已检查更新，远程版本信息已同步")
        else:
            _apply_enabled()
            _set_status("检查更新失败")
            QMessageBox.warning(
                panel, "检查更新失败",
                "检查更新失败，可能是网络问题。请稍后重试；若一直失败，可请助手协助处理（例如配置镜像）。",
            )
            _load_info(notice="检查更新失败，请重试或请助手处理")

    def _on_pull() -> None:
        if st["busy"] or not (st["is_repo"] and st["git_ok"]):
            return
        if st["branch"] == "HEAD":
            QMessageBox.information(
                panel, "提示",
                "当前处于单独提交状态，无法直接拉取。\n请先点击「回到最新」切回分支，再拉取最新代码。",
            )
            return
        ans = QMessageBox.question(
            panel, "拉取最新",
            "确定拉取最新代码吗？\n\n"
            "将把 ComfyUI 内核更新到当前分支的远程最新版本（仅快进合并，遇到冲突会停止，不会破坏现有文件）。\n"
            "操作前请先停止 ComfyUI。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        st["busy"] = True
        _set_status("正在拉取最新代码…")
        _apply_enabled()
        bg.run(
            lambda: _do_pull(comfy_dir, git_exe),
            _after_pull,
            lambda err: _after_pull({"rc": 1, "out": str(err)}),
        )

    def _after_pull(res: dict) -> None:
        st["busy"] = False
        if res.get("rc") == 0:
            _load_info(notice=f"已拉取最新代码，{_restart_suffix()}")
        else:
            _apply_enabled()
            _set_status("拉取失败")
            QMessageBox.warning(
                panel, "拉取失败",
                "拉取失败：可能有本地修改或冲突，或网络不稳定。\n请先停止 ComfyUI，并让助手协助处理。",
            )
            _load_info(notice="拉取失败，请重试或请助手处理")

    def _on_switch_branch() -> None:
        if st["busy"] or not (st["is_repo"] and st["git_ok"]):
            return
        name = branch_combo.currentData()
        if not name:
            QMessageBox.information(panel, "提示", "没有可切换的分支，请先点「检查更新」同步远程分支。")
            return
        name = str(name)
        if name == st["branch"]:
            QMessageBox.information(panel, "提示", f"当前已经在分支「{name}」上，无需切换。")
            return
        ans = QMessageBox.question(
            panel, "切换分支",
            f"确定切换到分支「{name}」吗？\n\n"
            "切换前请先停止 ComfyUI；如果当前有未保存的修改，切换可能会失败。\n"
            "只影响 ComfyUI 内核源码，不会改动你的模型和工作流。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        _run_checkout(name, f"已切换到分支 {name}")

    def _latest_branch() -> str:
        b = st["branch"]
        if b and b != "HEAD":
            return b
        if st["last_branch"]:
            return st["last_branch"]
        for cand in ("main", "master"):
            if cand in st["branches"]:
                return cand
        return st["branches"][0] if st["branches"] else ""

    def _on_back_latest() -> None:
        if st["busy"] or not (st["is_repo"] and st["git_ok"]):
            return
        b = _latest_branch()
        if not b:
            QMessageBox.information(panel, "提示", "没有找到可用的分支，请先点「检查更新」同步远程分支。")
            return
        if b == st["branch"]:
            QMessageBox.information(
                panel, "提示",
                f"当前已经在分支「{b}」上；如需更新到远程最新，请点击「拉取最新」。",
            )
            return
        ans = QMessageBox.question(
            panel, "回到最新",
            f"确定切回分支「{b}」吗？\n\n"
            "将回到该分支的最新提交；如需远程最新代码，切回后再点「拉取最新」。\n"
            "操作前请先停止 ComfyUI。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        _run_checkout(b, f"已回到分支 {b}")

    def _on_back_prev() -> None:
        if st["busy"] or not (st["is_repo"] and st["git_ok"]):
            return
        prev = st["prev"]
        if not prev:
            QMessageBox.information(
                panel, "提示",
                "还没有可以返回的版本记录。\n切换分支或版本后，这里可以一键回到切换前的位置。",
            )
            return
        ans = QMessageBox.question(
            panel, "返回切换前版本",
            f"确定回到切换前的版本（{prev}）吗？\n\n操作前请先停止 ComfyUI。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        _run_checkout(prev, f"已返回切换前版本 {prev}")

    # ---------- 信号与首次加载 ----------
    tab_stable.clicked.connect(lambda: _switch_tab("stable"))
    tab_dev.clicked.connect(lambda: _switch_tab("dev"))
    refresh_btn.clicked.connect(lambda: _load_info(notice="已刷新版本信息"))
    fetch_btn.clicked.connect(_on_fetch)
    pull_btn.clicked.connect(_on_pull)
    switch_branch_btn.clicked.connect(_on_switch_branch)
    back_latest_btn.clicked.connect(_on_back_latest)
    back_prev_btn.clicked.connect(_on_back_prev)
    _apply_enabled()
    _load_info()
