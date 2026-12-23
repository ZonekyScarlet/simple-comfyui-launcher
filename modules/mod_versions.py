"""版本切换：查看 ComfyUI 内核的 Git 信息，切换分支、回退到历史提交。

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
from PySide6.QtWidgets import (
    QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QSizePolicy, QVBoxLayout,
)

from core import gitops

TITLE = "版本切换"
ORDER = 4

_COMMIT_LIMIT = 20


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
        branch = gitops.current_branch(comfy_dir, git_exe=git_exe)
        commit = gitops.current_commit(comfy_dir, git_exe=git_exe)
        commits = gitops.recent_commits(comfy_dir, _COMMIT_LIMIT, git_exe=git_exe)
        brs = gitops.branches(comfy_dir, git_exe=git_exe)
        remote = gitops.remote_url(comfy_dir, git_exe=git_exe)
        up = gitops.upstream_info(comfy_dir, git_exe=git_exe)
        if not branch and not commits:
            return {"is_repo": False, "reason": "无法读取 Git 版本信息，可能是仓库损坏或没有提交记录，请让助手协助处理。"}
        return {
            "is_repo": True,
            "branch": branch,
            "commit": commit,
            "commits": commits,
            "branches": brs,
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

    # ---------- 标题区 ----------
    head = QLabel("版本切换")
    head.setObjectName("PageTitle")
    lay.addWidget(head)
    sub = QLabel("查看 ComfyUI 内核的 Git 版本信息，切换分支或回到旧版本")
    sub.setObjectName("PageSub")
    sub.setWordWrap(True)
    lay.addWidget(sub)
    hint = QLabel("切换版本前请先停止 ComfyUI；这里的操作只影响 ComfyUI 内核源码，不会改动你的模型和工作流。")
    hint.setObjectName("Muted")
    hint.setWordWrap(True)
    lay.addWidget(hint)

    # ---------- 当前版本信息卡片 ----------
    info_card = QFrame()
    info_card.setObjectName("Card")
    iv = QVBoxLayout(info_card)
    iv.setContentsMargins(20, 16, 20, 16)
    iv.setSpacing(10)
    info_title = QLabel("当前版本")
    info_title.setObjectName("H2")
    iv.addWidget(info_title)
    grid = QGridLayout()
    grid.setHorizontalSpacing(18)
    grid.setVerticalSpacing(8)
    grid.setColumnStretch(1, 1)
    rows: dict[str, QLabel] = {}
    for i, (key, label) in enumerate([
        ("branch", "当前分支"),
        ("commit", "当前提交"),
        ("remote", "远程仓库"),
        ("upstream", "远程状态"),
    ]):
        k = QLabel(label)
        k.setObjectName("Muted")
        v = QLabel("—")
        v.setWordWrap(True)
        v.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        v.setTextInteractionFlags(Qt.TextSelectableByMouse)
        grid.addWidget(k, i, 0, Qt.AlignTop)
        grid.addWidget(v, i, 1)
        rows[key] = v
    rows["remote"].setObjectName("Muted")
    rows["upstream"].setObjectName("Muted")
    iv.addLayout(grid)
    lay.addWidget(info_card)

    # ---------- 工具行 ----------
    tool_row = QHBoxLayout()
    tool_row.setSpacing(8)
    refresh_btn = QPushButton("刷新")
    refresh_btn.setCursor(Qt.PointingHandCursor)
    fetch_btn = QPushButton("检查更新")
    fetch_btn.setCursor(Qt.PointingHandCursor)
    fetch_btn.setToolTip("从远程获取最新的分支与提交信息，不会改动本地文件")
    pull_btn = QPushButton("拉取最新")
    pull_btn.setCursor(Qt.PointingHandCursor)
    pull_btn.setToolTip("把当前分支更新到远程最新（仅快进合并，不会改动你的模型和工作流）")
    for b in (refresh_btn, fetch_btn, pull_btn):
        tool_row.addWidget(b)
    tool_row.addStretch(1)
    status_lbl = QLabel("就绪")
    status_lbl.setObjectName("Muted")
    status_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    tool_row.addWidget(status_lbl)
    lay.addLayout(tool_row)

    # ---------- 分支切换 ----------
    br_card = QFrame()
    br_card.setObjectName("Card")
    bv = QHBoxLayout(br_card)
    bv.setContentsMargins(20, 14, 20, 14)
    bv.setSpacing(10)
    br_title = QLabel("切换分支")
    br_title.setObjectName("H2")
    bv.addWidget(br_title)
    branch_combo = QComboBox()
    branch_combo.setMinimumWidth(220)
    branch_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    branch_combo.setToolTip("选择要切换到的分支")
    bv.addWidget(branch_combo, 1)
    switch_branch_btn = QPushButton("切换分支")
    switch_branch_btn.setCursor(Qt.PointingHandCursor)
    bv.addWidget(switch_branch_btn)
    lay.addWidget(br_card)

    # ---------- 提交历史 ----------
    cm_card = QFrame()
    cm_card.setObjectName("Card")
    cv = QVBoxLayout(cm_card)
    cv.setContentsMargins(20, 16, 20, 16)
    cv.setSpacing(10)
    cm_title = QLabel(f"提交历史（最近 {_COMMIT_LIMIT} 条）")
    cm_title.setObjectName("H2")
    cv.addWidget(cm_title)
    commit_list = QListWidget()
    commit_list.setStyleSheet(
        "QListWidget { background: #0f141a; color: #e6ebf1; border: 1px solid #27303b;"
        " border-radius: 8px; padding: 4px; font-size: 12px; outline: none; }"
        "QListWidget::item { padding: 6px 8px; border-radius: 4px; }"
        "QListWidget::item:hover { background: #1a232d; }"
        "QListWidget::item:selected { background: #12271f; color: #00b783; }"
    )
    commit_list.setMinimumHeight(180)
    commit_list.setSelectionMode(QListWidget.SingleSelection)
    commit_list.setToolTip("● 表示当前所在版本；选中一条后可点击「切换到所选版本」")
    cv.addWidget(commit_list, 1)
    act_row = QHBoxLayout()
    act_row.setSpacing(8)
    switch_commit_btn = QPushButton("切换到所选版本")
    switch_commit_btn.setCursor(Qt.PointingHandCursor)
    back_latest_btn = QPushButton("回到最新")
    back_latest_btn.setCursor(Qt.PointingHandCursor)
    back_latest_btn.setToolTip("切回当前分支的最新提交")
    back_prev_btn = QPushButton("返回切换前版本")
    back_prev_btn.setCursor(Qt.PointingHandCursor)
    back_prev_btn.setToolTip("回到上一次切换之前所在的提交")
    for b in (switch_commit_btn, back_latest_btn, back_prev_btn):
        act_row.addWidget(b)
    act_row.addStretch(1)
    cv.addLayout(act_row)
    lay.addWidget(cm_card, 1)

    bg = _Bg(panel)
    git_exe = gitops.find_git(cfg)
    st: dict = {
        "busy": False,
        "is_repo": False,
        "git_ok": False,
        "branch": "",
        "commit": "",
        "remote": "",
        "commits": [],
        "branches": [],
        "upstream": None,
        "prev": "",          # 切换前版本记录（仅内存）
        "last_branch": "",   # 最近一次得知的分支名（游离状态下用于「回到最新」）
    }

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
        has_branches = bool(st["branches"])
        branch_combo.setEnabled(ok and has_branches)
        switch_branch_btn.setEnabled(ok and has_branches)
        commit_list.setEnabled(ok and bool(st["commits"]))
        switch_commit_btn.setEnabled(ok and bool(st["commits"]))
        back_latest_btn.setEnabled(ok and (has_branches or st["branch"] not in ("", "HEAD")))
        back_prev_btn.setEnabled(ok and bool(st["prev"]))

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

    def _fill_commits() -> None:
        commit_list.clear()
        cur = st["commit"]
        for c in st["commits"]:
            is_head = bool(cur) and (c["hash"].startswith(cur) or c["short"] == cur)
            mark = "●" if is_head else "○"
            it = QListWidgetItem(f"{mark}  {c['short']}    {c['date']}    {c['subject']}")
            it.setData(Qt.UserRole, c["hash"])
            it.setData(Qt.UserRole + 1, c["short"])
            if is_head:
                it.setToolTip("当前所在版本")
            commit_list.addItem(it)

    def _apply_info(data: dict, notice: str | None) -> None:
        st["busy"] = False
        if data.get("is_repo"):
            st["is_repo"] = True
            st["git_ok"] = True
            st["branch"] = str(data.get("branch") or "")
            st["commit"] = str(data.get("commit") or "")
            st["remote"] = str(data.get("remote") or "")
            st["commits"] = list(data.get("commits") or [])
            st["branches"] = list(data.get("branches") or [])
            st["upstream"] = data.get("upstream")
            if st["branch"] and st["branch"] != "HEAD":
                st["last_branch"] = st["branch"]

            b = st["branch"]
            rows["branch"].setText("未在分支上（单独提交状态）" if b == "HEAD" else (b or "—"))

            # 当前提交：短 hash + 提交日期 + 标题
            head_info = None
            for c in st["commits"]:
                if st["commit"] and (c["hash"].startswith(st["commit"]) or c["short"] == st["commit"]):
                    head_info = c
                    break
            if head_info is None and st["commits"]:
                head_info = st["commits"][0]
            if head_info:
                rows["commit"].setText(f"{head_info['short']} · {head_info['date']} · {head_info['subject']}")
                rows["commit"].setToolTip(head_info["hash"])
            else:
                rows["commit"].setText(st["commit"] or "—")
                rows["commit"].setToolTip("")

            rows["remote"].setText(st["remote"] or "未配置远程仓库")
            rows["remote"].setToolTip(st["remote"] or "")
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
            _fill_commits()
        else:
            st["is_repo"] = False
            st["git_ok"] = False
            st["branch"] = ""
            st["commit"] = ""
            st["remote"] = ""
            st["commits"] = []
            st["branches"] = []
            st["upstream"] = None
            rows["branch"].setText("—")
            rows["commit"].setText(data.get("reason") or "当前整合包未启用 git 版本信息，无法切换版本。")
            rows["commit"].setToolTip("")
            rows["remote"].setText("—")
            rows["remote"].setToolTip("")
            rows["upstream"].setText("—")
            rows["upstream"].setToolTip("")
            branch_combo.blockSignals(True)
            branch_combo.clear()
            branch_combo.blockSignals(False)
            commit_list.clear()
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

    def _on_switch_commit() -> None:
        if st["busy"] or not (st["is_repo"] and st["git_ok"]):
            return
        it = commit_list.currentItem()
        if it is None:
            QMessageBox.information(panel, "提示", "请先在提交历史列表中选中一个版本，再点击「切换到所选版本」。")
            return
        full = str(it.data(Qt.UserRole) or "")
        short = str(it.data(Qt.UserRole + 1) or full[:8])
        subject = ""
        for c in st["commits"]:
            if c["hash"] == full:
                short = c["short"]
                subject = c["subject"]
                break
        if not full:
            QMessageBox.warning(panel, "切换失败", "没有读到所选版本的信息，请点「刷新」后重试。")
            return
        if st["commit"] and (full.startswith(st["commit"]) or short == st["commit"]):
            QMessageBox.information(panel, "提示", "当前已经在这个版本上，无需切换。")
            return
        ans = QMessageBox.question(
            panel, "切换到所选版本",
            f"将把 ComfyUI 内核切到该提交：\n\n{short}  {subject}\n\n"
            "切换后可能影响插件兼容性，确定继续吗？\n（操作前请先停止 ComfyUI；只影响内核源码，不动模型和工作流）",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        _run_checkout(full, f"已切换到版本 {short}")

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
    refresh_btn.clicked.connect(lambda: _load_info(notice="已刷新版本信息"))
    fetch_btn.clicked.connect(_on_fetch)
    pull_btn.clicked.connect(_on_pull)
    switch_branch_btn.clicked.connect(_on_switch_branch)
    switch_commit_btn.clicked.connect(_on_switch_commit)
    back_latest_btn.clicked.connect(_on_back_latest)
    back_prev_btn.clicked.connect(_on_back_prev)
    _apply_enabled()
    _load_info()
