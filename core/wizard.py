"""首次使用体检向导：三步（硬件 / 目录与镜像 / 显卡预设），供集成层在启动时调用。

对外只暴露 show_wizard(app, parent=None, force=False) -> bool。
所有耗时检测通过 core.bg.Bg 在后台线程执行，界面只显示进度与结果。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core import branding, hardware, runtime
from core import config as config_mod
from core.bg import Bg

_STEPS = (
    "第 1 步：硬件与 VC++ 运行库",
    "第 2 步：整合包目录、磁盘与镜像",
    "第 3 步：显卡与 PyTorch 环境推荐",
)
_STEP1_KEYS = frozenset({"gpu_vram", "memory", "vcpp", "python"})
_STEP2_KEYS = frozenset({"install_dir", "disk_free", "mirrors"})
_MARK = {"ok": "✓", "warn": "!", "error": "×"}


class _WizardDialog(QDialog):
    def __init__(self, app, parent: QWidget | None = None):
        super().__init__(parent)
        self.app = app
        self.cfg = app.config
        if not isinstance(self.cfg.get("defaults"), dict):
            self.cfg["defaults"] = {}
        self.d = self.cfg["defaults"]
        self.pal = branding.palette_for(branding.theme_key(self.cfg))
        self.items: list[dict] = []
        self.match: dict = {}
        self.completed = False
        self.applied = False
        self.checked = False
        self.matching = False
        self.bg = Bg(self)
        self._root_touched = False

        self.setWindowTitle("首次使用体检")
        self.setWindowModality(Qt.ApplicationModal)
        self.resize(720, 540)
        self.setMinimumSize(620, 460)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 18)
        outer.setSpacing(12)

        self.title = QLabel(_STEPS[0])
        self.title.setObjectName("H2")
        outer.addWidget(self.title)
        self.sub = QLabel("体检只读取本机信息，不会安装、移动或删除任何文件。")
        self.sub.setObjectName("PageSub")
        self.sub.setWordWrap(True)
        outer.addWidget(self.sub)

        self.stack = QStackedWidget()
        self.views: list[QPlainTextEdit] = []
        self.root_edit = QLineEdit(str(self.d.get("comfyui_root", "") or ""))
        self.root_edit.setClearButtonEnabled(True)
        self.root_edit.setPlaceholderText("输入或选择整合包路径")
        self.root_btn = QPushButton("选择目录…")
        self.root_btn.setCursor(Qt.PointingHandCursor)
        self.root_edit.editingFinished.connect(lambda: self._sync_root(self.root_edit.text()))
        self.root_btn.clicked.connect(self._choose_root)
        for i in range(3):
            page = QWidget()
            pl = QVBoxLayout(page)
            pl.setContentsMargins(0, 0, 0, 0)
            pl.setSpacing(8)
            if i == 1:
                root_row = QHBoxLayout()
                root_row.setSpacing(8)
                root_lbl = QLabel("整合包路径")
                root_lbl.setObjectName("Muted")
                root_row.addWidget(root_lbl)
                root_row.addWidget(self.root_edit, 1)
                root_row.addWidget(self.root_btn)
                pl.addLayout(root_row)
            view = self._make_view()
            self.views.append(view)
            pl.addWidget(view, 1)
            self.stack.addWidget(page)
        outer.addWidget(self.stack, 1)

        self.progress = QLabel("正在准备体检…")
        self.progress.setObjectName("Muted")
        self.progress.setWordWrap(True)
        outer.addWidget(self.progress)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.cancel_btn = QPushButton("稍后再说")
        self.prev_btn = QPushButton("上一步")
        self.next_btn = QPushButton("下一步")
        self.next_btn.setObjectName("CompactPrimary")
        self.apply_btn = QPushButton("一键应用推荐预设")
        self.finish_btn = QPushButton("完成体检")
        self.finish_btn.setObjectName("CompactPrimary")
        # 主按钮槽固定：第 1/2 步是「下一步」，第 3 步是「完成体检」，同宽同高不跳位。
        # 「上一步」第 1 步以禁用态常驻占位，避免它出现时把「下一步」挤走。
        self.next_btn.setFixedWidth(112)
        self.finish_btn.setFixedWidth(112)
        for b in (self.cancel_btn, self.prev_btn, self.next_btn, self.apply_btn, self.finish_btn):
            b.setCursor(Qt.PointingHandCursor)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.prev_btn)
        row.addWidget(self.next_btn)
        row.addWidget(self.finish_btn)
        row.addWidget(self.apply_btn)
        row.addStretch(1)
        outer.addLayout(row)

        self.cancel_btn.clicked.connect(self.reject)
        self.prev_btn.clicked.connect(self._on_prev)
        self.next_btn.clicked.connect(self._on_next)
        self.apply_btn.clicked.connect(self._on_apply)
        self.finish_btn.clicked.connect(self._on_finish)
        self._update_buttons()
        self._start_check()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        branding.apply_titlebar(self, self.cfg)

    def _make_view(self) -> QPlainTextEdit:
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.NoWrap)
        return view

    # ---------- 整合包路径 ----------
    def _sync_root(self, raw: str) -> None:
        cleaned = str(raw or "").strip().strip('"').strip("'")
        if cleaned and os.path.isdir(cleaned):
            cleaned = runtime.resolve_bundle_root(cleaned, str(self.d.get("python_exe", "") or ""))
        cleaned = os.path.normpath(cleaned) if cleaned else ""
        if not self._root_touched and cleaned == str(self.d.get("comfyui_root", "") or ""):
            return
        self._root_touched = True
        self.d["comfyui_root"] = cleaned
        self.root_edit.setText(cleaned)
        try:
            config_mod.save_config(self.cfg)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", f"整合包路径写入配置失败：{e}")
            return
        notify = getattr(self.app, "notify_root_changed", None)
        if callable(notify):
            notify()
        if self.checked:
            self._refresh_check()

    def _choose_root(self) -> None:
        cur = str(self.d.get("comfyui_root", "") or "")
        chosen = QFileDialog.getExistingDirectory(self, "选择 ComfyUI 整合包目录", cur if os.path.isdir(cur) else "")
        if chosen:
            self._sync_root(chosen)

    def _refresh_check(self) -> None:
        self.checked = False
        self._update_buttons()
        self._start_check()

    # ---------- 后台任务 ----------
    def _detect_and_check(self) -> dict:
        cur = str(self.d.get("comfyui_root") or "").strip()
        py_rel = str(self.d.get("python_exe") or "")
        detected_root = ""
        # 用户手动改过路径（尤其清空）时不再自动探测写回
        if not self._root_touched:
            try:
                detected = config_mod.auto_detect_bundle_root(
                    cur, py_rel,
                    exe_dir=(Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None),
                    scan_drives=True,
                )
                if detected and config_mod._is_valid_bundle(Path(detected), py_rel)[0]:
                    detected_root = detected
                    self.d["comfyui_root"] = detected
            except Exception:  # noqa: BLE001
                detected_root = ""
        return {"items": hardware.system_check(self.cfg), "detected_root": detected_root}

    def _start_check(self) -> None:
        self.progress.setText("正在体检（后台进行，可能需要几秒）…")
        self.bg.run(
            self._detect_and_check,
            self._on_check_done,
            self._on_check_error,
        )
        self.matching = True
        self.bg.run(
            lambda: hardware.match_preset(self.cfg),
            self._on_match_done,
            self._on_match_error,
        )

    def _on_check_done(self, data) -> None:
        data = data if isinstance(data, dict) else {}
        detected = str(data.get("detected_root") or "")
        if detected:
            self.d["comfyui_root"] = detected
            self.root_edit.setText(detected)
            try:
                config_mod.save_config(self.cfg)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "保存失败", f"整合包路径写入配置失败：{e}")
            notify = getattr(self.app, "notify_root_changed", None)
            if callable(notify):
                notify()
        items = data.get("items")
        self.items = list(items) if isinstance(items, list) else []
        self.checked = True
        self._render_items()
        bad = sum(1 for it in self.items if it.get("level") in ("warn", "error"))
        self.progress.setText(f"体检完成：共 {len(self.items)} 项，其中 {bad} 项需要留意。可点「下一步」继续。")
        self._update_buttons()

    def _on_check_error(self, err: str) -> None:
        self.checked = True
        self.items = []
        self.views[0].setPlainText("体检未完成，可稍后在高级设置里重新打开。")
        self.views[1].setPlainText("体检未完成，可稍后在高级设置里重新打开。")
        self.progress.setText(f"体检失败：{err}。不影响继续使用。")
        self._update_buttons()

    def _on_match_done(self, data) -> None:
        self.match = dict(data) if isinstance(data, dict) else {}
        self.matching = False
        self._render_match()
        self._update_buttons()

    def _on_match_error(self, err: str) -> None:
        self.matching = False
        self.match = {}
        self.views[2].setPlainText("显卡推荐匹配失败，可稍后重新运行体检。\n" + str(err))
        self._update_buttons()

    # ---------- 展示 ----------
    def _render_items(self) -> None:
        step1 = [it for it in self.items if str(it.get("key", "")) in _STEP1_KEYS]
        step2 = [it for it in self.items if str(it.get("key", "")) in _STEP2_KEYS or str(it.get("key", "")).startswith("mirror_")]
        self.views[0].setPlainText(self._format(step1, "硬件与运行库"))
        self.views[1].setPlainText(self._format(step2, "目录、磁盘与镜像"))

    @staticmethod
    def _format(items: list[dict], title: str) -> str:
        if not items:
            return f"{title}：暂无可显示的项目。"
        lines = [f"{title}（共 {len(items)} 项）", ""]
        for it in items:
            mark = _MARK.get(str(it.get("level") or ""), "-")
            lines.append(f"  {mark}  {it.get('message', '')}")
            detail = str(it.get("detail") or "")
            if detail:
                lines.append(f"        {detail}")
        return "\n".join(lines)

    def _render_match(self) -> None:
        m = self.match
        if not m:
            self.views[2].setPlainText("正在按显卡型号匹配推荐预设…")
            return
        lines = [
            "按显卡型号与显存推荐的 PyTorch 预设",
            "",
            f"  显卡：{m.get('gpu') or '未识别'}",
            f"  推荐：{m.get('name', '')}",
            f"  Torch {m.get('torch', '')} / CUDA {m.get('cuda', '')} / xformers {m.get('xformers') or '无配套'}",
            "",
            f"  理由：{m.get('reason', '')}",
            "",
            ("  当前环境已匹配，无需重装。" if m.get("no_reinstall") else "  点「一键应用推荐预设」写入配置，重启 ComfyUI 后生效。"),
        ]
        self.views[2].setPlainText("\n".join(lines))

    def _update_buttons(self) -> None:
        idx = self.stack.currentIndex()
        self.title.setText(_STEPS[idx])
        self.prev_btn.setEnabled(idx > 0)
        self.next_btn.setVisible(idx < 2)
        self.next_btn.setEnabled(self.checked)
        self.apply_btn.setVisible(idx == 2)
        self.apply_btn.setEnabled(idx == 2 and bool(self.match) and not self.matching)
        self.finish_btn.setVisible(idx == 2)
        self.finish_btn.setEnabled(self.checked)

    def _goto(self, idx: int) -> None:
        self.stack.setCurrentIndex(max(0, min(2, idx)))
        self._update_buttons()

    def _on_prev(self) -> None:
        self._goto(self.stack.currentIndex() - 1)

    def _on_next(self) -> None:
        self._goto(self.stack.currentIndex() + 1)

    # ---------- 应用与完成 ----------
    def _on_apply(self) -> None:
        m = self.match
        if not m.get("torch") or not m.get("cuda"):
            QMessageBox.information(self, "提示", "推荐结果尚未就绪，请稍等片刻再试。")
            return
        self.d["torch_preset"] = {
            "key": str(m.get("key") or ""),
            "name": str(m.get("name") or ""),
            "torch": str(m.get("torch") or ""),
            "cuda": str(m.get("cuda") or ""),
            "xformers": str(m.get("xformers") or ""),
        }
        # 平铺一份，便于集成层与其它页面直接读 defaults
        self.d["torch_version"] = str(m.get("torch") or "")
        self.d["cuda_version"] = str(m.get("cuda") or "")
        self.d["xformers_version"] = str(m.get("xformers") or "")
        try:
            config_mod.save_config(self.cfg)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", f"推荐预设写入配置失败：{e}")
            return
        self.applied = True
        self.progress.setText("已写入推荐预设，重启 ComfyUI 后生效。")
        QMessageBox.information(
            self, "已应用",
            f"已写入推荐预设：{m.get('name', '')}。\n\n此处只记录推荐组合，不会自动下载安装；重启 ComfyUI 后生效。",
        )

    def _on_finish(self) -> None:
        self.d["comfyui_root"] = str(self.root_edit.text() or "").strip().strip('"').strip("'")
        wiz = self.d.get("wizard")
        if not isinstance(wiz, dict):
            wiz = {}
            self.d["wizard"] = wiz
        wiz["done"] = True
        try:
            config_mod.save_config(self.cfg)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", f"体检完成状态保存失败：{e}")
            return
        self.completed = True
        self.accept()


def show_wizard(app, parent=None, force: bool = False) -> bool:
    """显示三步体检向导；已完成且 force=False 时直接返回 True。

    返回是否完成体检（关闭 / 「稍后再说」返回 False）。集成层应在 QApplication
    与 MainWindow 就绪、窗口显示之后调用，且 config.json 中 defaults.wizard.done 为 false。
    """
    cfg = getattr(app, "config", None)
    if not isinstance(cfg, dict):
        return False
    if not isinstance(cfg.get("defaults"), dict):
        cfg["defaults"] = {}
    d = cfg["defaults"]
    wiz = d.get("wizard")
    if not isinstance(wiz, dict):
        wiz = {}
        d["wizard"] = wiz
    if not force and bool(wiz.get("done", False)):
        return True
    host = parent if isinstance(parent, QWidget) else (app if isinstance(app, QWidget) else None)
    dlg = _WizardDialog(app, host)
    dlg.exec()
    return bool(dlg.completed)
