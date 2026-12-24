"""版本切换：小珠光「当前版本信息 + 提交历史」两卡式布局，保留全部能力。

保留能力：稳定版/开发版标签、刷新/检查更新/拉取最新、分支切换、回到最新、
返回切换前、按选中提交切换；所有 git 操作在后台线程执行，不跨线程操作控件；
只影响 ComfyUI 内核源码目录，不动模型与工作流；失败只给中文友好提示。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QPushButton, QSizePolicy, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from core import branding, gitops, ui
from core.bg import Bg as _Bg

TITLE = "版本切换"
ORDER = 4

_TAG_LIMIT = 60
_COMMIT_LIMIT = 200
_PAGE_SIZE = 50
_HEADERS = ["提交哈希", "日期", "作者", "提交信息"]


# ---------------- 后台线程里的纯函数 ----------------

def _fetch_history(comfy_dir: Path, git_exe: str, limit: int = _COMMIT_LIMIT) -> list[dict]:
    """读取最近 limit 条提交（含作者），用于小珠光四列提交历史表。"""
    rc, out = gitops.run_git(
        ["log", "-n", str(limit), "--date=format-local:%Y-%m-%d %H:%M:%S",
         "--pretty=format:%H%x1f%h%x1f%cd%x1f%an%x1f%s"],
        comfy_dir, timeout=30, git_exe=git_exe,
    )
    if rc != 0:
        return []
    rows: list[dict] = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 5 or not parts[0].strip():
            continue
        rows.append({
            "hash": parts[0].strip(), "short": parts[1].strip(),
            "date": parts[2].strip(), "author": parts[3].strip(),
            "subject": "\x1f".join(parts[4:]).strip(),
        })
    return rows


def _fetch_info(comfy_dir: Path, git_exe: str) -> dict:
    """读取 ComfyUI 内核目录的 git 信息；任何失败都转成友好原因，不抛异常。"""
    try:
        if not git_exe:
            return {"is_repo": False, "reason": "未找到 Git 程序，无法读取版本信息，请让助手协助处理。"}
        if not gitops.is_repo(comfy_dir):
            return {"is_repo": False, "reason": "当前整合包未启用 git 版本信息，无法切换版本。"}
        head = gitops.head_detail(comfy_dir, git_exe=git_exe) or {}
        tags = gitops.recent_tags(comfy_dir, _TAG_LIMIT, git_exe=git_exe)
        history = _fetch_history(comfy_dir, git_exe)
        branch = gitops.current_branch(comfy_dir, git_exe=git_exe)
        branches = gitops.branches(comfy_dir, git_exe=git_exe)
        remote = gitops.remote_url(comfy_dir, git_exe=git_exe)
        up = gitops.upstream_info(comfy_dir, git_exe=git_exe)
        if not head.get("hash") and not history:
            return {"is_repo": False, "reason": "无法读取 Git 版本信息，可能是仓库损坏或没有提交记录，请让助手协助处理。"}
        # 用提交历史补齐标签作者
        author_map = {h["hash"]: h.get("author", "") for h in history}
        author_short = {h["short"]: h.get("author", "") for h in history}
        for t in tags:
            if not t.get("author"):
                t["author"] = author_map.get(t.get("hash", "")) or author_short.get(t.get("short", "")) or ""
        missing = list(dict.fromkeys(t["hash"] for t in tags if not t.get("author")))
        if missing:
            rc_a, out_a = gitops.run_git(
                ["log", "--no-walk=unsorted", "--format=%H%x1f%an"] + missing[:80],
                comfy_dir, timeout=30, git_exe=git_exe,
            )
            if rc_a == 0:
                extra = {}
                for line in out_a.splitlines():
                    parts = line.split("\x1f", 1)
                    if len(parts) == 2:
                        extra[parts[0].strip()] = parts[1].strip()
                for t in tags:
                    if not t.get("author"):
                        t["author"] = extra.get(t.get("hash", "")) or "-"
            else:
                for t in tags:
                    if not t.get("author"):
                        t["author"] = "-"
        return {
            "is_repo": True, "branch": branch, "head": head,
            "tags": tags, "history": history, "commits": history,
            "branches": branches, "remote": remote, "upstream": up,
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
    lay.setContentsMargins(0, 0, 0, 10)
    lay.setSpacing(12)
    cfg = app.config
    d = cfg.get("defaults", {}) or {}
    root = Path(str(d.get("comfyui_root", "") or ""))
    comfy_dir = root / "ComfyUI"
    port = int(d.get("port", 8188) or 8188)
    pal = branding.palette_for(branding.theme_key(cfg))

    # ---------- 标题 ----------
    head = QLabel("ComfyUI 内核版本管理")
    head.setObjectName("PageTitle")
    lay.addWidget(head)

    # ---------- 卡片一：当前版本信息 + 操作按钮 ----------
    info_card = QFrame()
    info_card.setObjectName("Card")
    iv = QVBoxLayout(info_card)
    iv.setContentsMargins(18, 14, 18, 14)
    iv.setSpacing(8)
    grid = QVBoxLayout()
    grid.setSpacing(6)
    rows: dict[str, QLabel] = {}
    for key, text in (("branch", "内核分支"), ("head", "内核提交"), ("upstream", "远程状态")):
        row = QHBoxLayout()
        row.setSpacing(10)
        k = QLabel(text)
        k.setObjectName("Muted")
        k.setFixedWidth(72)
        v = QLabel("检测中…")
        v.setWordWrap(True)
        v.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        v.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row.addWidget(k)
        row.addWidget(v, 1)
        grid.addLayout(row)
        rows[key] = v
    iv.addLayout(grid)

    btn_row = QHBoxLayout()
    btn_row.setSpacing(10)
    update_btn = QPushButton("更 新")
    update_btn.setCursor(Qt.PointingHandCursor)
    update_btn.setToolTip("把当前分支更新到远程最新（仅快进合并，不动模型和工作流）")
    update_btn.setStyleSheet(
        f"background: {pal['primary']}; color: {pal['primary_text']};"
        " border: none; border-radius: 6px; padding: 7px 20px; font-size: 12px; font-weight: 600;"
    )
    switch_btn = QPushButton("切换到所选提交")
    switch_btn.setCursor(Qt.PointingHandCursor)
    switch_btn.setToolTip("切换 ComfyUI 到提交历史中选中的版本")
    switch_btn.setStyleSheet(
        f"background: {pal['primary']}; color: {pal['primary_text']};"
        " border: none; border-radius: 6px; padding: 7px 16px; font-size: 12px; font-weight: 600;"
    )
    refresh_remote_btn = QPushButton("刷新提交历史 (远端)")
    refresh_remote_btn.setCursor(Qt.PointingHandCursor)
    refresh_remote_btn.setToolTip("从远程仓库拉取最新的提交历史")
    refresh_remote_btn.setStyleSheet(
        f"background: {pal['primary']}; color: {pal['primary_text']};"
        " border: none; border-radius: 6px; padding: 7px 16px; font-size: 12px; font-weight: 600;"
    )
    for b in (update_btn, switch_btn, refresh_remote_btn):
        btn_row.addWidget(b)
    btn_row.addStretch(1)
    iv.addLayout(btn_row)
    lay.addWidget(info_card)

    # ---------- 卡片二：提交历史 + 工具栏 + 表格 + 分页 ----------
    history_card = QFrame()
    history_card.setObjectName("Card")
    cv = QVBoxLayout(history_card)
    cv.setContentsMargins(18, 14, 18, 14)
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
    table.setToolTip("选中一条提交后点「切换到所选提交」，或双击该行直接切换")
    hh = table.horizontalHeader()
    hh.setHighlightSections(False)
    hh.setSectionResizeMode(0, QHeaderView.Fixed)
    hh.setSectionResizeMode(1, QHeaderView.Fixed)
    hh.setSectionResizeMode(2, QHeaderView.Fixed)
    hh.setSectionResizeMode(3, QHeaderView.Stretch)
    table.setColumnWidth(0, 96)
    table.setColumnWidth(1, 150)
    table.setColumnWidth(2, 150)
    cv.addWidget(table, 1)

    page_row = QHBoxLayout()
    page_row.setSpacing(8)
    page_lbl = QLabel("第 1/1 页")
    page_lbl.setObjectName("Muted")
    prev_page_btn = QPushButton("上一页")
    prev_page_btn.setCursor(Qt.PointingHandCursor)
    next_page_btn = QPushButton("下一页")
    next_page_btn.setCursor(Qt.PointingHandCursor)
    page_row.addStretch(1)
    page_row.addWidget(prev_page_btn)
    page_row.addWidget(page_lbl)
    page_row.addWidget(next_page_btn)
    cv.addLayout(page_row)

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
    lay.addWidget(history_card, 1)

    bg = _Bg(panel)
    git_exe = gitops.find_git(cfg)
    st: dict = {
        "busy": False, "is_repo": False, "git_ok": False,
        "tab": "stable", "page": 1, "selected": None,
        "branch": "", "head": {}, "tags": [], "history": [],
        "branches": [], "remote": "", "upstream": None,
        "prev": "", "last_branch": "",
    }

    mono = QFont("Consolas")
    mono.setPointSize(9)

    # ---------- 小工具 ----------
    def _set_status(text: str) -> None:
        status_lbl.setText(text)

    def _restart_suffix() -> str:
        return ui.restart_suffix(app, port)

    def _current_items() -> list[dict]:
        return st["tags"] if st["tab"] == "stable" else st["history"]

    def _total_pages() -> int:
        return max(1, (len(_current_items()) + _PAGE_SIZE - 1) // _PAGE_SIZE)

    def _apply_enabled() -> None:
        busy = st["busy"]
        ok = bool(st["is_repo"] and st["git_ok"]) and not busy
        for b in (refresh_btn, tab_stable, tab_dev):
            b.setEnabled(not busy)
        for b in (update_btn, switch_btn, refresh_remote_btn,
                  fetch_btn, pull_btn, prev_page_btn, next_page_btn):
            b.setEnabled(ok)
        switch_btn.setEnabled(ok and st["selected"] is not None)
        has_branches = bool(st["branches"])
        branch_combo.setEnabled(ok and has_branches)
        switch_branch_btn.setEnabled(ok and has_branches)
        back_latest_btn.setEnabled(ok and (has_branches or st["branch"] not in ("", "HEAD")))
        back_prev_btn.setEnabled(ok and bool(st["prev"]))
        prev_page_btn.setEnabled(ok and st["page"] > 1)
        next_page_btn.setEnabled(ok and st["page"] < _total_pages())

    # ---------- 表格渲染（仅主线程） ----------
    def _render_table() -> None:
        items = _current_items()
        st["page"] = min(max(1, st["page"]), _total_pages())
        start = (st["page"] - 1) * _PAGE_SIZE
        visible = items[start:start + _PAGE_SIZE]
        head_hash = str(st["head"].get("hash") or "")
        head_short = str(st["head"].get("short") or "")

        table.blockSignals(True)
        table.setRowCount(len(visible))
        for r, it in enumerate(visible):
            item_hash = str(it.get("hash") or "")
            short = str(it.get("short") or item_hash[:7])
            is_cur = bool(head_hash) and (
                item_hash == head_hash or head_hash.startswith(item_hash) or short == head_short
            )
            if st["tab"] == "stable":
                tag = str(it.get("tag") or "")
                subject = str(it.get("subject") or "")
                content = f"{tag} · {subject}" if (tag and subject and tag not in subject) else (tag or subject)
                ref = str(it.get("ref") or tag or item_hash)
            else:
                content = str(it.get("subject") or "")
                ref = item_hash
            vals = [short, str(it.get("date") or ""), str(it.get("author") or "-"), content]
            for c, text in enumerate(vals):
                cell = QTableWidgetItem(text)
                cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
                if c == 0:
                    cell.setFont(mono)
                    cell.setData(Qt.UserRole, ref)
                    cell.setData(Qt.UserRole + 1, short)
                    cell.setData(Qt.UserRole + 2, content)
                if is_cur:
                    f = cell.font()
                    f.setBold(True)
                    cell.setFont(f)
                    cell.setForeground(QColor(pal["primary"]))
                    cell.setToolTip("当前所在版本")
                if c == 3:
                    cell.setToolTip(content)
                table.setItem(r, c, cell)
        table.blockSignals(False)
        if st["selected"] is not None and st["selected"] < table.rowCount():
            table.selectRow(st["selected"])
        else:
            st["selected"] = None

        page_lbl.setText(f"第 {st['page']}/{_total_pages()} 页")
        tab_stable.setText(f"稳定版（{len(st['tags'])}）" if st["is_repo"] else "稳定版")
        tab_dev.setText(f"开发版（{len(st['history'])}）" if st["is_repo"] else "开发版")
        if st["is_repo"]:
            tab_hint.setText(
                f"显示最近 {len(st['tags'])} 个稳定版标签" if st["tab"] == "stable"
                else f"显示最近 {len(st['history'])} 条提交"
            )
        else:
            tab_hint.setText("")

    def _switch_tab(which: str) -> None:
        if st["busy"]:
            return
        st["tab"] = which
        st["page"] = 1
        st["selected"] = None
        tab_stable.setChecked(which == "stable")
        tab_dev.setChecked(which == "dev")
        _render_table()
        _apply_enabled()

    def _on_page(delta: int) -> None:
        if st["busy"]:
            return
        st["page"] = min(max(1, st["page"] + delta), _total_pages())
        st["selected"] = None
        _render_table()
        _apply_enabled()

    table.itemSelectionChanged.connect(lambda: _on_select_row())

    def _on_select_row() -> None:
        row = table.currentRow()
        st["selected"] = row if row >= 0 else None
        _apply_enabled()

    table.cellDoubleClicked.connect(lambda row, col: _on_switch_selected())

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
            st["history"] = list(data.get("history") or [])
            st["branches"] = list(data.get("branches") or [])
            st["remote"] = str(data.get("remote") or "")
            st["upstream"] = data.get("upstream")
            if st["branch"] and st["branch"] != "HEAD":
                st["last_branch"] = st["branch"]
            st["selected"] = None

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
            _fill_branches()
            _render_table()
        else:
            reason = str(data.get("reason") or "当前整合包未启用 git 版本信息，无法切换版本。")
            st["is_repo"] = False
            st["git_ok"] = False
            st["branch"] = ""
            st["head"] = {}
            st["tags"] = []
            st["history"] = []
            st["branches"] = []
            st["remote"] = ""
            st["upstream"] = None
            st["selected"] = None
            rows["branch"].setText("—")
            rows["head"].setText(reason)
            rows["upstream"].setText("—")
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

    def _on_switch_selected() -> None:
        if st["selected"] is None or st["selected"] >= table.rowCount():
            QMessageBox.information(panel, "提示", "请先在提交历史中选中一条提交记录。")
            return
        c0 = table.item(st["selected"], 0)
        if c0 is None:
            return
        ref = str(c0.data(Qt.UserRole) or "")
        short = str(c0.data(Qt.UserRole + 1) or "")
        label = str(c0.data(Qt.UserRole + 2) or short)
        if not ref:
            return
        _confirm_switch(ref, label[:40], short)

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
    prev_page_btn.clicked.connect(lambda: _on_page(-1))
    next_page_btn.clicked.connect(lambda: _on_page(1))
    refresh_btn.clicked.connect(lambda: _load_info(notice="已刷新版本信息"))
    refresh_remote_btn.clicked.connect(_on_fetch)
    fetch_btn.clicked.connect(_on_fetch)
    update_btn.clicked.connect(_on_pull)
    pull_btn.clicked.connect(_on_pull)
    switch_btn.clicked.connect(_on_switch_selected)
    switch_branch_btn.clicked.connect(_on_switch_branch)
    back_latest_btn.clicked.connect(_on_back_latest)
    back_prev_btn.clicked.connect(_on_back_prev)
    _apply_enabled()
    _load_info()
