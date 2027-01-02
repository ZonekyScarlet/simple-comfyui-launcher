"""启动控制（首页）：Apple 极简风布局与实时资源监测。"""
from __future__ import annotations

import os
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core import branding, config, envs, healthcheck, runtime, ui
from core.bg import Bg

TITLE = "启动控制"
ORDER = 1

_STATUS_TEXT = {
    "stopped": "就绪",
    "starting": "正在启动…",
    "running": "运行中",
    "stopping": "正在停止…",
    "error": "启动失败",
}
def _status_color(st: str, pal: dict[str, str]) -> str:
    return {
        "stopped": pal.get("success", pal["primary"]),
        "starting": pal.get("warning", "#ff9500"),
        "running": pal.get("success", pal["primary"]),
        "stopping": pal.get("warning", "#ff9500"),
        "error": pal.get("danger", "#ff3b30"),
    }.get(st, pal.get("muted", "#8e8e93"))


def warn_port_occupied(parent, port: int) -> None:
    QMessageBox.warning(
        parent, "服务端口被占用",
        f"端口 {port} 已被占用（可能有另一个 ComfyUI 或其它程序正在使用）。\n\n"
        "启动器不会自动修改端口，请到「高级设置 → 服务端口」手动调整为其它端口并点「保存设置」后再启动。",
    )


class _GradientTitle(QLabel):
    """Apple 风格大字标题，颜色随主题调色板实时更新。"""

    def __init__(self, text: str, c1: str, c2: str, parent=None):
        super().__init__(text, parent)
        self._c1, self._c2 = c1, c2
        self.setFixedHeight(56)
        self.setStyleSheet("background: transparent; border: none;")

    def set_colors(self, c1: str, c2: str) -> None:
        self._c1, self._c2 = c1, c2
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = self.font()
        f.setPixelSize(38)
        f.setBold(True)
        p.setFont(f)
        grad = QLinearGradient(0, 0, self.width(), self.height())
        grad.setColorAt(0, QColor(self._c1))
        grad.setColorAt(1, QColor(self._c2))
        p.setPen(QPen(QBrush(grad), 1))
        p.drawText(self.rect(), Qt.AlignVCenter | Qt.AlignLeft, self.text())
        p.end()


