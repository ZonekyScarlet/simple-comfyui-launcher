"""启动控制（首页）。"""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton,
    QSizePolicy, QVBoxLayout,
)

from core import branding, runtime
from core.bg import Bg
from core.ui import card as _card, h2 as _card_title

TITLE = "启动控制"
ORDER = 1

_STATUS_TEXT = {
    "stopped": "未启动",
    "starting": "正在启动…",
    "running": "运行中",
    "stopping": "正在停止…",
    "error": "启动失败",
}
_STATUS_COLOR = {
    "stopped": "#5a6774",
    "starting": "#e1921b",
    "running": "#00b783",
    "stopping": "#e1921b",
    "error": "#eb5144",
}


def _kv_label(text: str):
    k = QLabel(text)
    k.setObjectName("Muted")
    v = QLabel("-")
    v.setWordWrap(True)
    return k, v


def register(app, panel) -> None:
    lay = panel.layout()
    cfg = app.config
    d = cfg.get("defaults", {})
    root = Path(d.get("comfyui_root", ""))
    port = int(d.get("port", 8188))

    head = QLabel("启动控制")
    head.setObjectName("PageTitle")
    lay.addWidget(head)
    sub = QLabel("一键启动 ComfyUI，显存档位、注意力优化、计算精度全部自动选择")
    sub.setObjectName("PageSub")
    lay.addWidget(sub)

    # ---------- 状态与启动 ----------
    hero = _card()
    hl = QVBoxLayout(hero)
    hl.setContentsMargins(20, 18, 20, 18)
    hl.setSpacing(14)

    top = QHBoxLayout()
    top.setSpacing(8)
    dot = QLabel()
    dot.setFixedSize(10, 10)
    st_label = QLabel(_STATUS_TEXT["stopped"])
    st_label.setObjectName("BigStatus")
    top.addWidget(dot)
    top.addWidget(st_label)
    top.addStretch(1)
    port_label = QLabel(f"端口 {port}")
    port_label.setObjectName("Muted")
    top.addWidget(port_label)
    hl.addLayout(top)

    btn_row = QHBoxLayout()
    btn_row.setSpacing(10)
    main_btn = QPushButton("启动 ComfyUI")
    main_btn.setObjectName("PrimaryButton")
    main_btn.setCursor(Qt.PointingHandCursor)
    btn_row.addWidget(main_btn)
    browser_btn = QPushButton("打开浏览器")
    browser_btn.setCursor(Qt.PointingHandCursor)
    browser_btn.setEnabled(False)
    btn_row.addWidget(browser_btn)
    btn_row.addStretch(1)
    hl.addLayout(btn_row)

    hint = QLabel("启动器会自动在后台启动服务，就绪后可在这里或浏览器继续操作")
    hint.setObjectName("Muted")
    hint.setWordWrap(True)
    hl.addWidget(hint)
    lay.addWidget(hero)

    # ---------- 资源占用（动态刷新） ----------
    pal = branding.palette_for(branding.theme_key(cfg))
    res_card = _card()
    rv = QVBoxLayout(res_card)
    rv.setContentsMargins(20, 14, 20, 16)
    rv.setSpacing(10)
    rv.addWidget(_card_title("资源占用"))

    def _res_row(title: str):
        row = QHBoxLayout()
        row.setSpacing(10)
        name = QLabel(title)
        name.setObjectName("Muted")
        name.setFixedWidth(40)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setTextVisible(False)
        bar.setFixedHeight(10)
        bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        val = QLabel("-")
        val.setObjectName("Muted")
        val.setMinimumWidth(160)
        val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(name)
        row.addWidget(bar, 1)
        row.addWidget(val)
        rv.addLayout(row)
        return bar, val

    def _style_bar(bar: QProgressBar, pct: float) -> None:
        color = "#e1921b" if pct >= 85 else pal["primary"]
        bar.setStyleSheet(
            f"QProgressBar {{ background: {pal['btn_bg']}; border: 1px solid {pal['card_border']};"
            " border-radius: 5px; }"
            f"QProgressBar::chunk {{ background: {color}; border-radius: 4px; }}"
        )

    gpu_bar, gpu_val = _res_row("显存")
    mem_bar, mem_val = _res_row("内存")
    cpu_bar, cpu_val = _res_row("CPU")
    for _b in (gpu_bar, mem_bar, cpu_bar):
        _style_bar(_b, 0)
    lay.addWidget(res_card)

    def _apply_resources(r: dict) -> None:
        gu, gt, gutil = r.get("gpu_used_mb"), r.get("gpu_total_mb"), r.get("gpu_util")
        if gu is not None and gt:
            pct = min(100.0, gu / gt * 100)
            gpu_bar.setValue(int(round(pct)))
            _style_bar(gpu_bar, pct)
            util_txt = f" · GPU {gutil}%" if gutil is not None else ""
            gpu_val.setText(f"{gu / 1024:.1f} / {gt / 1024:.1f} GB{util_txt}")
        else:
            gpu_bar.setValue(0)
            gpu_val.setText("未检测到 NVIDIA 显卡")

        mu, mt = r.get("mem_used_mb"), r.get("mem_total_mb")
        if mu is not None and mt:
            pct = min(100.0, mu / mt * 100)
            mem_bar.setValue(int(round(pct)))
            _style_bar(mem_bar, pct)
            mem_val.setText(f"{mu / 1024:.1f} / {mt / 1024:.1f} GB · {pct:.0f}%")
        else:
            mem_bar.setValue(0)
            mem_val.setText("-")

        cp = r.get("cpu_percent")
        if cp is not None:
            cpu_bar.setValue(int(round(min(100.0, cp))))
            _style_bar(cpu_bar, cp)
            cpu_val.setText(f"{cp:.0f}%")
        else:
            cpu_bar.setValue(0)
            cpu_val.setText("-")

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

    # ---------- 运行环境 ----------
    env_card = _card()
    ev = QVBoxLayout(env_card)
    ev.setContentsMargins(20, 16, 20, 16)
    ev.setSpacing(10)
    ev.addWidget(_card_title("运行环境"))
    grid = QGridLayout()
    grid.setHorizontalSpacing(18)
    grid.setVerticalSpacing(8)
    grid.setColumnStretch(1, 1)

    row_path = _kv_label("整合包路径")
    row_path[1].setText(str(root))
    row_gpu = _kv_label("显卡")
    row_vram = _kv_label("显存优化")
    row_cross = _kv_label("Cross-Attention")
    row_prec = _kv_label("计算精度")
    row_torch = _kv_label("PyTorch")
    rows = [row_path, row_gpu, row_vram, row_cross, row_prec, row_torch]
    for i, (k, v) in enumerate(rows):
        grid.addWidget(k, i, 0, Qt.AlignTop)
        grid.addWidget(v, i, 1)
    ev.addLayout(grid)
    lay.addWidget(env_card)

    # ---------- 快捷目录 ----------
    dir_card = _card()
    dv = QVBoxLayout(dir_card)
    dv.setContentsMargins(20, 16, 20, 16)
    dv.setSpacing(10)
    dv.addWidget(_card_title("快捷目录"))
    dir_row = QHBoxLayout()
    dir_row.setSpacing(10)
    comfy_dir = root / "ComfyUI"
    dirs = [
        ("整合包目录", root),
        ("输入图片", comfy_dir / "input"),
        ("输出图片", comfy_dir / "output"),
        ("节点目录", comfy_dir / "custom_nodes"),
    ]
    for label, path in dirs:
        b = QPushButton(label)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda checked=False, p=path: _open_path(p))
        dir_row.addWidget(b)
    dir_row.addStretch(1)
    dv.addLayout(dir_row)
    lay.addWidget(dir_card)
    lay.addStretch(1)

    # ---------- 硬件检测（GPU 同步检测，torch 后台线程） ----------
    gpus = runtime.detect_gpus()
    app.gpus = gpus
    gpu = next((g for g in gpus if g.get("vram_mb")), gpus[0] if gpus else None)
    app.proc.gpu = gpu
    if gpu and gpu.get("vram_mb"):
        row_gpu[1].setText(f"{gpu['name']} · {gpu['vram_mb'] / 1024:.0f}G")
    elif gpu:
        row_gpu[1].setText(gpu["name"])
    else:
        row_gpu[1].setText("未检测到显卡")
    flag = runtime.resolve_vram(cfg, gpu)
    row_vram[1].setText(runtime.vram_flag_label(flag))
    cross_mode = str(d.get("cross_attn", "auto")).lower()
    row_cross[1].setText(dict(runtime.CROSS_MODES).get(cross_mode, cross_mode))
    prec_mode = str(d.get("prec_mode", "auto")).lower()
    row_prec[1].setText(dict(runtime.PREC_MODES).get(prec_mode, prec_mode))

    torch_result: dict = {}

    def _detect_torch():
        torch_result.update(runtime.detect_torch(cfg))

    threading.Thread(target=_detect_torch, daemon=True).start()

    # ---------- 状态刷新 ----------
    last_state = {"s": None}

    def open_browser():
        QDesktopServices.openUrl(QUrl(f"http://127.0.0.1:{port}"))

    def set_main_button(style_name: str, text: str):
        main_btn.setText(text)
        main_btn.setObjectName(style_name)
        main_btn.style().unpolish(main_btn)
        main_btn.style().polish(main_btn)

    def on_main_click():
        st = app.proc.state
        if st in ("starting", "running"):
            threading.Thread(target=app.proc.stop, daemon=True).start()
        elif st != "stopping":
            app.proc.start()
        refresh()

    main_btn.clicked.connect(on_main_click)
    browser_btn.clicked.connect(open_browser)

    state_hint = {
        "stopped": "启动器会自动在后台启动服务，就绪后可在这里或浏览器继续操作",
        "starting": "正在启动 ComfyUI，首次启动约需 40 秒，请稍候…",
        "running": f"已就绪，可打开 http://127.0.0.1:{port} 使用",
        "stopping": "正在停止…",
        "error": "启动遇到问题，诊断信息已记录，助手会协助处理；可稍后重新启动",
    }

    def refresh():
        st = app.proc.state
        dot.setStyleSheet(f"background-color: {_STATUS_COLOR.get(st, '#5a6774')}; border-radius: 5px;")
        st_label.setText(_STATUS_TEXT.get(st, st))
        hint.setText(state_hint.get(st, state_hint["stopped"]))
        browser_btn.setEnabled(st == "running")
        if st in ("starting", "running", "stopping"):
            if st == "running":
                set_main_button("StopButton", "停止 ComfyUI")
            elif st == "starting":
                set_main_button("StopButton", "取消启动")
            else:
                set_main_button("PrimaryButton", "正在停止…")
                main_btn.setEnabled(False)
        else:
            main_btn.setEnabled(True)
            set_main_button("PrimaryButton", "重新启动 ComfyUI" if st == "error" else "启动 ComfyUI")

        if st != last_state["s"]:
            if st == "running" and last_state["s"] in ("starting", "stopped", None):
                open_browser()
            last_state["s"] = st

        if "error" in torch_result and torcherror_shown["done"] is False:
            row_torch[1].setText("未检测到（环境异常）")
            torcherror_shown["done"] = True
        elif torch_result.get("version") and not torcherror_shown["done"]:
            t = torch_result["version"]
            cu = f" / CUDA {torch_result['cuda']}" if torch_result.get("cuda") else ""
            row_torch[1].setText(t + cu)
            torcherror_shown["done"] = True

    torcherror_shown = {"done": False}
    timer = QTimer(panel)
    timer.timeout.connect(refresh)
    timer.start(500)
    refresh()


def _open_path(p: Path) -> None:
    if p.exists():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
