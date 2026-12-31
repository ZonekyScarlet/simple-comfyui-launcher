"""高级设置：启动预设、显卡/预览/端口、显存与精度（折叠）。"""
from __future__ import annotations

import os
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core import config as config_mod
from core import envs, hardware, plugin, runtime
from core.bg import Bg
from core.ui import card as _card
from core.ui import comfy_running as _comfy_running
from core.ui import confirm as _confirm
from core.ui import h2 as _h2
from core.ui import info as _info
from core.ui import muted as _muted
from core.ui import row_label as _row_label

TITLE = "高级设置"
ORDER = 6

DEFAULT_COMFY_ROOT = r"D:\ComfyUI-XS-3.0"

# 「恢复默认」只重置这些启动相关键，镜像源等其它配置保持不变
RESET_VALUES = {
    "comfyui_root": DEFAULT_COMFY_ROOT,
    "port": 8188,
    "listen": "127.0.0.1",
    "extra_args": "",
    "vram_mode": "auto",
    "cross_attn": "auto",
    "prec_mode": "auto",
    "gpu_device": "auto",
    "preview_method": "auto",
}

PRESETS = [
    {
        "key": "default",
        "label": "默认",
        "vram_mode": "auto",
        "cross_attn": "auto",
        "prec_mode": "auto",
        "extra_args": "",
        "desc": "默认：自动检测显存并选择最合适的参数，适合绝大多数电脑，推荐日常使用。",
    },
    {
        "key": "compat",
        "label": "兼容模式",
        "vram_mode": "auto",
        "cross_attn": "split",
        "prec_mode": "fp16",
        "extra_args": "--disable-smart-memory",
        "desc": "兼容模式：使用兼容性优先的注意力与精度设置，适合老显卡或启动异常时排查。",
    },
]
_PRESET_FIELDS = ("vram_mode", "cross_attn", "prec_mode", "extra_args")

_VRAM_DESC = {
    "auto": "自动：按检测到的显存选择档位，12G 及以上正常为 normalvram",
    "highvram": "highvram：尽量把模型留在显存中，显存足够大时更快",
    "normalvram": "normalvram：默认策略，按需在显存与内存之间搬运",
    "lowvram": "lowvram：优先节省显存，显存较小时使用",
    "novram": "novram：几乎全部在内存中计算，速度很慢",
    "gpu-only": "gpu-only：只在显存中计算，适合显存充足时",
}
_CROSS_DESC = {
    "auto": "自动：使用 PyTorch 自带的 SDP 注意力，最通用",
    "sage": "SageAttention：速度更快，需要整合包已安装 SageAttention",
    "split": "旧版 Split：兼容性备用方案",
    "subquad": "Sub-Quadratic：降低注意力部分的显存占用",
    "disabled": "关闭 Cross-Attention：仅在排查问题时使用",
}
_PREC_DESC = {
    "auto": "自动：跟随 ComfyUI 默认精度",
    "fp32": "FP32：精度最高、速度最慢",
    "fp16": "FP16：老显卡兼容性最好",
    "bf16": "BF16：30 系及更新显卡推荐",
    "fp8": "FP8：需要较新的显卡支持",
}

_COLLAPSE_TITLE = "显存与精度（不常用，默认自动）"


def _set_combo_data(combo: QComboBox, value: str) -> None:
    idx = combo.findData(value)
    if idx >= 0:
        combo.setCurrentIndex(idx)


class _NoWheelCombo(QComboBox):
    """禁用滚轮切换选项：滚动页面时不会误改下拉选择。"""

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()


class _NoWheelSpin(QSpinBox):
    """禁用滚轮改值：端口用 −/＋ 按钮或键盘输入调整。"""

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()


def _match_preset(d: dict) -> str | None:
    for p in PRESETS:
        ok = True
        for k in _PRESET_FIELDS:
            if str(d.get(k, "") or "").strip() != str(p[k]).strip():
                ok = False
                break
        if ok:
            return p["key"]
    return None


def _gpu_label(g: dict) -> str:
    idx = g.get("index", 0)
    name = str(g.get("name", "显卡") or "显卡")
    vram = g.get("vram_mb")
    if vram:
        try:
            name = f"{name}（{int(float(vram) / 1024)}G）"
        except (TypeError, ValueError):
            pass
    return f"显卡 {idx}：{name}"


