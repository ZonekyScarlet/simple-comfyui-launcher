"""环境同步页：把当前 ComfyUI 内核 + git 插件清单手动发布到启动器仓库的 sync 分支，
或检查远端快照并把当前环境同步到发布的版本。

学生端：检查更新 → 查看差异 → 确认同步（只增改，不动本地多出的插件，不提示）。
老师端：选择发布目录 → 发布当前环境（手动触发）。
"""
from __future__ import annotations

import queue
import socket
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from core import envsync
from core.config import save_config

TITLE = "环境同步"
ORDER = 7


class _Bg:
    def __init__(self, parent):
        self._q: "queue.Queue" = queue.Queue()
        self._timer = QTimer(parent)
        self._timer.timeout.connect(self._drain)
        self._timer.start(100)

    def run(self, fn, callback, on_error=None) -> None:
        def _target():
            try:
                self._q.put((callback, fn(), None))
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


def _card() -> QFrame:
    f = QFrame()
    f.setObjectName("Card")
    return f


def _fmt_time(iso: str) -> str:
    s = str(iso or "")
    try:
        return s[:19].replace("T", " ")
    except Exception:  # noqa: BLE001
        return s


def register(app, panel) -> None:
    outer = panel.layout()
    cfg = app.config
    defaults = cfg.get("defaults", {}) or {}
    port = int(defaults.get("port", 8188) or 8188)
    sync_cfg = cfg.setdefault("sync", {})

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    body = QWidget()
    body.setObjectName("ScrollBody")
    lay = QVBoxLayout(body)
    lay.setContentsMargins(0, 0, 8, 8)
    lay.setSpacing(14)
    scroll.setWidget(body)
    outer.addWidget(scroll)

    head = QLabel("环境同步")
    head.setObjectName("PageTitle")
    lay.addWidget(head)
    sub = QLabel("把当前 ComfyUI 内核版本和插件清单发布到启动器仓库的 sync 分支，其他同学可一键同步到你的版本")
    sub.setObjectName("PageSub")
    sub.setWordWrap(True)
    lay.addWidget(sub)

    bg = _Bg(panel)
    st: dict = {
        "busy_check": False, "busy_sync": False, "busy_pub": False,
        "current": None, "remote": None, "diff": None,
    }

    # ---------- 当前环境 ----------
    cur_card = _card()
    cv = QVBoxLayout(cur_card)
    cv.setContentsMargins(20, 14, 20, 14)
    cv.setSpacing(8)
    ct = QLabel("当前环境")
    ct.setObjectName("H2")
    cv.addWidget(ct)
    cur_core = QLabel("内核：读取中…")
    cur_core.setWordWrap(True)
    cur_core.setTextInteractionFlags(Qt.TextSelectableByMouse)
    cur_plugins = QLabel("插件：读取中…")
    cur_plugins.setWordWrap(True)
    cv.addWidget(cur_core)
    cv.addWidget(cur_plugins)
    lay.addWidget(cur_card)

    def _apply_current(snap: dict | None) -> None:
        if not snap:
            cur_core.setText("内核：未读取到（请确认整合包路径与 git 仓库）")
            cur_plugins.setText("插件：未读取到")
            return
        core = snap.get("core", {}) or {}
        if core.get("commit"):
            branch = core.get("branch") or "单独提交"
            cur_core.setText(f"内核：{core.get('short', '')}（{_fmt_time(core.get('date', ''))}）· 分支 {branch}")
            cur_core.setToolTip(f"{core.get('commit', '')}  {core.get('subject', '')}")
        else:
            cur_core.setText("内核：未读取到 ComfyUI 的 git 信息")
            cur_core.setToolTip("")
        cnt = snap.get("counts", {}) or {}
        cur_plugins.setText(f"git 插件：{cnt.get('plugins', len(snap.get('plugins', [])))} 个（其中禁用 {cnt.get('disabled', 0)} 个）")

    # ---------- 同步区（学生端） ----------
    sync_card = _card()
    sv = QVBoxLayout(sync_card)
    sv.setContentsMargins(20, 14, 20, 16)
    sv.setSpacing(10)
    s_head = QHBoxLayout()
    s_title = QLabel("同步到发布的版本")
    s_title.setObjectName("H2")
    s_head.addWidget(s_title)
    s_head.addStretch(1)
    check_btn = QPushButton("检查更新")
    check_btn.setCursor(Qt.PointingHandCursor)
    check_btn.setToolTip("读取发布在 sync 分支的最新环境快照，不会改动本地文件")
    s_head.addWidget(check_btn)
    sv.addLayout(s_head)

    snap_info = QLabel("尚未检查")
    snap_info.setObjectName("Muted")
    snap_info.setWordWrap(True)
    sv.addWidget(snap_info)

    diff_table = QTableWidget(0, 3)
    diff_table.setObjectName("VersionsTable")
    diff_table.setHorizontalHeaderLabels(["操作", "插件 / 项目", "说明"])
    diff_table.verticalHeader().setVisible(False)
    diff_table.verticalHeader().setDefaultSectionSize(32)
    diff_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    diff_table.setSelectionBehavior(QAbstractItemView.SelectRows)
    diff_table.setSelectionMode(QAbstractItemView.SingleSelection)
    diff_table.setShowGrid(False)
    diff_table.setAlternatingRowColors(True)
    hh = diff_table.horizontalHeader()
    hh.setHighlightSections(False)
    hh.setSectionResizeMode(0, QHeaderView.Fixed)
    hh.setSectionResizeMode(1, QHeaderView.Fixed)
    hh.setSectionResizeMode(2, QHeaderView.Stretch)
    diff_table.setColumnWidth(0, 82)
    diff_table.setColumnWidth(1, 220)
    diff_table.setMinimumHeight(118)
    diff_table.setMaximumHeight(190)
    sv.addWidget(diff_table)

    s_foot = QHBoxLayout()
    s_foot.setSpacing(10)
    sync_btn = QPushButton("同步到这个版本")
    sync_btn.setEnabled(False)
    sync_btn.setCursor(Qt.PointingHandCursor)
    sync_btn.setToolTip("把内核版本与插件同步到最新快照（只增改，不动你本地额外装的插件）")
    s_foot.addWidget(sync_btn)
    sync_status = QLabel("就绪")
    sync_status.setObjectName("Muted")
    sync_status.setWordWrap(True)
    s_foot.addWidget(sync_status, 1)
    sv.addLayout(s_foot)
    lay.addWidget(sync_card)

    # ---------- 发布区（老师端） ----------
    pub_card = _card()
    pv = QVBoxLayout(pub_card)
    pv.setContentsMargins(20, 14, 20, 16)
    pv.setSpacing(10)
    p_title = QLabel("发布当前环境（手动）")
    p_title.setObjectName("H2")
    pv.addWidget(p_title)
    p_hint = QLabel("点击发布后，会把当前内核提交与 git 插件清单（仓库地址、commit、启停状态）写入启动器仓库的 sync 分支并推送；"
                    "不会上传模型、工作流和本地个人配置。")
    p_hint.setObjectName("Muted")
    p_hint.setWordWrap(True)
    pv.addWidget(p_hint)

    dir_row = QHBoxLayout()
    dir_row.setSpacing(8)
    dir_lbl = QLabel("发布仓库目录")
    dir_lbl.setObjectName("Muted")
    dir_row.addWidget(dir_lbl)
    dir_edit = QLineEdit(str(sync_cfg.get("local_dir") or ""))
    dir_edit.setPlaceholderText("启动器仓库的本地克隆目录，例如 D:\\Comfyui启动器项目\\.sync-repo")
    dir_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    dir_row.addWidget(dir_edit, 1)
    browse_btn = QPushButton("选择目录…")
    browse_btn.setCursor(Qt.PointingHandCursor)
    dir_row.addWidget(browse_btn)
    pv.addLayout(dir_row)

    p_foot = QHBoxLayout()
    p_foot.setSpacing(10)
    pub_btn = QPushButton("发布当前环境")
    pub_btn.setCursor(Qt.PointingHandCursor)
    p_foot.addWidget(pub_btn)
    pub_status = QLabel("就绪")
    pub_status.setObjectName("Muted")
    pub_status.setWordWrap(True)
    p_foot.addWidget(pub_status, 1)
    pv.addLayout(p_foot)
    lay.addWidget(pub_card)
    lay.addStretch(1)

    # ---------- 小工具 ----------
    def _port_open() -> bool:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            return False

    def _comfy_running() -> bool:
        try:
            if getattr(getattr(app, "proc", None), "state", "") == "running":
                return True
        except Exception:  # noqa: BLE001
            pass
        return _port_open()

    def _refresh_buttons() -> None:
        base_busy = st["busy_check"] or st["busy_sync"] or st["busy_pub"]
        check_btn.setEnabled(not base_busy)
        browse_btn.setEnabled(not base_busy)
        pub_btn.setEnabled(not st["busy_pub"])
        dir_edit.setEnabled(not st["busy_pub"])
        can_sync = (not base_busy) and bool(st.get("diff")) and bool(st["diff"].get("summary", {}).get("changes", 0) > 0)
        sync_btn.setEnabled(can_sync)

    def _fill_table(diff: dict | None) -> None:
        diff_table.setRowCount(0)
        if not diff:
            return
        rows: list[tuple[str, str, str]] = []
        core = diff.get("core", {}) or {}
        if core.get("needed"):
            rows.append(("切换内核", "ComfyUI 内核",
                         f"{core.get('current_short') or '—'} → {core.get('target_short') or '—'}"))
        for a in diff.get("plugins") or []:
            act = a.get("action")
            name = a.get("name", "")
            if act == "install":
                extra = "（同步后为禁用状态）" if a.get("target_disabled") else ""
                rows.append(("安装插件", name, f"新增 {a.get('short', '')}{extra}"))
            elif act == "update":
                rows.append(("更新插件", name, f"{a.get('current_commit', '')} → {a.get('short', '')}"))
            elif act == "toggle":
                rows.append(("禁用插件" if a.get("target_disabled") else "启用插件", name,
                             "同步后设为禁用" if a.get("target_disabled") else "同步后恢复启用"))
            elif act == "conflict":
                rows.append(("跳过", name, "仓库来源与快照不同，保留本地版本，不处理"))
        diff_table.setRowCount(len(rows))
        for r, (op, name, desc) in enumerate(rows):
            for c, text in enumerate((op, name, desc)):
                cell = QTableWidgetItem(text)
                cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
                cell.setToolTip(text)
                diff_table.setItem(r, c, cell)

    # ---------- 后台任务 ----------
    def _do_check() -> dict:
        snap, src, err = envsync.check_remote(app.config)
        try:
            cur = envsync.snapshot_local(app.config)
        except Exception:  # noqa: BLE001
            cur = None
        diff = envsync.compute_diff(snap, cur) if (snap and cur) else None
        return {"snap": snap, "src": src, "err": err, "cur": cur, "diff": diff}

    def _after_check(res: dict) -> None:
        st["busy_check"] = False
        _refresh_buttons()
        if not isinstance(res, dict):
            sync_status.setText("检查失败，请稍后重试")
            return
        if res.get("cur"):
            st["current"] = res["cur"]
            _apply_current(res["cur"])
        snap = res.get("snap")
        diff = res.get("diff")
        if res.get("err") or not snap or not diff:
            st["remote"] = None
            st["diff"] = None
            snap_info.setText("尚未获取到发布的环境快照（可能还没发布或网络不可用）")
            _fill_table(None)
            sync_status.setText("未获取到可用快照")
            _refresh_buttons()
            return
        st["remote"] = snap
        st["diff"] = diff
        core = snap.get("core", {}) or {}
        cnt = snap.get("counts", {}) or {}
        snap_info.setText(
            f"最新快照：{_fmt_time(snap.get('created_at', ''))} · "
            f"内核 {core.get('short', '—')}（{core.get('subject', '')}）· "
            f"插件 {cnt.get('plugins', len(snap.get('plugins', [])))} 个"
        )
        _fill_table(diff)
        s = diff.get("summary", {}) or {}
        changes = int(s.get("changes", 0))
        if changes > 0:
            parts = []
            if s.get("core_changed"):
                parts.append("内核 1")
            if s.get("install"):
                parts.append(f"安装 {s.get('install')}")
            if s.get("update"):
                parts.append(f"更新 {s.get('update')}")
            if s.get("toggle"):
                parts.append(f"启停 {s.get('toggle')}")
            if s.get("conflict"):
                parts.append(f"跳过 {s.get('conflict')}")
            sync_status.setText("发现可同步内容：" + "、".join(parts))
        else:
            sync_status.setText("已是最新环境，无需同步" if not s.get("conflict") else "已是最新（有来源不同的插件被跳过）")
        _refresh_buttons()

    def _on_check(silent: bool = False) -> None:
        if st["busy_check"] or st["busy_sync"] or st["busy_pub"]:
            return
        st["busy_check"] = True
        if not silent:
            sync_status.setText("正在检查更新…")
        _refresh_buttons()
        bg.run(_do_check, _after_check, lambda err: _after_check({}))

    def _check_current_only() -> None:
        bg.run(envsync.snapshot_local, lambda cur: (st.__setitem__("current", cur), _apply_current(cur)),
               lambda err: cur_core.setText("内核：读取失败"))

    # ---------- 按钮动作 ----------
    def _on_check_click() -> None:
        _on_check(silent=False)

    def _on_sync() -> None:
        if st["busy_sync"] or st["busy_check"] or st["busy_pub"]:
            return
        diff = st.get("diff")
        target = st.get("remote")
        if not diff or not target or diff.get("summary", {}).get("changes", 0) <= 0:
            return
        if _comfy_running():
            QMessageBox.warning(panel, "请先停止 ComfyUI",
                                "同步会切换内核版本与插件版本，请先停止 ComfyUI 再点「同步到这个版本」。")
            return
        s = diff.get("summary", {}) or {}
        lines = []
        if s.get("core_changed"):
            lines.append("· 切换 ComfyUI 内核版本")
        if s.get("install"):
            lines.append(f"· 安装 {s.get('install')} 个插件")
        if s.get("update"):
            lines.append(f"· 更新 {s.get('update')} 个插件")
        if s.get("toggle"):
            lines.append(f"· 调整 {s.get('toggle')} 个插件的启停状态")
        if s.get("conflict"):
            lines.append(f"· 跳过 {s.get('conflict')} 个来源不同的插件")
        text = ("确定把当前环境同步到发布的这个版本吗？\n\n" + "\n".join(lines) +
                "\n\n只同步内核与 git 插件；不会改动你的模型、工作流和额外安装的插件。\n"
                "同步完成后需重启 ComfyUI 生效。")
        ans = QMessageBox.question(panel, "同步环境", text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        st["busy_sync"] = True
        sync_status.setText("正在同步环境，请稍候…")
        _refresh_buttons()
        cur_diff, cur_target = diff, target
        bg.run(
            lambda: envsync.apply_snapshot(app.config, cur_target, cur_diff),
            _after_sync,
            lambda err: _after_sync({"applied": [], "failed": [{"name": "同步", "reason": "执行出错"}], "skipped": [], "core": "failed"}),
        )

    def _after_sync(res: dict) -> None:
        st["busy_sync"] = False
        _refresh_buttons()
        if not isinstance(res, dict):
            res = {"applied": [], "failed": [{"name": "同步", "reason": "执行出错"}], "skipped": [], "core": "failed"}
        applied = res.get("applied") or []
        failed = res.get("failed") or []
        skipped = res.get("skipped") or []
        core_res = res.get("core", "noop")
        msgs = []
        if core_res == "ok":
            msgs.append("内核已切换")
        elif core_res == "failed":
            msgs.append("内核切换失败")
        if applied:
            msgs.append(f"插件已处理 {len(applied)} 个")
        if failed:
            msgs.append(f"插件失败 {len(failed)} 个")
        if skipped:
            msgs.append(f"跳过 {len(skipped)} 个")
        summary = "，".join(msgs) if msgs else "没有需要处理的内容"
        sync_status.setText(f"同步结束：{summary}。建议重启 ComfyUI 后生效。")
        detail_lines = [summary]
        if failed:
            detail_lines.append("失败：" + "、".join(f"{f.get('name', '')}（{f.get('reason', '')}）" for f in failed[:8]))
        if applied:
            detail_lines.append("已处理：" + "、".join(applied[:10]) + (" 等" if len(applied) > 10 else ""))
        box = QMessageBox.information if not failed and core_res != "failed" else QMessageBox.warning
        box(panel, "同步完成" if box is QMessageBox.information else "同步结束（部分未完成）",
            "\n".join(detail_lines) + "\n\n重启 ComfyUI 后生效；模型与额外插件未改动。")
        # 刷新当前环境与差异
        _on_check(silent=True)

    def _on_browse() -> None:
        start = dir_edit.text().strip() or str(Path.cwd())
        d = QFileDialog.getExistingDirectory(panel, "选择发布仓库目录（启动器仓库本地克隆）", start)
        if d:
            dir_edit.setText(d)
            sync_cfg["local_dir"] = d
            try:
                save_config(app.config)
            except Exception:  # noqa: BLE001
                pass

    def _on_publish() -> None:
        if st["busy_pub"]:
            return
        d = dir_edit.text().strip()
        if not d:
            QMessageBox.information(panel, "提示", "请先选择发布仓库目录（启动器仓库的本地克隆目录）。")
            return
        sync_cfg["local_dir"] = d
        try:
            save_config(app.config)
        except Exception:  # noqa: BLE001
            pass
        ans = QMessageBox.question(
            panel, "发布当前环境",
            "确定把当前环境发布到 sync 分支吗？\n\n"
            "会提交：内核版本 + git 插件清单（地址 / commit / 启停状态）。\n"
            "不会上传模型、工作流和本地个人配置。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        st["busy_pub"] = True
        pub_status.setText("正在生成快照并推送到 sync 分支，请稍候…")
        _refresh_buttons()
        bg.run(
            lambda: envsync.publish(app.config),
            _after_publish,
            lambda err: _after_publish({"ok": False, "message": "发布过程出错"}),
        )

    def _after_publish(res: dict) -> None:
        st["busy_pub"] = False
        _refresh_buttons()
        if not isinstance(res, dict):
            res = {"ok": False, "message": "发布过程出错"}
        if res.get("ok"):
            snap = res.get("snapshot") or {}
            core = snap.get("core", {}) or {}
            cnt = snap.get("counts", {}) or {}
            pub_status.setText(f"发布成功：{res.get('message', '')}（快照 {snap.get('snapshot_id', '')}）")
            QMessageBox.information(
                panel, "发布成功",
                f"{res.get('message', '')}\n\n"
                f"快照编号：{snap.get('snapshot_id', '')}\n"
                f"内核：{core.get('short', '')}（{core.get('subject', '')}）\n"
                f"插件：{cnt.get('plugins', len(snap.get('plugins', [])))} 个（禁用 {cnt.get('disabled', 0)} 个）\n\n"
                "其他同学在「环境同步」里点「检查更新」即可同步。",
            )
            _on_check(silent=True)
        else:
            msg = str(res.get("message") or "发布失败")
            pub_status.setText(f"发布失败：{msg}")
            QMessageBox.warning(
                panel, "发布失败",
                msg + "\n\n请检查：\n· 发布目录是否为启动器仓库的本地克隆\n· 本机 Git 是否已登录 GitHub 且有推送权限\n· 仓库默认分支外是否允许创建 sync 分支",
            )

    # ---------- 信号与初始化 ----------
    check_btn.clicked.connect(_on_check_click)
    sync_btn.clicked.connect(_on_sync)
    browse_btn.clicked.connect(_on_browse)
    pub_btn.clicked.connect(_on_publish)
    _refresh_buttons()

    # 首次进入：读取当前环境；auto_check 且配置了快照地址时静默检查远端
    auto_check = bool(sync_cfg.get("auto_check", True)) and bool(sync_cfg.get("feed_url"))
    if auto_check:
        _on_check(silent=True)
    else:
        _check_current_only()
