"""环境同步页：检查远端快照并把当前环境同步到发布的版本。

学生端：检查更新 → 查看差异 → 确认同步（只增改，不动本地多出的插件，不提示）。
发布端：由独立脚本 tools/publish_env.py 执行，启动器内不提供上传入口。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import envsync, plugin, ui
from core.bg import Bg as _Bg
from core.ui import card as _card

TITLE = "课程环境同步"
ORDER = 7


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

    head = QLabel("课程环境同步")
    head.setObjectName("PageTitle")
    lay.addWidget(head)
    sub = QLabel("同步最新课程插件与内核，不会覆盖自己安装的插件，课程插件会同步课程版本")
    sub.setObjectName("PageSub")
    sub.setWordWrap(True)
    lay.addWidget(sub)

    bg = _Bg(panel)
    st: dict = {
        "busy_check": False, "busy_sync": False,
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
    cur_env = QLabel("前端 检测中 · PyTorch 检测中 · 加速组件 0 个 · 核心包 0 个")
    cur_env.setWordWrap(True)
    cur_env.setTextInteractionFlags(Qt.TextSelectableByMouse)
    cv.addWidget(cur_core)
    cv.addWidget(cur_plugins)
    cv.addWidget(cur_env)
    lay.addWidget(cur_card)

    def _apply_current(snap: dict | None) -> None:
        if not snap:
            cur_core.setText("内核：未读取到（请确认整合包路径与 git 仓库）")
            cur_plugins.setText("插件：未读取到")
            cur_env.setText("前端 — · PyTorch — · 加速组件 0 个 · 核心包 0 个")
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
        fe_ver = str(((snap.get("frontend") or {}) if isinstance(snap.get("frontend"), dict) else {}).get("version") or "")
        torch_ver = str(((snap.get("torch") or {}) if isinstance(snap.get("torch"), dict) else {}).get("torch") or "")
        cur_env.setText(
            f"前端 {fe_ver or '未检测'} · PyTorch {torch_ver or '未检测'} · "
            f"加速组件 {len(snap.get('accel') or [])} 个 · 核心包 {len(snap.get('packages') or {})} 个"
        )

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
    diff_table.setMaximumHeight(260)
    sv.addWidget(diff_table)

    s_foot = QHBoxLayout()
    s_foot.setSpacing(10)
    sync_btn = QPushButton("同步到这个版本")
    sync_btn.setEnabled(False)
    sync_btn.setCursor(Qt.PointingHandCursor)
    sync_btn.setToolTip("按快照对齐内核与插件 commit（可能高于或低于本地当前版本，不动你本地额外装的插件）")
    s_foot.addWidget(sync_btn)
    sync_status = QLabel("就绪")
    sync_status.setObjectName("Muted")
    sync_status.setWordWrap(True)
    s_foot.addWidget(sync_status, 1)
    sv.addLayout(s_foot)
    lay.addWidget(sync_card)
    lay.addStretch(1)

    # ---------- 小工具 ----------
    def _refresh_buttons() -> None:
        base_busy = st["busy_check"] or st["busy_sync"]
        check_btn.setEnabled(not base_busy)
        can_sync = (not base_busy) and bool(st.get("diff")) and bool(st["diff"].get("summary", {}).get("changes", 0) > 0)
        sync_btn.setEnabled(can_sync)

    def _fill_table(diff: dict | None) -> None:
        diff_table.setRowCount(0)
        if not diff:
            return
        rows: list[tuple[str, str, str]] = []
        core = diff.get("core", {}) or {}
        if core.get("needed"):
            rows.append(("对齐内核", "ComfyUI 内核",
                         f"本地 {core.get('current_short') or '—'} → 快照 {core.get('target_short') or '—'}"))
        fe = diff.get("frontend", {}) or {}
        if fe.get("needed"):
            rows.append(("切换前端", "ComfyUI 前端",
                         f"本地 {fe.get('current') or '未安装'} → 快照 {fe.get('target') or '—'}"))
        td = diff.get("torch", {}) or {}
        if td.get("needed"):
            extra = f"（CUDA {td.get('cuda')}）" if td.get("cuda") else ""
            rows.append(("切换 PyTorch", "PyTorch 环境",
                         f"本地 {td.get('current') or '未检测'} → 快照 {td.get('target') or '—'}{extra}"))
        for a in diff.get("accel") or []:
            act = a.get("action")
            name = a.get("name", "")
            if act == "install":
                rows.append(("安装组件", name, f"快照版本 {a.get('target') or '—'}"))
            elif act == "update":
                rows.append(("对齐组件", name, f"本地 {a.get('current') or '—'} → 快照 {a.get('target') or '—'}"))
            elif act == "toggle":
                rows.append(("启用组件" if a.get("enabled") else "禁用组件", name,
                             "同步后设为启用" if a.get("enabled") else "同步后设为禁用"))
        for p in diff.get("packages") or []:
            act = p.get("action")
            name = p.get("name", "")
            if act == "install":
                rows.append(("安装依赖包", name, f"快照版本 {p.get('target') or '—'}"))
            elif act == "update":
                rows.append(("对齐依赖包", name, f"本地 {p.get('current') or '—'} → 快照 {p.get('target') or '—'}"))
        for a in diff.get("plugins") or []:
            act = a.get("action")
            name = a.get("name", "")
            if act == "install":
                extra = "（同步后为禁用状态）" if a.get("target_disabled") else ""
                rows.append(("安装插件", name, f"快照新增 {a.get('short', '')}{extra}"))
            elif act == "update":
                rows.append(("对齐版本", name,
                             f"本地 {a.get('current_commit', '')} → 快照 {a.get('short', '')}"))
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
            if s.get("frontend_changed"):
                parts.append("前端 1")
            if s.get("torch_changed"):
                parts.append("PyTorch 1")
            if s.get("accel_changes"):
                parts.append(f"加速组件 {s.get('accel_changes')}")
            if s.get("package_changes"):
                parts.append(f"核心包 {s.get('package_changes')}")
            if s.get("install"):
                parts.append(f"安装 {s.get('install')}")
            if s.get("update"):
                parts.append(f"版本对齐 {s.get('update')}")
            if s.get("toggle"):
                parts.append(f"启停 {s.get('toggle')}")
            if s.get("conflict"):
                parts.append(f"跳过 {s.get('conflict')}")
            sync_status.setText("与发布快照存在差异：" + "、".join(parts))
        else:
            sync_status.setText("已是最新环境，无需同步" if not s.get("conflict") else "已是最新（有来源不同的插件被跳过）")
        _refresh_buttons()

    def _on_check(silent: bool = False) -> None:
        if st["busy_check"] or st["busy_sync"]:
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
        if st["busy_sync"] or st["busy_check"]:
            return
        diff = st.get("diff")
        target = st.get("remote")
        if not diff or not target or diff.get("summary", {}).get("changes", 0) <= 0:
            return
        if ui.comfy_running(app, port):
            QMessageBox.warning(panel, "请先停止 ComfyUI",
                                "同步会切换内核版本与插件版本，请先停止 ComfyUI 再点「同步到这个版本」。")
            return
        s = diff.get("summary", {}) or {}
        lines = []
        if s.get("core_changed"):
            lines.append("· 对齐 ComfyUI 内核版本")
        if s.get("frontend_changed"):
            lines.append("· 切换 ComfyUI 前端版本")
        if s.get("torch_changed"):
            lines.append("· 切换 PyTorch 环境（下载体积较大）")
        if s.get("accel_changes"):
            lines.append(f"· 调整 {s.get('accel_changes')} 个加速组件")
        if s.get("package_changes"):
            lines.append(f"· 对齐 {s.get('package_changes')} 个核心依赖包")
        if s.get("install"):
            lines.append(f"· 安装 {s.get('install')} 个快照中的插件")
        if s.get("update"):
            lines.append(f"· 将 {s.get('update')} 个插件对齐到快照 commit（可能回退本地较新版本）")
        if s.get("toggle"):
            lines.append(f"· 调整 {s.get('toggle')} 个插件的启停状态")
        if s.get("conflict"):
            lines.append(f"· 跳过 {s.get('conflict')} 个来源不同的插件")
        text = ("确定把当前环境对齐到发布快照吗？\n\n" + "\n".join(lines) +
                "\n\n以仓库 sync 分支快照为准；不会改动你的模型、工作流和额外安装的插件。\n"
                "同步完成后需重启 ComfyUI 生效。")
        if not ui.confirm(panel, "同步环境", text):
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
        fe_res = res.get("frontend", "noop")
        torch_res = res.get("torch", "noop")
        accel_applied = res.get("accel_applied") or []
        packages_applied = res.get("packages_applied") or []
        msgs = []
        if core_res == "ok":
            msgs.append("内核已切换")
        elif core_res == "failed":
            msgs.append("内核切换失败")
        if fe_res == "ok":
            msgs.append("前端已切换")
        elif fe_res == "failed":
            msgs.append("前端切换失败")
        if torch_res == "ok":
            msgs.append("PyTorch 已安装")
        elif torch_res == "failed":
            msgs.append("PyTorch 安装失败")
        if accel_applied:
            msgs.append(f"加速组件已处理 {len(accel_applied)} 个")
        if packages_applied:
            msgs.append(f"核心包已对齐 {len(packages_applied)} 个")
        if applied:
            msgs.append(f"插件已处理 {len(applied)} 个")
        if failed:
            msgs.append(f"失败 {len(failed)} 项")
        if skipped:
            msgs.append(f"跳过 {len(skipped)} 个")
        summary = "，".join(msgs) if msgs else "没有需要处理的内容"
        sync_status.setText(f"同步结束：{summary}。建议重启 ComfyUI 后生效。")
        detail_lines = [summary]
        if failed:
            detail_lines.append("失败：" + "、".join(f"{f.get('name', '')}（{f.get('reason', '')}）" for f in failed[:8]))
        if accel_applied:
            detail_lines.append("加速组件：" + "、".join(accel_applied[:10]) + (" 等" if len(accel_applied) > 10 else ""))
        if packages_applied:
            detail_lines.append("核心包：" + "、".join(packages_applied[:10]) + (" 等" if len(packages_applied) > 10 else ""))
        if applied:
            detail_lines.append("已处理插件：" + "、".join(applied[:10]) + (" 等" if len(applied) > 10 else ""))
        bad = bool(failed) or core_res == "failed" or fe_res == "failed" or torch_res == "failed"
        box = QMessageBox.information if not bad else QMessageBox.warning
        box(panel, "同步完成" if box is QMessageBox.information else "同步结束（部分未完成）",
            "\n".join(detail_lines) + "\n\n重启 ComfyUI 后生效；模型与额外插件未改动。")
        # 刷新当前环境与差异
        _on_check(silent=True)

    # ---------- 信号与初始化 ----------
    check_btn.clicked.connect(_on_check_click)
    sync_btn.clicked.connect(_on_sync)
    _refresh_buttons()

    # 首次进入页面时才读取当前环境；auto_check 且配置了快照地址时静默检查远端
    def _first_show() -> None:
        auto_check = bool(sync_cfg.get("auto_check", True)) and bool(sync_cfg.get("feed_url"))
        if auto_check:
            _on_check(silent=True)
        else:
            _check_current_only()

    def _on_root_changed() -> None:
        if st["busy_check"] or st["busy_sync"]:
            return
        st["current"] = None
        st["diff"] = None
        _apply_current(None)
        _fill_table(None)
        _refresh_buttons()
        auto_check = bool(sync_cfg.get("auto_check", True)) and bool(sync_cfg.get("feed_url"))
        if auto_check:
            _on_check(silent=True)
        else:
            _check_current_only()

    panel._on_root_changed = _on_root_changed
    plugin.on_first_show(panel, _first_show)