def register(app, panel) -> None:
    lay = panel.layout()
    cfg = app.config
    if not isinstance(cfg.get("defaults"), dict):
        cfg["defaults"] = {}
    d = cfg["defaults"]

    # ---------- 滚动容器 ----------
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    body = QWidget()
    body.setObjectName("ScrollBody")
    bl = QVBoxLayout(body)
    bl.setContentsMargins(0, 0, 8, 4)
    bl.setSpacing(14)
    scroll.setWidget(body)
    lay.addWidget(scroll, 1)

    title = QLabel("高级设置")
    title.setObjectName("PageTitle")
    bl.addWidget(title)
    sub = QLabel("日常使用保持默认预设即可；不常用的显存与精度参数收在折叠区。修改后下次启动生效。")
    sub.setObjectName("PageSub")
    sub.setWordWrap(True)
    bl.addWidget(sub)

    # ---------- 卡片一：启动选项 ----------
    preset_card = _card()
    pv = QVBoxLayout(preset_card)
    pv.setContentsMargins(20, 16, 20, 16)
    pv.setSpacing(10)
    pv.addWidget(_h2("启动选项"))

    preset_row = QHBoxLayout()
    preset_row.setSpacing(10)
    preset_btns: dict[str, QPushButton] = {}
    for p in PRESETS:
        btn = QPushButton(p["label"])
        btn.setObjectName("PresetButton")
        btn.setCheckable(True)
        btn.setCursor(Qt.PointingHandCursor)
        preset_row.addWidget(btn)
        preset_btns[p["key"]] = btn
    preset_row.addStretch(1)
    pv.addLayout(preset_row)

    preset_desc = _muted()
    pv.addWidget(preset_desc)
    bl.addWidget(preset_card)

    # ---------- 卡片二：显卡 / 采样预览 / 端口 ----------
    dev_card = _card()
    dv = QVBoxLayout(dev_card)
    dv.setContentsMargins(20, 16, 20, 16)
    dv.setSpacing(10)
    dv.addWidget(_h2("设备与访问"))

    grid = QGridLayout()
    grid.setHorizontalSpacing(14)
    grid.setVerticalSpacing(8)
    grid.setColumnStretch(1, 1)

    # 显卡下拉：优先用 MainWindow 启动时填好的 app.gpus
    gpus: list[dict] = []
    try:
        gpus = list(getattr(app, "gpus", None) or [])
    except Exception:
        gpus = []
    if not gpus:
        try:
            gpus = list(runtime.detect_gpus() or [])
        except Exception:
            gpus = []
        try:
            app.gpus = gpus
        except Exception:
            pass

    gpu_combo = _NoWheelCombo()
    gpu_combo.setMaximumWidth(420)
    gpu_combo.addItem("自动（推荐）", "auto")
    seen_idx: set[str] = set()
    for g in gpus:
        idx = str(g.get("index", len(seen_idx)))
        if idx in seen_idx:
            continue
        seen_idx.add(idx)
        gpu_combo.addItem(_gpu_label(g), idx)
    cur_gpu = str(d.get("gpu_device", "auto") or "auto")
    if cur_gpu not in ("auto", "cpu") and cur_gpu not in seen_idx:
        gpu_combo.addItem(f"显卡 {cur_gpu}（当前未检测到）", cur_gpu)
    gpu_combo.addItem("CPU（不使用显卡，速度较慢）", "cpu")

    preview_combo = _NoWheelCombo()
    preview_combo.setMaximumWidth(420)
    for key, label in runtime.PREVIEW_MODES:
        preview_combo.addItem(label, key)

    # 端口：无原生小箭头的数字框 + 「− / ＋」步进按钮（三套主题下都清晰可见）
    port_spin = _NoWheelSpin()
    port_spin.setRange(1024, 65535)
    port_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
    port_spin.setFixedWidth(112)
    port_spin.setGroupSeparatorShown(False)
    port_spin.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    step_down = QPushButton("−")
    step_down.setObjectName("StepButton")
    step_down.setCursor(Qt.PointingHandCursor)
    step_down.setToolTip("端口减 1")
    step_up = QPushButton("+")
    step_up.setObjectName("StepButton")
    step_up.setCursor(Qt.PointingHandCursor)
    step_up.setToolTip("端口加 1")
    port_box = QWidget()
    pbl = QHBoxLayout(port_box)
    pbl.setContentsMargins(0, 0, 0, 0)
    pbl.setSpacing(6)
    pbl.addWidget(step_down)
    pbl.addWidget(port_spin)
    pbl.addWidget(step_up)
    pbl.addStretch(1)

    # ---------- 运行环境（NVIDIA / AMD / Intel） ----------
    env_combo = _NoWheelCombo()
    env_combo.setMaximumWidth(420)
    for key, label in envs.ENV_LABELS.items():
        env_combo.addItem(label, key)
    _set_combo_data(env_combo, envs.current_env(cfg))
    env_status = _muted("")

    def _refresh_env_status() -> None:
        env = str(env_combo.currentData() or "nvidia")
        if env == "nvidia":
            env_status.setText("当前使用整合包自带的 NVIDIA 环境；切换后需重启启动器生效。")
            return
        ok_env = envs.env_exists(cfg, env)
        if ok_env:
            st = envs.torch_state(cfg, env)
            ver = st.get("version") or "未检测到"
            env_status.setText(f"该环境已存在（PyTorch {ver}）；切换后需重启启动器生效。")
        else:
            env_status.setText("该环境尚未创建，切换时会自动下载并安装（需要联网，耗时较长）。")

    env_state: dict = {"busy": False, "holder": {}}
    env_bg = Bg(panel)

    def _poll_env_progress() -> None:
        if not env_state["busy"]:
            return
        last = str(env_state.get("holder", {}).get("last") or "").strip()
        if last:
            env_status.setText(last[:120])

    env_poll = QTimer(panel)
    env_poll.timeout.connect(_poll_env_progress)
    env_poll.start(300)

    def _on_env_changed(_idx: int = 0) -> None:
        env = str(env_combo.currentData() or "nvidia")
        if env == envs.current_env(cfg):
            _refresh_env_status()
            return
        if env_state["busy"]:
            return
        warn = envs.ENV_WARNINGS.get(env, "")
        if warn and not _confirm(panel, "切换运行环境", warn, default_yes=False):
            _set_combo_data(env_combo, envs.current_env(cfg))
            _refresh_env_status()
            return
        if env != "nvidia" and not envs.env_exists(cfg, env):
            _info(panel, "准备安装", "即将在整合包根目录下创建独立环境并下载对应 PyTorch，"
                                    "下载支持断点续传，中断后重试会接着已下载的部分继续。")
            env_state["busy"] = True
            env_state["holder"] = {}
            env_combo.setEnabled(False)
            env_status.setText(f"正在创建「{envs.ENV_LABELS.get(env, env)}」环境并下载 PyTorch…")
            _set_status("环境安装中，请稍候…")

            def _done(res) -> None:
                env_state["busy"] = False
                env_combo.setEnabled(True)
                data = res if isinstance(res, dict) else {"ok": False, "error": str(res)}
                if not data.get("ok"):
                    _set_combo_data(env_combo, envs.current_env(cfg))
                    _refresh_env_status()
                    _set_status(f"环境安装失败：{data.get('error') or '未知错误'}")
                    _info(panel, "安装失败", f"「{envs.ENV_LABELS.get(env, env)}」环境安装失败：\n"
                                            f"{data.get('error') or '未知错误'}\n\n"
                                            "已下载的部分会保留，重新切换本环境即可从断点继续。")
                    return
                envs.set_active_env(cfg, env)
                _save(f"已切换到「{envs.ENV_LABELS.get(env, env)}」，重启启动器后生效")
                _refresh_env_status()

            env_bg.run(lambda: envs.create_env(cfg, env, env_state["holder"]), _done, _done)
            return
        envs.set_active_env(cfg, env)
        _save(f"已切换到「{envs.ENV_LABELS.get(env, env)}」，重启启动器后生效")
        _refresh_env_status()

    grid.addWidget(_row_label("运行环境"), 0, 0)
    grid.addWidget(env_combo, 0, 1, Qt.AlignLeft)
    grid.addWidget(env_status, 1, 0, 1, 2)

    grid.addWidget(_row_label("显卡选择"), 2, 0)
    grid.addWidget(gpu_combo, 2, 1, Qt.AlignLeft)
    grid.addWidget(
        _muted("选择「CPU」将以纯 CPU 模式启动（速度很慢，仅建议排查问题时使用）；"
               "多显卡电脑会记录所选显卡编号，单显卡保持「自动」即可。"),
        3, 0, 1, 2,
    )
    grid.addWidget(_row_label("采样预览"), 4, 0)
    grid.addWidget(preview_combo, 4, 1, Qt.AlignLeft)
    grid.addWidget(_muted("自动即可；觉得占资源或拖慢生成时可以关闭，快速模式使用 TAESD 小图预览。"), 5, 0, 1, 2)
    grid.addWidget(_row_label("服务端口"), 6, 0)
    grid.addWidget(port_box, 6, 1, Qt.AlignLeft)
    grid.addWidget(_muted("默认 8188，不会自动改端口；若被占用会弹窗提醒，请手动调整后点「保存设置」。"), 7, 0, 1, 2)
    dv.addLayout(grid)
    bl.addWidget(dev_card)

    # ---------- 卡片四：显存与精度（可折叠，默认收起） ----------
    col_card = _card()
    cv = QVBoxLayout(col_card)
    cv.setContentsMargins(20, 14, 20, 14)
    cv.setSpacing(8)

    col_header = QPushButton("▸  " + _COLLAPSE_TITLE)
    col_header.setObjectName("CollapseHeader")
    col_header.setCheckable(True)
    col_header.setCursor(Qt.PointingHandCursor)
    cv.addWidget(col_header)

    col_body = QWidget()
    cb = QGridLayout(col_body)
    cb.setContentsMargins(0, 6, 0, 2)
    cb.setHorizontalSpacing(14)
    cb.setVerticalSpacing(10)
    cb.setColumnStretch(2, 1)

    vram_combo = _NoWheelCombo()
    vram_combo.setMinimumWidth(200)
    vram_combo.setMaximumWidth(240)
    for key, label in runtime.VRAM_MODES:
        vram_combo.addItem(label, key)
    cross_combo = _NoWheelCombo()
    cross_combo.setMinimumWidth(200)
    cross_combo.setMaximumWidth(240)
    for key, label in runtime.CROSS_MODES:
        cross_combo.addItem(label, key)
    prec_combo = _NoWheelCombo()
    prec_combo.setMinimumWidth(200)
    prec_combo.setMaximumWidth(240)
    for key, label in runtime.PREC_MODES:
        prec_combo.addItem(label, key)

    vram_desc = _muted()
    cross_desc = _muted()
    prec_desc = _muted()

    cb.addWidget(_row_label("显存分配"), 0, 0)
    cb.addWidget(vram_combo, 0, 1)
    cb.addWidget(vram_desc, 0, 2)
    cb.addWidget(_row_label("注意力加速"), 1, 0)
    cb.addWidget(cross_combo, 1, 1)
    cb.addWidget(cross_desc, 1, 2)
    cb.addWidget(_row_label("计算精度"), 2, 0)
    cb.addWidget(prec_combo, 2, 1)
    cb.addWidget(prec_desc, 2, 2)
    cb.addWidget(_muted("SDP 最通用；SageAttention 已安装可选。"), 3, 0, 1, 3)

    col_body.setVisible(False)
    cv.addWidget(col_body)
    bl.addWidget(col_card)

    # ---------- 底部操作按钮 ----------
    action_row = QHBoxLayout()
    action_row.setSpacing(10)
    save_btn = QPushButton("保存设置")
    save_btn.setObjectName("PrimaryButton")
    save_btn.setCursor(Qt.PointingHandCursor)
    reset_btn = QPushButton("恢复默认")
    reset_btn.setCursor(Qt.PointingHandCursor)
    status_lbl = QLabel("")
    status_lbl.setObjectName("Muted")
    status_lbl.setWordWrap(True)
    action_row.addWidget(save_btn)
    action_row.addWidget(reset_btn)
    action_row.addWidget(status_lbl, 1)
    bl.addLayout(action_row)

    bl.addStretch(1)

    # ======================= 逻辑 =======================

    def _set_status(text: str) -> None:
        status_lbl.setText(text)

    def _save(msg: str) -> None:
        try:
            config_mod.save_config(cfg)
        except Exception as e:  # noqa: BLE001
            _set_status(f"保存失败：{e}")
            return
        _set_status(msg)

    def _update_vram_desc() -> None:
        vram_desc.setText(_VRAM_DESC.get(str(vram_combo.currentData() or "auto"), ""))

    def _update_cross_desc() -> None:
        cross_desc.setText(_CROSS_DESC.get(str(cross_combo.currentData() or "auto"), ""))

    def _update_prec_desc() -> None:
        prec_desc.setText(_PREC_DESC.get(str(prec_combo.currentData() or "auto"), ""))

    def _refresh_preset() -> None:
        active = _match_preset(d)
        for key, btn in preset_btns.items():
            btn.setChecked(key == active)
        if active:
            p = next(x for x in PRESETS if x["key"] == active)
            preset_desc.setText(p["desc"])
        else:
            preset_desc.setText("自定义：当前启动参数与预设都不同，可点击上方预设一键恢复为推荐配置。")

    def _sync_controls() -> None:
        combos = [env_combo, gpu_combo, preview_combo, vram_combo, cross_combo, prec_combo]
        for w in combos:
            w.blockSignals(True)
        port_spin.blockSignals(True)
        _set_combo_data(env_combo, envs.current_env(cfg))
        _set_combo_data(gpu_combo, str(d.get("gpu_device", "auto") or "auto"))
        _set_combo_data(preview_combo, str(d.get("preview_method", "auto") or "auto"))
        _set_combo_data(vram_combo, str(d.get("vram_mode", "auto") or "auto"))
        _set_combo_data(cross_combo, str(d.get("cross_attn", "auto") or "auto"))
        _set_combo_data(prec_combo, str(d.get("prec_mode", "auto") or "auto"))
        try:
            port_spin.setValue(int(d.get("port", 8188)))
        except (TypeError, ValueError):
            port_spin.setValue(8188)
        for w in combos:
            w.blockSignals(False)
        port_spin.blockSignals(False)
        _update_vram_desc()
        _update_cross_desc()
        _update_prec_desc()
        _refresh_env_status()

    def apply_preset(key: str) -> None:
        p = next((x for x in PRESETS if x["key"] == key), None)
        if not p:
            return
        for field in _PRESET_FIELDS:
            d[field] = p[field]
        _sync_controls()
        _refresh_preset()
        _save(f"已应用「{p['label']}」预设并保存")

    def restore_defaults() -> None:
        ret = QMessageBox.question(
            panel,
            "恢复默认",
            "将把启动相关设置恢复为默认值（不会影响镜像源等其它配置），确定继续吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ret != QMessageBox.Yes:
            return
        for k, v in RESET_VALUES.items():
            d[k] = v
        _sync_controls()
        _refresh_preset()
        _save("已恢复默认设置并保存")
        if hasattr(app, "notify_root_changed"):
            app.notify_root_changed()

    def toggle_collapse(checked: bool) -> None:
        col_body.setVisible(bool(checked))
        col_header.setText(("▾  " if checked else "▸  ") + _COLLAPSE_TITLE)

    def on_gpu_changed(_idx: int = 0) -> None:
        d["gpu_device"] = str(gpu_combo.currentData() or "auto")

    def on_preview_changed(_idx: int = 0) -> None:
        d["preview_method"] = str(preview_combo.currentData() or "auto")

    def on_port_changed(val: int) -> None:
        d["port"] = int(val)
        proc = getattr(app, "proc", None)
        if proc is not None:
            proc.port = int(val)

    def on_vram_changed(_idx: int = 0) -> None:
        d["vram_mode"] = str(vram_combo.currentData() or "auto")
        _update_vram_desc()
        _refresh_preset()

    def on_cross_changed(_idx: int = 0) -> None:
        d["cross_attn"] = str(cross_combo.currentData() or "auto")
        _update_cross_desc()
        _refresh_preset()

    def on_prec_changed(_idx: int = 0) -> None:
        d["prec_mode"] = str(prec_combo.currentData() or "auto")
        _update_prec_desc()
        _refresh_preset()

    # ---------- 信号连接 ----------
    for key, btn in preset_btns.items():
        btn.clicked.connect(lambda checked=False, k=key: apply_preset(k))
    gpu_combo.currentIndexChanged.connect(on_gpu_changed)
    env_combo.currentIndexChanged.connect(_on_env_changed)
    preview_combo.currentIndexChanged.connect(on_preview_changed)
    port_spin.valueChanged.connect(on_port_changed)
    step_down.clicked.connect(lambda checked=False: port_spin.stepDown())
    step_up.clicked.connect(lambda checked=False: port_spin.stepUp())
    vram_combo.currentIndexChanged.connect(on_vram_changed)
    cross_combo.currentIndexChanged.connect(on_cross_changed)
    prec_combo.currentIndexChanged.connect(on_prec_changed)
    col_header.toggled.connect(toggle_collapse)
    save_btn.clicked.connect(lambda: _save("已保存"))
    reset_btn.clicked.connect(restore_defaults)

    _sync_controls()
    _refresh_preset()

    # ---------- 运行环境完整信息（首页仅保留精简摘要） ----------
    env_card = _card()
    ev = QVBoxLayout(env_card)
    ev.setContentsMargins(20, 16, 20, 16)
    ev.setSpacing(10)
    ev.addWidget(_h2("运行环境"))
    eg = QGridLayout()
    eg.setHorizontalSpacing(18)
    eg.setVerticalSpacing(8)
    eg.setColumnStretch(1, 1)
    gpus_now = getattr(app, "gpus", []) or []
    gpu_now = next((g for g in gpus_now if g.get("vram_mb")), gpus_now[0] if gpus_now else None)
    gpu_txt = (
        f"{gpu_now['name']} · {gpu_now['vram_mb'] / 1024:.0f}G"
        if gpu_now and gpu_now.get("vram_mb") else (gpu_now["name"] if gpu_now else "未检测到显卡")
    )
    env_rows = [
        ("整合包路径", str(d.get("comfyui_root", "") or "")),
        ("显卡", gpu_txt),
        ("显存优化", runtime.vram_flag_label(runtime.resolve_vram(cfg, gpu_now))),
        ("Cross-Attention", dict(runtime.CROSS_MODES).get(str(d.get("cross_attn", "auto")).lower(), "自动")),
        ("计算精度", dict(runtime.PREC_MODES).get(str(d.get("prec_mode", "auto")).lower(), "自动")),
        ("PyTorch", "检测中…"),
    ]
    env_vals = []
    for i, (k, v) in enumerate(env_rows):
        vl = QLabel(v)
        vl.setWordWrap(True)
        eg.addWidget(_row_label(k), i, 0, Qt.AlignTop)
        eg.addWidget(vl, i, 1)
        env_vals.append(vl)
    ev.addLayout(eg)
    bl.addWidget(env_card)
    bl.addStretch(1)

    def _on_root_changed() -> None:
        env_vals[0].setText(str(d.get("comfyui_root", "") or ""))

    panel._on_root_changed = _on_root_changed

    def _detect_torch_env():
        r = runtime.detect_torch(cfg)
        if "error" in r:
            txt = "未检测到（环境异常）"
        elif r.get("version"):
            txt = r["version"] + (f" / CUDA {r['cuda']}" if r.get("cuda") else "")
        else:
            txt = "未检测到"
        env_vals[-1].setText(txt)

    plugin.on_first_show(panel, lambda: threading.Thread(target=_detect_torch_env, daemon=True).start())

    # ======================= 第 2 期：导入旧整合包 / 体检与显示项（靠下、默认收起） =======================
    bundle_bg = Bg(panel)

    # ---------- B7：导入旧整合包（折叠，默认收起） ----------
    bundle_card = _card()
    bundle_v = QVBoxLayout(bundle_card)
    bundle_v.setContentsMargins(20, 14, 20, 14)
    bundle_v.setSpacing(8)
    bundle_header = QPushButton("▸  导入旧整合包（默认收起）")
    bundle_header.setObjectName("CollapseHeader")
    bundle_header.setCheckable(True)
    bundle_header.setCursor(Qt.PointingHandCursor)
    bundle_v.addWidget(bundle_header)

    bundle_body = QWidget()
    bundle_b = QVBoxLayout(bundle_body)
    bundle_b.setContentsMargins(0, 6, 0, 2)
    bundle_b.setSpacing(8)
    bundle_row = QHBoxLayout()
    bundle_row.setSpacing(8)
    bundle_choose = QPushButton("选择目录…")
    bundle_take = QPushButton("一键接管")
    bundle_take.setObjectName("PrimaryButton")
    bundle_back = QPushButton("切回上一套")
    for b in (bundle_choose, bundle_take, bundle_back):
        b.setCursor(Qt.PointingHandCursor)
        bundle_row.addWidget(b)
    bundle_row.addStretch(1)
    bundle_b.addLayout(bundle_row)
    bundle_info = _muted("选择旧秋叶整合包根目录，只读识别 Python、ComfyUI 与模型目录；接管只改路径配置，不移动或删除任何文件。")
    bundle_b.addWidget(bundle_info)
    bundle_body.setVisible(False)
    bundle_v.addWidget(bundle_body)
    bl.addWidget(bundle_card)

    # ---------- 环境体检重新打开（不显眼的一行） ----------
    maint_row = QHBoxLayout()
    maint_row.setSpacing(10)
    maint_row.addWidget(_muted("需要重新检查硬件、目录与网络时，可再运行一次三步体检。"), 1)
    wizard_btn = QPushButton("重新运行环境体检")
    wizard_btn.setCursor(Qt.PointingHandCursor)
    maint_row.addWidget(wizard_btn)
    bl.addLayout(maint_row)

    # ---------- 清理与卸载（一键清理启动器自身配置与运行数据） ----------
    cleanup_row = QHBoxLayout()
    cleanup_row.setSpacing(10)
    cleanup_row.addWidget(
        _muted("彻底卸载启动器前，可一键清理本机配置与运行数据（不影响 ComfyUI 本体、模型、插件和工作流）。"),
        1,
    )
    cleanup_btn = QPushButton("一键清理配置")
    cleanup_btn.setObjectName("CompactStopButton")
    cleanup_btn.setCursor(Qt.PointingHandCursor)
    cleanup_row.addWidget(cleanup_btn)
    bl.addLayout(cleanup_row)

    # ======================= 新增逻辑 =======================
    bundle_state: dict[str, object] = {"result": {}}
    prev_paths = {"comfyui_root": "", "python_exe": ""}
    prev_cfg = d.get("bundle_previous")
    if isinstance(prev_cfg, dict):
        prev_paths["comfyui_root"] = str(prev_cfg.get("comfyui_root") or "")
        prev_paths["python_exe"] = str(prev_cfg.get("python_exe") or "")

    def _toggle_bundle(checked: bool) -> None:
        bundle_body.setVisible(bool(checked))
        bundle_header.setText(("▾  " if checked else "▸  ") + "导入旧整合包（默认收起）")

    def _sync_back_btn() -> None:
        bundle_back.setEnabled(bool(prev_paths.get("comfyui_root")))

    def _after_scan(res: dict) -> None:
        data = res if isinstance(res, dict) else {}
        bundle_state["result"] = data
        ok = bool(data.get("ok"))
        notes = [str(n) for n in (data.get("notes") or [])]
        cats = [k for k in (data.get("model_paths") or {}) if k != "models"]
        head = ("识别成功，可点「一键接管」。" if ok else "识别不完整，建议重新选择整合包根目录。")
        detail = "　".join(notes[:3])
        if cats:
            detail += f"　分类目录：{'、'.join(cats[:8])}" + ("…" if len(cats) > 8 else "")
        bundle_info.setText(head + "  " + detail)
        bundle_take.setEnabled(ok)

    def _choose_bundle() -> None:
        start = str(d.get("comfyui_root", "") or "")
        chosen = QFileDialog.getExistingDirectory(panel, "选择旧整合包根目录", start if os.path.isdir(start) else "")
        if not chosen:
            return
        bundle_info.setText("正在只读识别旧整合包（后台进行）…")
        bundle_take.setEnabled(False)
        bundle_bg.run(
            lambda: hardware.scan_bundle(chosen),
            _after_scan,
            lambda e: _after_scan({"ok": False, "notes": [f"识别失败：{e}"], "model_paths": {}}),
        )

    def _takeover() -> None:
        data = bundle_state.get("result")
        r = data if isinstance(data, dict) else {}
        if not r.get("ok"):
            QMessageBox.information(panel, "提示", "请先选择目录并完成识别，再执行接管。")
            return
        old_root = str(d.get("comfyui_root", "") or "")
        old_py = str(d.get("python_exe", "") or "")
        if old_root or old_py:
            prev_paths["comfyui_root"] = old_root
            prev_paths["python_exe"] = old_py
            d["bundle_previous"] = dict(prev_paths)
        d["comfyui_root"] = str(r.get("comfyui_root") or "")
        d["python_exe"] = str(r.get("python_exe") or "")
        _save("已接管旧整合包路径并保存")
        bundle_info.setText(f"已接管：{d['comfyui_root']}　仅修改路径配置，重启 ComfyUI 后生效；可点「切回上一套」恢复。")
        _sync_back_btn()
        if hasattr(app, "notify_root_changed"):
            app.notify_root_changed()

    def _switch_back() -> None:
        if not prev_paths.get("comfyui_root"):
            QMessageBox.information(panel, "提示", "还没有记录上一套路径。")
            return
        cur = {"comfyui_root": str(d.get("comfyui_root", "") or ""), "python_exe": str(d.get("python_exe", "") or "")}
        d["comfyui_root"] = prev_paths["comfyui_root"]
        d["python_exe"] = prev_paths["python_exe"] or "python\\python.exe"
        prev_paths.update(cur)
        d["bundle_previous"] = dict(prev_paths)
        _save("已切回上一套路径并保存")
        bundle_info.setText(f"已切回上一套：{d['comfyui_root']}　重启 ComfyUI 后生效。")
        if hasattr(app, "notify_root_changed"):
            app.notify_root_changed()

    def _open_wizard() -> None:
        try:
            from core.wizard import show_wizard
            show_wizard(app, force=True)
        except Exception as e:  # noqa: BLE001
            _set_status(f"体检向导打开失败：{e}")

    def _on_cleanup_launcher() -> None:
        port = int(d.get("port", 8188) or 8188)
        if _comfy_running(app, port):
            _info(
                panel, "无法清理",
                "请先停止 ComfyUI 后再执行清理，以免日志或数据库文件被占用。",
            )
            return
        paths = config_mod.launcher_data_paths(cfg)
        if not paths:
            _info(panel, "一键清理配置", "没有找到需要清理的启动器配置与运行数据。")
            return
        nl = chr(10)
        lines = nl.join(f"· {p}" for p in paths)
        msg = (
            "将删除以下启动器自身的配置与运行数据：" + nl + nl
            + lines + nl + nl
            + "仅清理启动器自身配置与数据，绝不改动 ComfyUI 本体、模型、插件和工作流。" + nl
            + "清理完成后启动器会自动退出，确定继续吗？"
        )
        if not _confirm(panel, "一键清理启动器配置", msg, default_yes=False):
            return
        res = config_mod.cleanup_launcher_data(cfg)
        try:
            app._skip_save_on_close = True
        except Exception:  # noqa: BLE001
            pass
        removed = res.get("removed") or []
        failed = res.get("failed") or []
        if not failed:
            _info(
                panel, "清理完成",
                "已清理全部启动器配置与运行数据。点击「知道了」后启动器将自动退出，"
                "随后直接删除启动器 exe 文件即可完成彻底卸载。",
            )
        else:
            fail_lines = nl.join(f"· {p}" for p in failed)
            _info(
                panel, "清理完成（部分失败）",
                f"已清理 {len(removed)} 项，但以下文件被占用无法删除，请关闭占用后手动删除：{nl}{nl}{fail_lines}",
            )
        inst = QApplication.instance()
        if inst is not None:
            inst.quit()

    # ---------- 新增信号连接 ----------
    bundle_header.toggled.connect(_toggle_bundle)
    bundle_choose.clicked.connect(_choose_bundle)
    bundle_take.clicked.connect(_takeover)
    bundle_back.clicked.connect(_switch_back)
    wizard_btn.clicked.connect(_open_wizard)
    cleanup_btn.clicked.connect(_on_cleanup_launcher)
    bundle_take.setEnabled(False)
    _sync_back_btn()
