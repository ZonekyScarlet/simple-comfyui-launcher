"""高级设置：启动预设、显卡/预览/端口、整合包路径、显存与精度（折叠）、更新检查。"""
from __future__ import annotations

import os
import re
import tempfile
import threading
from collections import deque
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core import branding, hardware, plugin, runtime
from core import config as config_mod
from core.bg import Bg
from core.ui import card as _card
from core.ui import h2 as _h2
from core.ui import muted as _muted
from core.ui import row_label as _row_label
from version import __version__, display_version

TITLE = "高级设置"
ORDER = 6

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def strip_ansi(text: str) -> str:
    """去掉终端颜色/控制转义序列，避免 Qt 纯文本框显示成方框乱码。"""
    return _ANSI_RE.sub("", text).replace("\r", "").replace("\x1b", "").replace("\x07", "")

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
        "key": "safe",
        "label": "保守（留余量）",
        "vram_mode": "auto",
        "cross_attn": "auto",
        "prec_mode": "auto",
        "extra_args": "--reserve-vram 0.8",
        "desc": "保守（留余量）：在默认基础上为系统预留约 0.8G 显存，适合显存紧张或同时打开其他软件时。",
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

    gpu_combo = QComboBox()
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

    preview_combo = QComboBox()
    preview_combo.setMaximumWidth(420)
    for key, label in runtime.PREVIEW_MODES:
        preview_combo.addItem(label, key)

    # 端口：无原生小箭头的数字框 + 「− / ＋」步进按钮（三套主题下都清晰可见）
    port_spin = QSpinBox()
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

    grid.addWidget(_row_label("显卡选择"), 0, 0)
    grid.addWidget(gpu_combo, 0, 1, Qt.AlignLeft)
    grid.addWidget(
        _muted("选择「CPU」将以纯 CPU 模式启动（速度很慢，仅建议排查问题时使用）；"
               "多显卡电脑会记录所选显卡编号，单显卡保持「自动」即可。"),
        1, 0, 1, 2,
    )
    grid.addWidget(_row_label("采样预览"), 2, 0)
    grid.addWidget(preview_combo, 2, 1, Qt.AlignLeft)
    grid.addWidget(_muted("自动即可；觉得占资源或拖慢生成时可以关闭，快速模式使用 TAESD 小图预览。"), 3, 0, 1, 2)
    grid.addWidget(_row_label("服务端口"), 4, 0)
    grid.addWidget(port_box, 4, 1, Qt.AlignLeft)
    grid.addWidget(_muted("默认 8188，不会自动改端口；若被占用会弹窗提醒，请手动调整后点「保存设置」。"), 5, 0, 1, 2)
    dv.addLayout(grid)
    bl.addWidget(dev_card)

    # ---------- 卡片三：整合包路径 ----------
    path_card = _card()
    pth = QVBoxLayout(path_card)
    pth.setContentsMargins(20, 16, 20, 16)
    pth.setSpacing(10)
    pth.addWidget(_h2("整合包路径"))
    path_row = QHBoxLayout()
    path_row.setSpacing(8)
    path_edit = QLineEdit()
    path_edit.setReadOnly(True)
    path_edit.setText(str(d.get("comfyui_root", DEFAULT_COMFY_ROOT) or DEFAULT_COMFY_ROOT))
    path_row.addWidget(path_edit, 1)
    choose_btn = QPushButton("选择目录…")
    choose_btn.setCursor(Qt.PointingHandCursor)
    restore_btn = QPushButton("恢复默认路径")
    restore_btn.setCursor(Qt.PointingHandCursor)
    path_row.addWidget(choose_btn, 0)
    path_row.addWidget(restore_btn, 0)
    pth.addLayout(path_row)
    pth.addWidget(_muted(f"默认路径：{DEFAULT_COMFY_ROOT}。修改后下次启动生效，仅记录路径，不会移动或删除任何文件。"))
    bl.addWidget(path_card)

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

    vram_combo = QComboBox()
    vram_combo.setMinimumWidth(200)
    vram_combo.setMaximumWidth(240)
    for key, label in runtime.VRAM_MODES:
        vram_combo.addItem(label, key)
    cross_combo = QComboBox()
    cross_combo.setMinimumWidth(200)
    cross_combo.setMaximumWidth(240)
    for key, label in runtime.CROSS_MODES:
        cross_combo.addItem(label, key)
    prec_combo = QComboBox()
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

    # ---------- 卡片五：更新检查 ----------
    upd_card = _card()
    uv = QVBoxLayout(upd_card)
    uv.setContentsMargins(20, 16, 20, 16)
    uv.setSpacing(10)
    upd_row = QHBoxLayout()
    upd_row.setSpacing(10)
    upd_title = _h2("版本更新")
    upd_row.addWidget(upd_title)
    ver_lbl = QLabel(f"当前版本 V{display_version()}")
    ver_lbl.setObjectName("Muted")
    upd_row.addWidget(ver_lbl)
    upd_row.addStretch(1)
    upd_btn = QPushButton("检查更新")
    upd_btn.setCursor(Qt.PointingHandCursor)
    upd_row.addWidget(upd_btn)
    uv.addLayout(upd_row)
    upd_status = _muted("点击「检查更新」获取启动器最新版本。")
    uv.addWidget(upd_status)
    bl.addWidget(upd_card)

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
            preset_desc.setText("自定义：当前启动参数与三个预设都不同，可点击上方预设一键恢复为推荐配置。")

    def _sync_controls() -> None:
        combos = [gpu_combo, preview_combo, vram_combo, cross_combo, prec_combo]
        for w in combos:
            w.blockSignals(True)
        port_spin.blockSignals(True)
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
        path_edit.setText(str(d.get("comfyui_root", DEFAULT_COMFY_ROOT) or DEFAULT_COMFY_ROOT))
        _update_vram_desc()
        _update_cross_desc()
        _update_prec_desc()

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

    def choose_dir() -> None:
        cur = str(d.get("comfyui_root", "") or "")
        start = cur if os.path.isdir(cur) else ""
        chosen = QFileDialog.getExistingDirectory(panel, "选择 ComfyUI 整合包目录", start)
        if chosen:
            resolved = runtime.resolve_bundle_root(chosen, str(d.get("python_exe", "") or ""))
            d["comfyui_root"] = os.path.normpath(resolved)
            path_edit.setText(str(d["comfyui_root"]))
            if os.path.normpath(resolved).lower() != os.path.normpath(chosen).lower():
                QMessageBox.information(
                    panel, "已自动定位整合包根目录",
                    f"所选目录不是整合包根目录，已自动调整为：\n{d['comfyui_root']}",
                )

    def restore_root() -> None:
        d["comfyui_root"] = DEFAULT_COMFY_ROOT
        path_edit.setText(DEFAULT_COMFY_ROOT)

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

    # ---------- 更新检查（后台线程 + QTimer 轮询，不在线程里碰 Qt 控件） ----------
    upd_events: list[tuple[str, object, object]] = []
    upd_state: dict[str, object] = {"busy": False, "result": None}

    def _upd_check_worker() -> None:
        try:
            from core import updater as _updater  # 延迟导入，模块未就绪也不影响页面
        except Exception:  # noqa: BLE001
            upd_events.append(("check", {"error": "__missing__"}, None))
            return
        fn = getattr(_updater, "check_update", None)
        if not callable(fn):
            upd_events.append(("check", {"error": "__missing__"}, None))
            return
        try:
            res = fn(cfg, __version__)
            if not isinstance(res, dict):
                res = {"available": False, "error": "更新接口返回数据格式异常"}
        except Exception as e:  # noqa: BLE001
            res = {"available": False, "error": str(e) or "未知错误"}
        upd_events.append(("check", res, None))

    def _upd_download_worker(url: str, sha256: str) -> None:
        try:
            from core import updater as _updater
        except Exception:  # noqa: BLE001
            upd_events.append(("download", "miss", None))
            return
        dl = getattr(_updater, "download_file", None)
        ap = getattr(_updater, "apply_update", None)
        if not callable(dl) or not callable(ap):
            upd_events.append(("download", "miss", None))
            return
        dest_dir = tempfile.gettempdir()
        try:
            path = dl(url, dest_dir, sha256=sha256)
        except TypeError:
            try:
                path = dl(url, dest_dir)
            except Exception as e:  # noqa: BLE001
                upd_events.append(("download", "err", str(e) or "未知错误"))
                return
        except Exception as e:  # noqa: BLE001
            upd_events.append(("download", "err", str(e) or "未知错误"))
            return
        if not path:
            upd_events.append(("download", "err", "未获取到下载文件"))
            return
        try:
            applied = ap(path)
        except Exception as e:  # noqa: BLE001
            upd_events.append(("download", "err", f"应用更新失败：{e}"))
            return
        upd_events.append(("download", "ok", applied))

    def _upd_reset_btn(text: str = "检查更新") -> None:
        upd_state["busy"] = False
        upd_btn.setText(text)
        upd_btn.setEnabled(True)

    def _upd_poll() -> None:
        while upd_events:
            kind, a, b = upd_events.pop(0)
            if kind == "check":
                res = a if isinstance(a, dict) else {}
                err = str(res.get("error") or "").strip()
                if err == "__missing__":
                    upd_status.setText("更新模块未就绪")
                    _upd_reset_btn()
                elif err:
                    upd_status.setText(f"检查失败：{err}")
                    _upd_reset_btn()
                elif res.get("available"):
                    upd_state["result"] = res
                    latest = str(res.get("latest") or "").strip()
                    notes = str(res.get("notes") or "").strip()
                    msg = f"发现新版本 {latest}" if latest else "发现新版本"
                    if notes:
                        msg += f"（{notes}）"
                    upd_status.setText(msg)
                    _upd_reset_btn("下载更新")
                else:
                    upd_state["result"] = None
                    upd_status.setText("已是最新版本")
                    _upd_reset_btn()
            else:  # download
                # 无论下载结果如何，都清空已发现的更新，让按钮回到「检查更新」语义
                upd_state["result"] = None
                if a == "miss":
                    upd_status.setText("更新模块未就绪")
                    _upd_reset_btn()
                elif a == "err":
                    upd_status.setText(f"下载失败：{b}")
                    _upd_reset_btn("下载更新")
                else:  # ok
                    if b is None:
                        upd_status.setText("开发模式不执行替换，正式 exe 下生效")
                    else:
                        upd_status.setText("更新已下载，重启启动器后生效")
                    _upd_reset_btn()

    def on_upd_click() -> None:
        if upd_state["busy"]:
            return
        res = upd_state.get("result")
        if isinstance(res, dict) and res.get("available"):
            url = str(res.get("url") or "").strip()
            if not url:
                upd_status.setText("下载失败：更新地址为空")
                return
            upd_state["busy"] = True
            upd_btn.setEnabled(False)
            upd_btn.setText("正在下载…")
            upd_status.setText("正在下载…")
            sha = str(res.get("sha256") or "")
            threading.Thread(target=_upd_download_worker, args=(url, sha), daemon=True).start()
        else:
            upd_state["busy"] = True
            upd_btn.setEnabled(False)
            upd_btn.setText("检查中…")
            upd_status.setText("正在检查更新…")
            threading.Thread(target=_upd_check_worker, daemon=True).start()

    # ---------- 信号连接 ----------
    for key, btn in preset_btns.items():
        btn.clicked.connect(lambda checked=False, k=key: apply_preset(k))
    gpu_combo.currentIndexChanged.connect(on_gpu_changed)
    preview_combo.currentIndexChanged.connect(on_preview_changed)
    port_spin.valueChanged.connect(on_port_changed)
    step_down.clicked.connect(lambda checked=False: port_spin.stepDown())
    step_up.clicked.connect(lambda checked=False: port_spin.stepUp())
    vram_combo.currentIndexChanged.connect(on_vram_changed)
    cross_combo.currentIndexChanged.connect(on_cross_changed)
    prec_combo.currentIndexChanged.connect(on_prec_changed)
    col_header.toggled.connect(toggle_collapse)
    choose_btn.clicked.connect(choose_dir)
    restore_btn.clicked.connect(restore_root)
    save_btn.clicked.connect(lambda: _save("已保存"))
    reset_btn.clicked.connect(restore_defaults)
    upd_btn.clicked.connect(on_upd_click)

    poll_timer = QTimer(panel)
    poll_timer.timeout.connect(_upd_poll)
    poll_timer.start(150)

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

    # ======================= 第 2 期：运行日志 / 导入旧整合包 / 体检与显示项（靠下、默认收起） =======================
    adv_pal = branding.palette_for(branding.theme_key(cfg))
    log_bg = Bg(panel)
    bundle_bg = Bg(panel)

    # ---------- A7：运行日志（折叠，默认收起） ----------
    log_card = _card()
    log_v = QVBoxLayout(log_card)
    log_v.setContentsMargins(20, 14, 20, 14)
    log_v.setSpacing(8)
    log_header = QPushButton("▸  运行日志（默认收起）")
    log_header.setObjectName("CollapseHeader")
    log_header.setCheckable(True)
    log_header.setCursor(Qt.PointingHandCursor)
    log_v.addWidget(log_header)

    log_body = QWidget()
    log_b = QVBoxLayout(log_body)
    log_b.setContentsMargins(0, 6, 0, 2)
    log_b.setSpacing(8)
    log_tools = QHBoxLayout()
    log_tools.setSpacing(8)
    log_filter = QLineEdit()
    log_filter.setPlaceholderText("按关键字过滤（留空显示全部）")
    log_filter.setMaximumWidth(280)
    log_refresh = QPushButton("刷新")
    log_copy = QPushButton("复制")
    log_open = QPushButton("打开日志目录")
    for b in (log_refresh, log_copy, log_open):
        b.setCursor(Qt.PointingHandCursor)
        log_tools.addWidget(b)
    log_tools.addWidget(log_filter, 1)
    log_b.addLayout(log_tools)

    log_view = QPlainTextEdit()
    log_view.setReadOnly(True)
    log_view.setLineWrapMode(QPlainTextEdit.NoWrap)
    log_view.setMinimumHeight(220)
    log_view.setStyleSheet(
        f"QPlainTextEdit {{ background: {adv_pal['input_bg']}; color: {adv_pal['input_text']}; "
        f"border: 1px solid {adv_pal['card_border']}; border-radius: 6px; padding: 8px; }}"
    )
    log_b.addWidget(log_view, 1)
    log_status = _muted("展开后自动读取最近的运行日志。")
    log_b.addWidget(log_status)
    log_body.setVisible(False)
    log_v.addWidget(log_body)
    bl.addWidget(log_card)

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

    # ======================= 新增逻辑 =======================
    log_state: dict[str, object] = {"lines": [], "path": "", "dir": ""}
    bundle_state: dict[str, object] = {"result": {}}
    prev_paths = {"comfyui_root": "", "python_exe": ""}
    prev_cfg = d.get("bundle_previous")
    if isinstance(prev_cfg, dict):
        prev_paths["comfyui_root"] = str(prev_cfg.get("comfyui_root") or "")
        prev_paths["python_exe"] = str(prev_cfg.get("python_exe") or "")

    def _log_lines_limit() -> int:
        lv_cfg = d.get("log_viewer")
        if not isinstance(lv_cfg, dict):
            return 200
        try:
            return max(20, min(2000, int(lv_cfg.get("lines", 200))))
        except (TypeError, ValueError):
            return 200

    def _log_worker() -> dict:
        root = Path(str(d.get("comfyui_root", "") or ""))
        log_dir = root / "_launcher" / "logs"
        limit = _log_lines_limit()
        proc_path = getattr(getattr(app, "proc", None), "log_path", None)
        path = Path(str(proc_path)) if proc_path else None
        if path is None or not path.is_file():
            try:
                cands = sorted(
                    (p for p in log_dir.glob("comfy_*.log") if p.is_file()),
                    key=lambda p: p.stat().st_mtime, reverse=True,
                )
                path = cands[0] if cands else None
            except OSError:
                path = None
        lines: list[str] = []
        err = ""
        if path is None:
            err = "尚未生成运行日志：启动一次 ComfyUI 后即可在这里查看，日志目录为 " + str(log_dir)
        else:
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    lines = [strip_ansi(ln.rstrip("\r\n")) for ln in deque(f, maxlen=limit)]
            except OSError as e:
                err = f"日志读取失败：{e}"
        return {"path": str(path) if path else "", "dir": str(log_dir), "lines": lines, "error": err}

    def _visible_log_text() -> str:
        kw = log_filter.text().strip()
        lines = log_state["lines"]
        if not isinstance(lines, list):
            return ""
        return "\n".join(ln for ln in lines if not kw or kw.lower() in str(ln).lower())

    def _render_log(err: str = "") -> None:
        lines = log_state["lines"] if isinstance(log_state["lines"], list) else []
        kw = log_filter.text().strip()
        shown = [ln for ln in lines if not kw or kw.lower() in str(ln).lower()]
        log_view.setPlainText("\n".join(str(ln) for ln in shown))
        if err:
            log_status.setText(err)
        elif not lines:
            log_status.setText("日志为空，或尚未启动过 ComfyUI。")
        else:
            suffix = f"（关键字：{kw}）" if kw else ""
            log_status.setText(
                f"共读取 {len(lines)} 行，显示 {len(shown)} 行{suffix}　来源：{log_state['path'] or log_state['dir']}"
            )

    def _after_log(res: dict) -> None:
        data = res if isinstance(res, dict) else {}
        log_state["lines"] = list(data.get("lines") or [])
        log_state["path"] = str(data.get("path") or "")
        log_state["dir"] = str(data.get("dir") or "")
        _render_log(str(data.get("error") or ""))

    def _load_log() -> None:
        log_status.setText("正在读取日志…")
        log_bg.run(_log_worker, _after_log, lambda e: _after_log({"error": f"日志读取失败：{e}"}))

    def _toggle_log(checked: bool) -> None:
        log_body.setVisible(bool(checked))
        log_header.setText(("▾  " if checked else "▸  ") + "运行日志（默认收起）")
        if checked and not log_state["lines"]:
            _load_log()

    def _copy_log() -> None:
        text = _visible_log_text()
        if not text:
            _set_status("日志为空，没有可复制的内容")
            return
        QApplication.clipboard().setText(text)
        _set_status("已复制当前显示的日志内容")

    def _open_log_dir() -> None:
        p = Path(str(log_state["dir"] or ""))
        if not p.is_dir():
            QMessageBox.information(panel, "提示", "日志目录还不存在，启动一次 ComfyUI 后会自动生成。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))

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
        path_edit.setText(str(d["comfyui_root"]))
        bundle_info.setText(f"已接管：{d['comfyui_root']}　仅修改路径配置，重启 ComfyUI 后生效；可点「切回上一套」恢复。")
        _sync_back_btn()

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
        path_edit.setText(str(d["comfyui_root"]))
        bundle_info.setText(f"已切回上一套：{d['comfyui_root']}　重启 ComfyUI 后生效。")

    def _open_wizard() -> None:
        try:
            from core.wizard import show_wizard
            show_wizard(app, force=True)
        except Exception as e:  # noqa: BLE001
            _set_status(f"体检向导打开失败：{e}")

    # ---------- 新增信号连接 ----------
    log_header.toggled.connect(_toggle_log)
    log_filter.textChanged.connect(lambda _text: _render_log())
    log_refresh.clicked.connect(_load_log)
    log_copy.clicked.connect(_copy_log)
    log_open.clicked.connect(_open_log_dir)
    bundle_header.toggled.connect(_toggle_bundle)
    bundle_choose.clicked.connect(_choose_bundle)
    bundle_take.clicked.connect(_takeover)
    bundle_back.clicked.connect(_switch_back)
    wizard_btn.clicked.connect(_open_wizard)
    bundle_take.setEnabled(False)
    _sync_back_btn()