def register(app, panel) -> None:
    lay = panel.layout()
    lay.setContentsMargins(0, 0, 0, 12)
    lay.setSpacing(14)
    cfg = app.config
    d = cfg.get("defaults", {})
    port = int(d.get("port", 8188))
    pal_box = [branding.palette_for(branding.theme_key(cfg))]

    def _cur_root() -> Path:
        return Path(str((cfg.get("defaults", {}) or {}).get("comfyui_root", "") or ""))

    # ---------- 顶部横幅：Apple 大标题 + 右侧资源面板 ----------
    hero = QFrame()
    hero.setObjectName("HeroBanner")
    hero.setFixedHeight(168)
    hl = QHBoxLayout(hero)
    hl.setContentsMargins(28, 22, 26, 22)
    hl.setSpacing(20)

    left = QVBoxLayout()
    left.setSpacing(6)
    hero_title = _GradientTitle("ComfyUI 启动器", pal_box[0]["hero_title"], pal_box[0]["text"])
    left.addWidget(hero_title)
    hero_sub = QLabel("简洁专注的 ComfyUI 本地创作工作台")
    hero_sub.setObjectName("HeroSub")
    left.addWidget(hero_sub)
    left.addStretch(1)
    hl.addLayout(left, 1)

    res_box = QVBoxLayout()
    res_box.setSpacing(7)
    res_box.setContentsMargins(0, 4, 0, 4)

    def _res_row(title: str):
        row = QHBoxLayout()
        row.setSpacing(8)
        name = QLabel(title)
        name.setObjectName("ResName")
        name.setFixedWidth(64)
        bar = QProgressBar()
        bar.setObjectName("ResBar")
        bar.setRange(0, 100)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        val = QLabel("-")
        val.setObjectName("ResValue")
        val.setFixedWidth(92)
        val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(name)
        row.addWidget(bar, 1)
        row.addWidget(val)
        res_box.addLayout(row)
        return bar, val

    cpu_bar, cpu_val = _res_row("CPU 使用率")
    mem_bar, mem_val = _res_row("内存占用")
    gpu_bar, gpu_val = _res_row("显存占用")
    temp_bar, temp_val = _res_row("GPU 温度")
    for _b in (cpu_bar, mem_bar, gpu_bar, temp_bar):
        _b.setValue(0)

    bar_pcts: dict[QProgressBar, float] = {}

    def _style_bar(bar: QProgressBar, pct: float) -> None:
        bar_pcts[bar] = pct
        cur_pal = pal_box[0]
        color = cur_pal.get("warning", "#ff9500") if pct >= 85 else cur_pal["primary"]
        bar.setStyleSheet(
            f"QProgressBar#ResBar {{ background: {cur_pal['bar_bg']}; border: none; border-radius: 3px; }}"
            f"QProgressBar#ResBar::chunk {{ background: {color}; border-radius: 3px; }}"
        )

    for _b in (cpu_bar, mem_bar, gpu_bar, temp_bar):
        _style_bar(_b, 0)
    res_wrap = QWidget()
    res_wrap.setFixedWidth(290)
    res_wrap.setLayout(res_box)
    hl.addWidget(res_wrap)
    lay.addWidget(hero)

    # ---------- 中部：目录宫格 + 右下状态卡 ----------
    mid = QHBoxLayout()
    mid.setSpacing(18)
    mid.setContentsMargins(2, 0, 2, 0)

    grid = QGridLayout()
    grid.setHorizontalSpacing(10)
    grid.setVerticalSpacing(12)
    grid.setRowStretch(3, 1)
    dirs = [
        ("主目录", []),
        ("插件目录", ["ComfyUI", "custom_nodes"]),
        ("模型目录", ["ComfyUI", "models"]),
        ("输入目录", ["ComfyUI", "input"]),
        ("输出目录", ["ComfyUI", "output"]),
        ("UNet 模型目录", ["ComfyUI", "models", "diffusion_models"]),
        ("LoRA 目录", ["ComfyUI", "models", "loras"]),
        ("工作流目录", ["ComfyUI", "user", "default", "workflows"]),
    ]
    for idx, (label, parts) in enumerate(dirs):
        b = QPushButton(f"{label}    ›")
        b.setObjectName("DirItem")
        b.setCursor(Qt.PointingHandCursor)
        b.setMinimumHeight(52)
        b.clicked.connect(
            lambda checked=False, segs=tuple(parts): _open_path(_cur_root().joinpath(*segs))
        )
        grid.addWidget(b, idx // 3, idx % 3)

    path_box = QWidget()
    path_v = QVBoxLayout(path_box)
    path_v.setContentsMargins(0, 0, 0, 0)
    path_v.setSpacing(6)
    path_v.addStretch(1)
    path_row = QHBoxLayout()
    path_row.setSpacing(8)
    path_lbl = QLabel("整合包路径")
    path_lbl.setObjectName("Muted")
    path_edit = QLineEdit(str(d.get("comfyui_root", "") or ""))
    path_edit.setClearButtonEnabled(True)
    path_edit.setPlaceholderText("输入或选择整合包路径")
    path_btn = QPushButton("选择目录…")
    path_btn.setCursor(Qt.PointingHandCursor)

    def _notify_root() -> None:
        if hasattr(app, "notify_root_changed"):
            app.notify_root_changed()
        else:
            _reload_for_root()

    def _apply_root(raw: str, show_adjust_tip: bool = False) -> None:
        cleaned = str(raw or "").strip().strip('"').strip("'")
        old_root = str(d.get("comfyui_root", "") or "")
        if cleaned == "":
            d["comfyui_root"] = ""
            path_edit.setText("")
            if old_root != "":
                config.save_config(cfg)
                _notify_root()
            return
        if os.path.isdir(cleaned):
            new_root = os.path.normpath(runtime.resolve_bundle_root(cleaned, str(d.get("python_exe", "") or "")))
        else:
            new_root = os.path.normpath(cleaned)
        path_edit.setText(new_root)
        if new_root != old_root:
            d["comfyui_root"] = new_root
            config.save_config(cfg)
        if show_adjust_tip and new_root.lower() != os.path.normpath(cleaned).lower():
            QMessageBox.information(
                panel, "已自动定位整合包根目录",
                f"所选目录不是整合包根目录，已自动调整为：\n{new_root}",
            )
        if new_root != old_root:
            _notify_root()

    def _choose_root() -> None:
        cur = str(d.get("comfyui_root", "") or "")
        chosen = QFileDialog.getExistingDirectory(panel, "选择 ComfyUI 整合包目录", cur if os.path.isdir(cur) else "")
        if chosen:
            _apply_root(chosen, show_adjust_tip=True)

    path_edit.editingFinished.connect(lambda: _apply_root(path_edit.text(), show_adjust_tip=False))
    path_btn.clicked.connect(_choose_root)
    path_row.addWidget(path_lbl)
    path_row.addWidget(path_edit, 1)
    path_row.addWidget(path_btn)
    path_v.addLayout(path_row)
    grid.addWidget(path_box, 3, 0, 1, 3, Qt.AlignBottom)
    mid.addLayout(grid, 1)

    # 右下状态卡（Apple 圆角浮卡样式）
    float_card = QFrame()
    float_card.setObjectName("StatusFloat")
    float_card.setMinimumWidth(260)
    float_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
    fv = QVBoxLayout(float_card)
    fv.setContentsMargins(20, 18, 20, 18)
    fv.setSpacing(12)

    top = QHBoxLayout()
    top.setSpacing(8)
    dot = QLabel()
    dot.setFixedSize(10, 10)
    st_label = QLabel(_STATUS_TEXT["stopped"])
    st_label.setObjectName("BigStatus")
    top.addWidget(dot)
    top.addWidget(st_label)
    top.addStretch(1)
    fv.addLayout(top)

    addr = QLabel(f"http://127.0.0.1:{port}")
    addr.setObjectName("StatusAddr")
    fv.addWidget(addr)

    main_btn = QPushButton("一键启动")
    main_btn.setObjectName("BigStart")
    main_btn.setCursor(Qt.PointingHandCursor)
    main_btn.setMinimumHeight(46)
    fv.addWidget(main_btn)

    btn_row = QHBoxLayout()
    btn_row.setSpacing(10)
    stop_btn = QPushButton("停止")
    stop_btn.setCursor(Qt.PointingHandCursor)
    stop_btn.setEnabled(False)
    browser_btn = QPushButton("打开网页")
    browser_btn.setCursor(Qt.PointingHandCursor)
    browser_btn.setEnabled(False)
    btn_row.addWidget(stop_btn, 1)
    btn_row.addWidget(browser_btn, 1)
    fv.addLayout(btn_row)

    hint = QLabel("就绪，点击一键启动即可开始使用")
    hint.setObjectName("StatusAddr")
    hint.setWordWrap(True)
    fv.addWidget(hint)

    log_btn = QPushButton("运行日志")
    log_btn.setToolTip("在独立窗口查看 ComfyUI 运行日志")
    log_btn.setCursor(Qt.PointingHandCursor)

    def _open_log_dialog() -> None:
        from core.log_dialog import LogDialog
        LogDialog(panel, cfg).show()  # 非模态；parent 挂 panel，无需保引用

    log_btn.clicked.connect(_open_log_dialog)
    fv.addWidget(log_btn)
    fv.addStretch(1)
    mid.addWidget(float_card)
    lay.addLayout(mid, 1)

    # ---------- 底部：精简运行环境摘要 ----------
    env_summary = QLabel()
    env_summary.setObjectName("EnvSummary")
    env_summary.setWordWrap(False)
    env_summary.setToolTip(f"整合包路径：{_cur_root()}")
    lay.addWidget(env_summary)

    # ---------- 启动预检卡（默认隐藏，预检失败才出现） ----------
    pre_card = QFrame()
    pre_card.setObjectName("Card")
    pre_card.hide()
    pv = QVBoxLayout(pre_card)
    pv.setContentsMargins(18, 12, 18, 12)
    pv.setSpacing(8)
    pv.addWidget(ui.h2("启动预检发现问题"))
    pre_list = ui.muted("")
    pv.addWidget(pre_list)
    pre_row = QHBoxLayout()
    pre_row.setSpacing(8)
    pre_fix_btn = QPushButton("一键修复")
    pre_fix_btn.setObjectName("PrimaryButton")
    pre_fix_btn.setCursor(Qt.PointingHandCursor)
    pre_row.addWidget(pre_fix_btn)
    pre_row.addStretch(1)
    pv.addLayout(pre_row)
    lay.addWidget(pre_card)

    pre_bg = Bg(panel)
    pre_state: dict = {"issues": [], "busy": False, "signature": ""}

    def _render_preflight() -> None:
        issues = pre_state["issues"]
        if not issues:
            pre_card.hide()
            return
        lines = [
            f"• {it.get('message') or it.get('key')}" + (f"（可用：{it.get('fix')}）" if it.get("fix") else "")
            for it in issues
        ]
        pre_list.setText("\n".join(lines))
        pre_fix_btn.setEnabled(not pre_state["busy"])
        pre_card.show()

    def _signature(items: list[dict]) -> str:
        return "；".join(str(it.get("message") or it.get("key") or "") for it in items)

    def _after_preflight(items) -> None:
        failed = healthcheck.failed_items(items if isinstance(items, list) else [])
        pre_state["issues"] = failed
        pre_state["signature"] = _signature(failed)
        _render_preflight()

    def _refresh_preflight() -> None:
        pre_bg.run(
            lambda: healthcheck.run_preflight(cfg),
            _after_preflight,
            lambda _err: _after_preflight([]),
        )

    def _apply_all_fixes(keys: list[str]) -> list[tuple]:
        out: list[tuple] = []
        for k in keys:
            ok, msg = healthcheck.apply_fix(cfg, k)
            out.append((k, ok, msg))
        return out

    def _after_fixes(results) -> None:
        pre_state["busy"] = False
        results = results if isinstance(results, list) else []
        done = [msg for _k, ok, msg in results if ok]
        todo = [msg for _k, ok, msg in results if not ok]
        # apply_fix 只改内存 cfg，同步进程端口并清掉旧预检结果
        try:
            app.proc.port = int(cfg.get("defaults", {}).get("port", 8188) or 8188)
        except (TypeError, ValueError):
            pass
        app.proc.last_preflight = []
        pre_state["issues"] = []
        pre_state["signature"] = ""
        _render_preflight()
        text = ""
        if done:
            text += "已修复：\n" + "\n".join(f"• {m}" for m in done)
        if todo:
            text += ("\n\n" if text else "") + "仍需处理：\n" + "\n".join(f"• {m}" for m in todo)
        if text:
            QMessageBox.information(panel, "一键修复", text[:600])
        # 需要重装依赖时，直接把学生带到「高级设置」页
        if any(k == "deps" for k, _ok, _msg in results):
            for i, pg in enumerate(getattr(app, "pages", []) or []):
                if pg.get("title") == "高级设置" and hasattr(app, "_switch"):
                    app._switch(i)  # noqa: SLF001
                    break
        _refresh_preflight()

    def _on_fix_click() -> None:
        if pre_state["busy"]:
            return
        keys = [str(it.get("key") or "") for it in pre_state["issues"]]
        keys = [k for k in keys if k]
        if not keys:
            return
        pre_state["busy"] = True
        pre_fix_btn.setEnabled(False)
        pre_bg.run(
            lambda: _apply_all_fixes(keys),
            _after_fixes,
            lambda err: _after_fixes([("修复", False, str(err))]),
        )

    pre_fix_btn.clicked.connect(_on_fix_click)

    # ---------- 资源动态刷新 ----------
    def _apply_resources(r: dict) -> None:
        cp = r.get("cpu_percent")
        if cp is not None:
            cpu_bar.setValue(int(round(min(100.0, cp))))
            _style_bar(cpu_bar, cp)
            cpu_val.setText(f"{cp:.0f}%")
        else:
            cpu_val.setText("-")

        mu, mt = r.get("mem_used_mb"), r.get("mem_total_mb")
        if mu is not None and mt:
            pct = min(100.0, mu / mt * 100)
            mem_bar.setValue(int(round(pct)))
            _style_bar(mem_bar, pct)
            mem_val.setText(f"{mu / 1024:.1f} / {mt / 1024:.1f} GB")
        else:
            mem_val.setText("-")

        gu, gt, gutil = r.get("gpu_used_mb"), r.get("gpu_total_mb"), r.get("gpu_util")
        if gu is not None and gt:
            pct = min(100.0, gu / gt * 100)
            gpu_bar.setValue(int(round(pct)))
            _style_bar(gpu_bar, pct)
            gpu_val.setText(f"{gu / 1024:.1f} / {gt / 1024:.1f} GB")
        else:
            gpu_val.setText("未检测到")
            if gutil is not None:
                gpu_val.setText(f"GPU {gutil}%")

        tp = r.get("gpu_temp")
        if tp is not None:
            temp_bar.setValue(int(round(min(100.0, tp))))
            _style_bar(temp_bar, tp)
            temp_val.setText(f"{tp}°C")
        else:
            temp_val.setText("-")

    res_bg = Bg(panel)
    res_busy = {"v": False}

    def _on_res(r):
        res_busy["v"] = False
        _apply_resources(r if isinstance(r, dict) else {})

    def _poll_resources():
        if res_busy["v"]:
            return
        res_busy["v"] = True
        res_bg.run(runtime.sample_resources, _on_res, _on_res)

    res_timer = QTimer(panel)
    res_timer.timeout.connect(_poll_resources)
    res_timer.start(2000)
    _poll_resources()

    # ---------- 硬件检测（GPU 同步检测，torch 后台线程） ----------
    gpus = runtime.detect_gpus()
    app.gpus = gpus
    gpu = next((g for g in gpus if g.get("vram_mb")), gpus[0] if gpus else None)
    app.proc.gpu = gpu
    gpu_text = "-"
    if gpu and gpu.get("vram_mb"):
        gpu_text = f"{gpu['name']} · {gpu['vram_mb'] / 1024:.0f}G"
    elif gpu:
        gpu_text = gpu["name"]
    flag = runtime.resolve_vram(cfg, gpu)
    vram_text = runtime.vram_flag_label(flag)
    cross_text = dict(runtime.CROSS_MODES).get(str(d.get("cross_attn", "auto")).lower(), "自动")
    prec_text = dict(runtime.PREC_MODES).get(str(d.get("prec_mode", "auto")).lower(), "自动")
    torch_text = "检测中…"
    torch_result: dict = {}
    torch_done = {"v": False}
    torch_seq = {"v": 0}

    def _start_torch_detect() -> None:
        seq = torch_seq["v"] + 1
        torch_seq["v"] = seq

        def _work() -> None:
            res = runtime.detect_torch(cfg)
            if torch_seq["v"] == seq:
                torch_result.clear()
                torch_result.update(res)

        threading.Thread(target=_work, daemon=True).start()

    _VRAM_SHORT = {
        "normalvram（默认）": "显存默认",
        "highvram": "高显存",
        "lowvram": "低显存",
        "novram": "极低显存",
    }

    def _update_summary():
        env = envs.current_env(cfg)
        env_name = {"amd": "AMD", "intel": "Intel"}.get(env, "NVIDIA")
        env_txt = {
            "amd": "AMD（部分 CUDA 专属功能不可用）",
            "intel": "Intel（部分 CUDA 专属功能不可用）",
        }.get(env, "NVIDIA")
        short_gpu = gpu_text
        for prefix in ("NVIDIA GeForce ", "AMD Radeon "):
            if short_gpu.startswith(prefix):
                short_gpu = short_gpu[len(prefix):]
                break
        short_gpu = short_gpu.replace(" · ", " ")
        vram_short = _VRAM_SHORT.get(vram_text, vram_text)
        env_prefix = "" if env == "nvidia" else f"{env_name} · "
        env_summary.setText(
            f"{env_prefix}{short_gpu} · PyTorch {torch_text} · {vram_short}"
        )
        env_summary.setToolTip(
            f"整合包路径：{_cur_root()}\n运行环境：{env_txt}\n显卡：{gpu_text}\n显存优化：{vram_text}\n"
            f"Cross-Attention：{cross_text}\n计算精度：{prec_text}\nPyTorch：{torch_text}"
        )

    def _reload_for_root() -> None:
        nonlocal torch_text
        path_edit.setText(str((cfg.get("defaults", {}) or {}).get("comfyui_root", "") or ""))
        torch_result.clear()
        torch_done["v"] = False
        torch_text = "检测中…"
        _update_summary()
        _start_torch_detect()
        _refresh_preflight()

    _update_summary()
    _start_torch_detect()

    # ---------- 状态刷新 ----------
    last_state: dict[str, str | None] = {"s": None}

    def open_browser():
        p = int(cfg.get("defaults", {}).get("port", 8188) or 8188)
        QDesktopServices.openUrl(QUrl(f"http://127.0.0.1:{p}"))

    def on_main_click():
        d_cur = cfg.get("defaults", {}) or {}
        p_cur = int(d_cur.get("port", 8188) or 8188)
        listen = str(d_cur.get("listen", "127.0.0.1") or "127.0.0.1")
        app.proc.port = p_cur
        if healthcheck.port_in_use(listen, p_cur):
            warn_port_occupied(panel, p_cur)
            refresh()
            return
        ok = app.proc.start()
        if not ok:
            failed = healthcheck.failed_items(getattr(app.proc, "last_preflight", []) or [])
            if any(it.get("key") == "port" for it in failed) or f"端口 {p_cur} 已被占用" in str(getattr(app.proc, "error_hint", "")):
                warn_port_occupied(panel, p_cur)
        refresh()

    def on_stop_click():
        threading.Thread(target=app.proc.stop, daemon=True).start()
        refresh()

    main_btn.clicked.connect(on_main_click)
    stop_btn.clicked.connect(on_stop_click)
    browser_btn.clicked.connect(open_browser)

    state_hint = {
        "stopped": "就绪，点击一键启动即可开始使用",
        "starting": "正在启动 ComfyUI，首次启动约需 40 秒，请稍候…",
        "running": f"已就绪，可打开 http://127.0.0.1:{port} 使用",
        "stopping": "正在停止…",
        "error": "启动遇到问题，诊断信息已记录，助手会协助处理；可稍后重新启动",
    }

    def refresh():
        nonlocal torch_text
        # 进程启动前的预检结果：只有通过失败项时才显示隐藏卡片
        last = getattr(app.proc, "last_preflight", []) or []
        failed = healthcheck.failed_items(last if isinstance(last, list) else [])
        sig = _signature(failed)
        if sig != pre_state["signature"]:
            pre_state["issues"] = failed
            pre_state["signature"] = sig
            _render_preflight()
        st = app.proc.state
        cur_port = int(cfg.get("defaults", {}).get("port", 8188) or 8188)
        addr.setText(f"http://127.0.0.1:{cur_port}")
        dot.setStyleSheet(f"background-color: {_status_color(st, pal_box[0])}; border-radius: 5px;")
        st_label.setText(_STATUS_TEXT.get(st, str(st)))
        if st == "running":
            hint.setText(f"已就绪，可打开 http://127.0.0.1:{cur_port} 使用")
        else:
            hint.setText(state_hint.get(st, state_hint["stopped"]))
        main_btn.setEnabled(st in ("stopped", "error"))
        main_btn.setText({"starting": "正在启动…", "stopping": "正在停止…", "running": "运行中"}.get(st, "一键启动"))
        stop_btn.setEnabled(st in ("running", "starting"))
        stop_btn.setText("取消启动" if st == "starting" else "停止")
        browser_btn.setEnabled(st == "running")

        if st != last_state["s"]:
            if st == "running" and last_state["s"] in ("starting", "stopped", None):
                open_browser()
            last_state["s"] = st

        if not torch_done["v"]:
            if "error" in torch_result:
                torch_text = "未检测到（环境异常）"
                torch_done["v"] = True
                _update_summary()
            elif torch_result.get("version"):
                t = torch_result["version"]
                cu = f" / CUDA {torch_result['cuda']}" if torch_result.get("cuda") else ""
                torch_text = t + cu
                torch_done["v"] = True
                _update_summary()

    def _on_theme_changed() -> None:
        pal_box[0] = branding.palette_for(branding.theme_key(cfg))
        hero_title.set_colors(pal_box[0]["hero_title"], pal_box[0]["text"])
        for bar, pct in list(bar_pcts.items()):
            _style_bar(bar, pct)
        dot.setStyleSheet(f"background-color: {_status_color(app.proc.state, pal_box[0])}; border-radius: 5px;")

    panel._on_theme_changed = _on_theme_changed
    panel._on_root_changed = _reload_for_root

    timer = QTimer(panel)
    timer.timeout.connect(refresh)
    timer.start(500)
    refresh()


def _open_path(p: Path) -> None:
    if not p.exists() and p.name == "workflows":
        try:
            if (p.parents[2]).is_dir():
                p.mkdir(parents=True, exist_ok=True)
        except Exception:  # noqa: BLE001
            pass
    if p.exists():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
