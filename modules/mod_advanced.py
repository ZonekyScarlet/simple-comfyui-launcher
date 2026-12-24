"""高级设置：启动预设、显卡/预览/端口、整合包路径、显存与精度（折叠）、更新检查。"""
from __future__ import annotations

import os
import tempfile
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractSpinBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSpinBox,
    QVBoxLayout, QWidget,
)

from core import config as config_mod
from core import runtime
from core.ui import card as _card, h2 as _h2, muted as _muted, row_label as _row_label
from version import __version__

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
    grid.addWidget(_muted("默认 8188，修改后下次启动生效。"), 5, 0, 1, 2)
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
    ver_lbl = QLabel(f"当前版本 V{__version__}")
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
            d["comfyui_root"] = os.path.normpath(chosen)
            path_edit.setText(str(d["comfyui_root"]))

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

    threading.Thread(target=_detect_torch_env, daemon=True).start()
