"""版本切换：内核 / 前端 / PyTorch 环境 / 加速组件 四标签页。

内核页保留全部原有能力：稳定版/开发版标签、刷新/检查更新/拉取最新、分支切换、
回到最新、返回切换前、按选中提交切换。
前端页：列出 comfyui-frontend-package 可用版本并切换、回到内核配套版本。
PyTorch 环境页：按预设组合展示 Torch/CUDA/配套 xformers，检测当前环境，
支持安装/修复所选环境、同时安装 xformers、强制重装与强行终止。
加速组件页：预编译轮子自动匹配、常用加速组件安装与一键启用启动参数。
所有耗时操作在后台线程执行，不跨线程操作控件；失败只给中文友好提示。
"""
from __future__ import annotations

import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import branding, gitops, runtime, snapshots, ui
from core.bg import Bg as _Bg
from modules import mod_accel

TITLE = "版本切换"
ORDER = 4

_TAG_LIMIT = 60
_COMMIT_LIMIT = 200
_PAGE_SIZE = 50
_FE_PAGE_SIZE = 50
_HEADERS = ["提交哈希", "日期", "作者", "提交信息"]
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# PyTorch 环境预设组合：与常见官方 wheel 对应（Torch 版本 / CUDA / 配套 xformers）
_TORCH_ROWS = [
    ("2.9.1", "13.0", ""),
    ("2.9.1", "12.8", ""),
    ("2.7.0", "12.8", "0.0.30"),
    ("2.7.0", "12.6", "0.0.30"),
    ("2.6.0", "12.6", "0.0.29.post3"),
    ("2.6.0", "12.4", "0.0.29.post3"),
    ("2.5.1", "12.4", "0.0.28.post3"),
]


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


def _snapshot_guard(cfg: dict, reason: str, work) -> dict:
    """更新动作发生前自动留快照（与原动作在同一后台线程串行执行）。

    快照失败只打印告警，绝不阻断原有的切换 / 拉取操作。
    """
    try:
        snapshots.create_snapshot(cfg, reason)
    except Exception as e:  # noqa: BLE001
        print(f"[快照] 自动快照失败（不阻断操作）：{e}", file=sys.stderr)
    return work()


# ---- 前端（comfyui-frontend-package） ----

def _py_run(py: Path, code: str, timeout: int = 25) -> tuple[int, str]:
    try:
        r = subprocess.run(
            [str(py), "-c", code], capture_output=True, text=True, timeout=timeout,
            creationflags=_CREATE_NO_WINDOW, encoding="utf-8", errors="replace",
        )
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def _ver_key(v: str) -> tuple:
    parts = []
    for seg in str(v).split("."):
        m = re.match(r"^(\d+)(.*)$", seg)
        if m:
            parts.append((0, int(m.group(1)), m.group(2)))
        else:
            parts.append((1, 0, seg))
    return tuple(parts)


def _frontend_state(cfg: dict) -> dict:
    """读取当前前端包版本与内核 requirements 里要求的配套版本。"""
    root = Path(str((cfg.get("defaults") or {}).get("comfyui_root", "") or ""))
    required = ""
    try:
        req = (root / "ComfyUI" / "requirements.txt").read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"(?im)^\s*comfyui[-_]frontend[-_]package\s*==\s*([0-9A-Za-z.\-]+)", req)
        if m:
            required = m.group(1)
    except OSError:
        pass
    installed = ""
    py = runtime.comfy_python(cfg)
    if py.exists():
        code = (
            "import importlib.metadata as m\n"
            "try:\n"
            "    print('|FE|' + m.version('comfyui-frontend-package'))\n"
            "except Exception:\n"
            "    print('|FE|')\n"
        )
        _rc, out = _py_run(py, code, timeout=25)
        for line in out.splitlines():
            s = line.strip()
            if s.startswith("|FE|"):
                installed = s[4:].strip()
                break
    return {"installed": installed, "required": required}


def _frontend_versions(cfg: dict) -> dict:
    """通过整合包自带 pip 查询 comfyui-frontend-package 的可用版本（走 pip 配置源）。"""
    py = runtime.comfy_python(cfg)
    if not py.exists():
        return {"ok": False, "error": "找不到整合包 Python 环境，无法读取前端版本列表", "versions": []}
    try:
        r = subprocess.run(
            [str(py), "-m", "pip", "index", "versions", "comfyui-frontend-package",
             "--disable-pip-version-check"],
            capture_output=True, text=True, timeout=45,
            creationflags=_CREATE_NO_WINDOW, encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "获取前端版本列表超时，请检查网络后重试", "versions": []}
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "获取前端版本列表失败，请检查网络后重试", "versions": []}
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    versions: list[str] = []
    m = re.search(r"Available versions:\s*(.+)", out)
    if m:
        versions = [x.strip() for x in m.group(1).split(",") if x.strip()]
    if not versions:
        return {"ok": False, "error": "获取前端版本列表失败，请检查网络后重试", "versions": []}
    versions = sorted(set(versions), key=_ver_key, reverse=True)
    return {"ok": True, "error": "", "versions": versions}


def _run_stream(args: list[str], holder: dict) -> dict:
    """流式运行 pip 命令；holder 记录子进程与最新输出行，供主线程展示与终止。"""
    holder["killed"] = False
    holder["msg"] = "正在准备…"
    try:
        p = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=_CREATE_NO_WINDOW,
        )
    except Exception as e:  # noqa: BLE001
        return {"rc": 1, "out": str(e), "killed": False}
    holder["proc"] = p
    lines: list[str] = []
    rc = 1
    try:
        if p.stdout is not None:
            for line in p.stdout:
                s = line.strip()
                if s:
                    lines.append(s)
                    if len(lines) > 400:
                        lines = lines[-400:]
                    holder["msg"] = s[-120:]
        rc = p.wait()
    except Exception:  # noqa: BLE001
        rc = 1
    finally:
        holder["proc"] = None
    return {"rc": rc, "out": "\n".join(lines[-40:]), "killed": bool(holder.get("killed"))}


def _kill_proc(p) -> None:
    """终止 pip 子进程及其进程树（Windows 用 taskkill /T）。"""
    if p is None:
        return
    try:
        if p.poll() is None:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(p.pid)],
                    capture_output=True, creationflags=_CREATE_NO_WINDOW, timeout=15,
                )
            else:  # pragma: no cover
                p.kill()
    except Exception:  # noqa: BLE001
        pass


def _frontend_install(cfg: dict, version: str, holder: dict) -> dict:
    py = runtime.comfy_python(cfg)
    mirror = str((cfg.get("defaults") or {}).get("mirrors", {}).get("pypi", "") or "").strip()
    base = [str(py), "-m", "pip", "install", "--disable-pip-version-check",
            "--no-deps", f"comfyui-frontend-package=={version}"]
    res = {"rc": 1, "out": "", "killed": False}
    if mirror:
        res = _run_stream(base + ["-i", mirror], holder)
    if res.get("rc") != 0 and not res.get("killed"):
        # 镜像源失败时退回 pip 默认源再试一次
        res = _run_stream(list(base), holder)
    return res


# ---- PyTorch 环境 ----

def _detect_env(cfg: dict) -> dict:
    """检测当前 torch / CUDA / xformers 版本。"""
    r = runtime.detect_torch(cfg)
    xver = ""
    py = runtime.comfy_python(cfg)
    if py.exists():
        code = (
            "import importlib.metadata as m\n"
            "try:\n"
            "    print('|X|' + m.version('xformers'))\n"
            "except Exception:\n"
            "    print('|X|')\n"
        )
        _rc, out = _py_run(py, code, timeout=25)
        for line in out.splitlines():
            s = line.strip()
            if s.startswith("|X|"):
                xver = s[3:].strip()
                break
    return {
        "torch_version": str(r.get("version") or ""),
        "cuda": str(r.get("cuda") or ""),
        "xformers": xver,
        "error": str(r.get("error") or ""),
    }


def _torch_install(cfg: dict, torch_ver: str, cuda: str, xver: str,
                   with_x: bool, force: bool, holder: dict) -> dict:
    py = runtime.comfy_python(cfg)
    mirror = str((cfg.get("defaults") or {}).get("mirrors", {}).get("pypi", "") or "").strip()
    cu = "cu" + cuda.replace(".", "")
    args = [str(py), "-m", "pip", "install", "--disable-pip-version-check",
            "--index-url", f"https://download.pytorch.org/whl/{cu}"]
    if mirror:
        args += ["--extra-index-url", mirror]
    args += [f"torch=={torch_ver}", "torchvision", "torchaudio"]
    if with_x and xver:
        args.append(f"xformers=={xver}")
    if force:
        args.append("--force-reinstall")
    return _run_stream(args, holder)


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
    bg = _Bg(panel)
    git_exe = gitops.find_git(cfg)

    def _primary_btn(text: str) -> QPushButton:
        b = QPushButton(text)
        b.setCursor(Qt.PointingHandCursor)
        b.setStyleSheet(
            f"background: {pal['primary']}; color: {pal['primary_text']};"
            " border: none; border-radius: 6px; padding: 7px 16px; font-size: 12px; font-weight: 600;"
        )
        return b

    # ---------- 顶部：标题 + 四标签 + 刷新列表（强行终止仅在 pip/回滚运行时出现） ----------
    top_row = QHBoxLayout()
    top_row.setSpacing(8)
    head = QLabel("版本切换")
    head.setObjectName("PageTitle")
    top_row.addWidget(head)
    top_row.addSpacing(12)
    tab_main_kernel = QPushButton("内核")
    tab_main_frontend = QPushButton("前端")
    tab_main_torch = QPushButton("PyTorch 环境")
    tab_main_accel = QPushButton("加速组件")
    for b in (tab_main_kernel, tab_main_frontend, tab_main_torch, tab_main_accel):
        b.setObjectName("TabButton")
        b.setCheckable(True)
        b.setCursor(Qt.PointingHandCursor)
        top_row.addWidget(b)
    tab_main_kernel.setChecked(True)
    top_row.addStretch(1)
    refresh_btn = QPushButton("刷新列表")
    refresh_btn.setCursor(Qt.PointingHandCursor)
    refresh_btn.setToolTip("刷新当前标签页的信息")
    snap_btn = QPushButton("快照")
    snap_btn.setCursor(Qt.PointingHandCursor)
    snap_btn.setToolTip("查看更新前自动保存的环境快照，可一键回滚")
    abort_btn = QPushButton("强行终止")
    abort_btn.setCursor(Qt.PointingHandCursor)
    abort_btn.setToolTip("终止正在进行的安装任务")
    abort_btn.setEnabled(False)
    abort_btn.setVisible(False)
    top_row.addWidget(snap_btn)
    top_row.addWidget(refresh_btn)
    top_row.addWidget(abort_btn)
    lay.addLayout(top_row)

    stack = QStackedWidget()
    lay.addWidget(stack, 1)

    # =====================================================================
    # 页一：内核（原有全部能力）
    # =====================================================================
    kernel_page = QWidget()
    k_lay = QVBoxLayout(kernel_page)
    k_lay.setContentsMargins(0, 0, 0, 0)
    k_lay.setSpacing(12)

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
    update_btn = _primary_btn("更 新")
    update_btn.setToolTip("把当前分支更新到远程最新（仅快进合并，不动模型和工作流）")
    switch_btn = _primary_btn("切换到所选提交")
    switch_btn.setToolTip("切换 ComfyUI 到提交历史中选中的版本")
    refresh_remote_btn = _primary_btn("刷新提交历史 (远端)")
    refresh_remote_btn.setToolTip("从远程仓库拉取最新的提交历史")
    for b in (update_btn, switch_btn, refresh_remote_btn):
        btn_row.addWidget(b)
    btn_row.addStretch(1)
    iv.addLayout(btn_row)
    k_lay.addWidget(info_card)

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
    refresh_btn_k = QPushButton("刷新")
    refresh_btn_k.setCursor(Qt.PointingHandCursor)
    fetch_btn = QPushButton("检查更新")
    fetch_btn.setCursor(Qt.PointingHandCursor)
    fetch_btn.setToolTip("从远程获取最新的分支与版本信息，不会改动本地文件")
    pull_btn = QPushButton("拉取最新")
    pull_btn.setCursor(Qt.PointingHandCursor)
    pull_btn.setToolTip("把当前分支更新到远程最新（仅快进合并，不会改动你的模型和工作流）")
    for b in (refresh_btn_k, fetch_btn, pull_btn):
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
    k_lay.addWidget(history_card, 1)
    stack.addWidget(kernel_page)

    # =====================================================================
    # 页二：前端（comfyui-frontend-package）
    # =====================================================================
    fe_page = QWidget()
    fe_lay = QVBoxLayout(fe_page)
    fe_lay.setContentsMargins(0, 0, 0, 0)
    fe_lay.setSpacing(12)

    fe_card = QFrame()
    fe_card.setObjectName("Card")
    fev = QVBoxLayout(fe_card)
    fev.setContentsMargins(18, 14, 18, 14)
    fev.setSpacing(10)
    fev.addWidget(ui.h2("ComfyUI 前端"))
    fe_info = ui.muted("检测中…")
    fev.addWidget(fe_info)

    fe_table = QTableWidget(0, 2)
    fe_table.setObjectName("VersionsTable")
    fe_table.setHorizontalHeaderLabels(["前端版本", "状态"])
    fe_table.verticalHeader().setVisible(False)
    fe_table.verticalHeader().setDefaultSectionSize(36)
    fe_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    fe_table.setSelectionBehavior(QAbstractItemView.SelectRows)
    fe_table.setSelectionMode(QAbstractItemView.SingleSelection)
    fe_table.setAlternatingRowColors(True)
    fe_table.setShowGrid(False)
    fe_table.setSortingEnabled(False)
    fe_table.setToolTip("选中一个前端版本后点「切换到所选版本」")
    fe_hh = fe_table.horizontalHeader()
    fe_hh.setHighlightSections(False)
    fe_hh.setSectionResizeMode(0, QHeaderView.Fixed)
    fe_hh.setSectionResizeMode(1, QHeaderView.Stretch)
    fe_table.setColumnWidth(0, 200)
    fev.addWidget(fe_table, 1)

    fe_page_row = QHBoxLayout()
    fe_page_row.setSpacing(8)
    fe_page_lbl = QLabel("第 1/1 页")
    fe_page_lbl.setObjectName("Muted")
    fe_prev_btn = QPushButton("上一页")
    fe_prev_btn.setCursor(Qt.PointingHandCursor)
    fe_next_btn = QPushButton("下一页")
    fe_next_btn.setCursor(Qt.PointingHandCursor)
    fe_page_row.addStretch(1)
    fe_page_row.addWidget(fe_prev_btn)
    fe_page_row.addWidget(fe_page_lbl)
    fe_page_row.addWidget(fe_next_btn)
    fev.addLayout(fe_page_row)

    fe_btn_row = QHBoxLayout()
    fe_btn_row.setSpacing(10)
    fe_switch_btn = _primary_btn("切换到所选版本")
    fe_switch_btn.setToolTip("把前端切换到列表中选中的版本（只影响前端界面文件）")
    fe_back_btn = QPushButton("回到配套版本")
    fe_back_btn.setCursor(Qt.PointingHandCursor)
    fe_back_btn.setToolTip("切回当前内核 requirements 指定的前端版本")
    fe_btn_row.addWidget(fe_switch_btn)
    fe_btn_row.addWidget(fe_back_btn)
    fe_btn_row.addStretch(1)
    fev.addLayout(fe_btn_row)

    fe_msg = QLabel("就绪")
    fe_msg.setObjectName("Muted")
    fev.addWidget(fe_msg)
    fe_lay.addWidget(fe_card, 1)
    stack.addWidget(fe_page)

    # =====================================================================
    # 页三：PyTorch 环境
    # =====================================================================
    to_page = QWidget()
    to_lay = QVBoxLayout(to_page)
    to_lay.setContentsMargins(0, 0, 0, 0)
    to_lay.setSpacing(12)

    to_card = QFrame()
    to_card.setObjectName("Card")
    tov = QVBoxLayout(to_card)
    tov.setContentsMargins(18, 14, 18, 14)
    tov.setSpacing(10)
    tov.addWidget(ui.h2("PyTorch 环境"))
    to_info = ui.muted("检测中…")
    tov.addWidget(to_info)

    to_table = QTableWidget(0, 4)
    to_table.setObjectName("VersionsTable")
    to_table.setHorizontalHeaderLabels(["Torch 版本", "CUDA", "配套 xformers", "更新日期"])
    to_table.verticalHeader().setVisible(False)
    to_table.verticalHeader().setDefaultSectionSize(36)
    to_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    to_table.setSelectionBehavior(QAbstractItemView.SelectRows)
    to_table.setSelectionMode(QAbstractItemView.SingleSelection)
    to_table.setAlternatingRowColors(True)
    to_table.setShowGrid(False)
    to_table.setSortingEnabled(False)
    to_table.setToolTip("选中一个环境后点「安装/修复所选环境」")
    to_hh = to_table.horizontalHeader()
    to_hh.setHighlightSections(False)
    to_hh.setSectionResizeMode(0, QHeaderView.Fixed)
    to_hh.setSectionResizeMode(1, QHeaderView.Fixed)
    to_hh.setSectionResizeMode(2, QHeaderView.Fixed)
    to_hh.setSectionResizeMode(3, QHeaderView.Stretch)
    to_table.setColumnWidth(0, 160)
    to_table.setColumnWidth(1, 160)
    to_table.setColumnWidth(2, 180)
    tov.addWidget(to_table, 1)

    to_btn_row = QHBoxLayout()
    to_btn_row.setSpacing(10)
    to_install_btn = _primary_btn("安装/修复所选环境")
    to_install_btn.setToolTip("通过 pip 安装所选 Torch/CUDA 组合（需要联网，耗时较长）")
    to_x_btn = QPushButton("同时安装 xformers：关")
    to_x_btn.setCursor(Qt.PointingHandCursor)
    to_force_btn = QPushButton("强制重装：关")
    to_force_btn.setCursor(Qt.PointingHandCursor)
    to_btn_row.addWidget(to_install_btn)
    to_btn_row.addWidget(to_x_btn)
    to_btn_row.addWidget(to_force_btn)
    to_btn_row.addStretch(1)
    tov.addLayout(to_btn_row)

    to_msg = QLabel("就绪")
    to_msg.setObjectName("Muted")
    tov.addWidget(to_msg)
    to_lay.addWidget(to_card, 1)
    stack.addWidget(to_page)

    # =====================================================================
    # 页四：加速组件（复用原独立页实现，嵌入版本切换的第四标签）
    # =====================================================================
    accel_page = QWidget()
    accel_lay = QVBoxLayout(accel_page)
    accel_lay.setContentsMargins(0, 0, 0, 0)
    accel_lay.setSpacing(14)
    mod_accel.register(app, accel_page)
    stack.addWidget(accel_page)

    # =====================================================================
    # 状态
    # =====================================================================
    st: dict = {
        "busy": False, "is_repo": False, "git_ok": False,
        "tab": "kernel", "tab_k": "stable", "page": 1, "selected": None,
        "branch": "", "head": {}, "tags": [], "history": [],
        "branches": [], "remote": "", "upstream": None,
        "prev": "", "last_branch": "",
    }
    fe: dict = {
        "busy": False, "loaded": False, "versions": [],
        "installed": "", "required": "", "page": 1, "selected": None,
    }
    to: dict = {
        "busy": False, "loaded": False, "selected": None,
        "torch_version": "", "cuda": "", "xformers": "", "checked_at": "",
        "with_x": False, "force": False,
    }
    pip: dict = {"busy": False, "kind": "", "target": "", "proc": None,
                 "msg": "", "killed": False}
    snap: dict = {"busy": False, "cancel": False, "msgs": [], "idx": 0}

    mono = QFont("Consolas")
    mono.setPointSize(9)

    # ---------- 小工具 ----------
    def _set_status(text: str) -> None:
        status_lbl.setText(text)

    def _restart_suffix() -> str:
        return ui.restart_suffix(app, port)

    # ---------- 内核：表格渲染 ----------
    def _current_items() -> list[dict]:
        return st["tags"] if st["tab_k"] == "stable" else st["history"]

    def _total_pages() -> int:
        return max(1, (len(_current_items()) + _PAGE_SIZE - 1) // _PAGE_SIZE)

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
            if st["tab_k"] == "stable":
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
                f"显示最近 {len(st['tags'])} 个稳定版标签" if st["tab_k"] == "stable"
                else f"显示最近 {len(st['history'])} 条提交"
            )
        else:
            tab_hint.setText("")

    # ---------- 前端：表格渲染 ----------
    def _fe_total_pages() -> int:
        return max(1, (len(fe["versions"]) + _FE_PAGE_SIZE - 1) // _FE_PAGE_SIZE)

    def _fe_render() -> None:
        versions = list(fe["versions"])
        fe["page"] = min(max(1, fe["page"]), _fe_total_pages())
        start = (fe["page"] - 1) * _FE_PAGE_SIZE
        visible = versions[start:start + _FE_PAGE_SIZE]
        fe_table.blockSignals(True)
        fe_table.setRowCount(len(visible))
        for r, ver in enumerate(visible):
            c0 = QTableWidgetItem(ver)
            c0.setFont(mono)
            c0.setData(Qt.UserRole, ver)
            c0.setFlags(c0.flags() & ~Qt.ItemIsEditable)
            tags: list[str] = []
            if fe["installed"] and ver == fe["installed"]:
                tags.append("当前使用")
            if fe["required"] and ver == fe["required"]:
                tags.append("内核配套")
            if not tags:
                tags.append("可切换")
            c1 = QTableWidgetItem(" · ".join(tags))
            c1.setFlags(c1.flags() & ~Qt.ItemIsEditable)
            if fe["installed"] and ver == fe["installed"]:
                f = c1.font()
                f.setBold(True)
                c1.setFont(f)
                c1.setForeground(QColor(pal["primary"]))
            fe_table.setItem(r, 0, c0)
            fe_table.setItem(r, 1, c1)
        fe_table.blockSignals(False)
        if fe["selected"] is not None and fe["selected"] < fe_table.rowCount():
            fe_table.selectRow(fe["selected"])
        else:
            fe["selected"] = None
        fe_page_lbl.setText(f"第 {fe['page']}/{_fe_total_pages()} 页")
        fe_info.setText(
            f"当前前端：{fe['installed'] or '未安装'}　|　内核配套版本：{fe['required'] or '未知'}"
        )

    # ---------- PyTorch：表格渲染 ----------
    def _to_render() -> None:
        cur_full = to["torch_version"] or ""
        cur_base = cur_full.split("+")[0]
        cur_cuda = to["cuda"] or ""
        to_table.blockSignals(True)
        to_table.setRowCount(len(_TORCH_ROWS))
        match_row = -1
        for i, (tv, cv, xv) in enumerate(_TORCH_ROWS):
            is_cur = bool(cur_base) and cur_base == tv and (not cur_cuda or cur_cuda == cv)
            if is_cur and match_row < 0:
                match_row = i
            c0 = QTableWidgetItem(tv + ("  ✓" if is_cur else ""))
            c0.setFlags(c0.flags() & ~Qt.ItemIsEditable)
            c1 = QTableWidgetItem(cv)
            c1.setFlags(c1.flags() & ~Qt.ItemIsEditable)
            c2 = QTableWidgetItem(xv or "—")
            c2.setFlags(c2.flags() & ~Qt.ItemIsEditable)
            c3 = QTableWidgetItem("—")
            c3.setFlags(c3.flags() & ~Qt.ItemIsEditable)
            if is_cur:
                for c in (c0, c1, c2, c3):
                    f = c.font()
                    f.setBold(True)
                    c.setFont(f)
                    c.setForeground(QColor(pal["primary"]))
                c0.setToolTip("当前正在使用的环境")
            to_table.setItem(i, 0, c0)
            to_table.setItem(i, 1, c1)
            to_table.setItem(i, 2, c2)
            to_table.setItem(i, 3, c3)
        to_table.blockSignals(False)
        if to["selected"] is None and match_row >= 0:
            to["selected"] = match_row
        if to["selected"] is not None and 0 <= to["selected"] < to_table.rowCount():
            to_table.selectRow(to["selected"])
        else:
            to["selected"] = None
        if to["torch_version"]:
            info = f"当前 Torch：{to['torch_version']}（CUDA {to['cuda'] or '未知'}）　xformers：{to['xformers'] or '未安装'}"
        else:
            info = f"当前 Torch：未检测到（{to.get('error') or '环境异常'}）　xformers：{to['xformers'] or '未安装'}"
        if to["checked_at"]:
            info += f"　（上次检测 {to['checked_at']}）"
        to_info.setText(info)

    # ---------- 统一启用状态 ----------
    def _apply_enabled() -> None:
        k_busy = bool(st["busy"])
        pip_on = bool(pip["busy"])
        snap_on = bool(snap["busy"])
        blocked = k_busy or pip_on or snap_on
        ok = bool(st["is_repo"] and st["git_ok"]) and not blocked
        for b in (refresh_btn_k, tab_stable, tab_dev):
            b.setEnabled(not blocked)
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

        # 顶部控件（加速组件页自带启停控制，不阻塞本页标签切换）
        any_busy = blocked or bool(fe["busy"]) or bool(to["busy"])
        for b in (tab_main_kernel, tab_main_frontend, tab_main_torch, tab_main_accel, refresh_btn, snap_btn):
            b.setEnabled(not any_busy)
        abort_btn.setEnabled(pip_on or snap_on)
        abort_btn.setVisible(pip_on or snap_on)

        # 前端页
        fe_ok = (not blocked) and (not fe["busy"])
        fe_table.setEnabled(not blocked)
        fe_switch_btn.setEnabled(fe_ok and fe["selected"] is not None)
        fe_back_btn.setEnabled(fe_ok and bool(fe["required"]))
        fe_prev_btn.setEnabled(fe_ok and fe["page"] > 1)
        fe_next_btn.setEnabled(fe_ok and fe["page"] < _fe_total_pages())

        # PyTorch 页
        to_ok = (not blocked) and (not to["busy"])
        to_table.setEnabled(not pip_on)
        to_install_btn.setEnabled(to_ok and to["selected"] is not None)
        sel_row = _TORCH_ROWS[to["selected"]] if (to["selected"] is not None and 0 <= to["selected"] < len(_TORCH_ROWS)) else None
        has_x = bool(sel_row and sel_row[2])
        to_x_btn.setEnabled(to_ok and has_x)
        to_x_btn.setText(f"同时安装 xformers：{'开' if (to['with_x'] and has_x) else ('关' if has_x else '无配套')}")
        to_force_btn.setEnabled(to_ok)
        to_force_btn.setText(f"强制重装：{'开' if to['force'] else '关'}")

    # ---------- 内核：信息填充 ----------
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

    # ---------- 内核：读取信息（后台） ----------
    def _load_info(notice: str | None = None) -> None:
        if st["busy"] or pip["busy"]:
            return
        st["busy"] = True
        _set_status("正在读取版本信息…")
        _apply_enabled()
        bg.run(
            lambda: _fetch_info(comfy_dir, git_exe),
            lambda data: _apply_info(data, notice),
            lambda err: _apply_info({"is_repo": False, "reason": "读取版本信息失败，请稍后重试或请助手协助处理。"}, notice),
        )

    # ---------- 前端：读取信息与版本列表（后台） ----------
    def _load_frontend(fetch_list: bool = True) -> None:
        if fe["busy"] or pip["busy"]:
            return
        fe["busy"] = True
        fe_msg.setText("正在读取前端信息…")
        _apply_enabled()

        def _work() -> dict:
            info = _frontend_state(cfg)
            lst = None
            if fetch_list or not fe["versions"]:
                lst = _frontend_versions(cfg)
            return {"info": info, "list": lst}

        def _after(data: dict) -> None:
            fe["busy"] = False
            info = (data or {}).get("info") or {}
            fe["installed"] = str(info.get("installed") or "")
            fe["required"] = str(info.get("required") or "")
            lst = (data or {}).get("list")
            notice = "就绪"
            if isinstance(lst, dict):
                if lst.get("ok"):
                    fe["versions"] = list(lst.get("versions") or [])
                    fe["loaded"] = True
                    fe["page"] = 1
                    fe["selected"] = None
                    notice = f"已获取 {len(fe['versions'])} 个前端可用版本"
                else:
                    notice = str(lst.get("error") or "获取前端版本列表失败，请检查网络后重试")
            if fe["loaded"] and not fe["versions"]:
                fe["loaded"] = False
            fe_msg.setText(notice)
            _fe_render()
            _apply_enabled()

        bg.run(_work, _after, lambda err: _after({"info": {}, "list": {"ok": False, "error": "读取前端信息失败，请稍后重试"}}))

    # ---------- PyTorch：检测（后台） ----------
    def _load_env() -> None:
        if to["busy"] or pip["busy"]:
            return
        to["busy"] = True
        to_msg.setText("正在检测当前 PyTorch 环境…")
        _apply_enabled()

        def _after(data: dict) -> None:
            to["busy"] = False
            data = data or {}
            to["torch_version"] = str(data.get("torch_version") or "")
            to["cuda"] = str(data.get("cuda") or "")
            to["xformers"] = str(data.get("xformers") or "")
            to["error"] = str(data.get("error") or "")
            to["checked_at"] = datetime.now().strftime("%m-%d %H:%M")
            to["loaded"] = True
            to["selected"] = None
            to_msg.setText("环境检测完成" if to["torch_version"] else "未检测到 Torch 环境，可安装/修复所选环境")
            _to_render()
            _apply_enabled()

        bg.run(lambda: _detect_env(cfg), _after, lambda err: _after({"error": "检测失败"}))

    # ---------- 通用 pip 任务 ----------
    def _pip_msg_label() -> QLabel:
        return to_msg if pip["kind"] == "torch" else fe_msg

    def _start_pip(kind: str, label: str, target: str, worker) -> None:
        pip["busy"] = True
        pip["kind"] = kind
        pip["target"] = target
        pip["msg"] = "正在准备…"
        pip["killed"] = False
        pip["proc"] = None
        _pip_msg_label().setText(f"{label}…")
        _apply_enabled()
        bg.run(worker, lambda res: _after_pip(kind, res), lambda err: _after_pip(kind, {"rc": 1, "out": str(err)}))

    def _after_pip(kind: str, res: dict) -> None:
        res = res if isinstance(res, dict) else {"rc": 1, "out": ""}
        target = str(pip.get("target") or "")
        killed = bool(res.get("killed")) or bool(pip.get("killed"))
        pip["busy"] = False
        pip["proc"] = None
        pip["kind"] = ""
        ok = res.get("rc") == 0 and not killed
        if kind == "frontend":
            if ok:
                fe_msg.setText(f"已切换到前端 {target}，{_restart_suffix()}")
            elif killed:
                fe_msg.setText("已终止安装，当前前端版本保持不变")
            else:
                fe_msg.setText("切换失败，请检查网络后重试；若一直失败可请助手协助处理")
            _load_frontend(fetch_list=False)
        else:
            if ok:
                to_msg.setText(f"已安装 Torch {target}，{_restart_suffix()}")
            elif killed:
                to_msg.setText("已终止安装，当前环境可能未变化，可点「刷新列表」重新检测")
            else:
                to_msg.setText("安装失败，请检查网络后重试；若一直失败可请助手协助处理")
            _load_env()

    # ---------- 内核：切换（后台执行 checkout） ----------
    def _run_checkout(ref: str, ok_notice: str) -> None:
        if st["busy"] or pip["busy"] or not (st["is_repo"] and st["git_ok"]):
            return
        st["busy"] = True
        _set_status("正在切换版本，请稍候…")
        _apply_enabled()
        bg.run(
            lambda: _snapshot_guard(cfg, f"内核切换前保护（{ref[:12]}）",
                                    lambda: _do_checkout(comfy_dir, ref, git_exe)),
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
        if st["busy"] or pip["busy"] or not (st["is_repo"] and st["git_ok"]):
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

    # ---------- 前端：交互 ----------
    def _on_fe_select() -> None:
        row = fe_table.currentRow()
        fe["selected"] = row if row >= 0 else None
        _apply_enabled()

    def _on_fe_page(delta: int) -> None:
        if fe["busy"] or pip["busy"]:
            return
        fe["page"] = min(max(1, fe["page"] + delta), _fe_total_pages())
        fe["selected"] = None
        _fe_render()
        _apply_enabled()

    def _fe_install(version: str) -> None:
        if fe["busy"] or pip["busy"] or not version:
            return
        cur = fe["installed"]
        if version == cur:
            QMessageBox.information(panel, "提示", f"当前已经在前端版本 {version} 上，无需切换。")
            return
        ans = QMessageBox.question(
            panel, "切换前端版本",
            f"确定把 ComfyUI 前端切换到 {version} 吗？\n\n"
            f"当前版本：{cur or '未知'}\n"
            "切换前请先停止 ComfyUI；只影响前端界面文件，不动模型、工作流和内核。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        _start_pip("frontend", f"正在切换到前端 {version}", version,
                   lambda: _frontend_install(cfg, version, pip))

    def _on_fe_switch() -> None:
        if fe["selected"] is None or fe["selected"] >= fe_table.rowCount():
            QMessageBox.information(panel, "提示", "请先在列表中选择一个前端版本。")
            return
        c0 = fe_table.item(fe["selected"], 0)
        if c0 is None:
            return
        ver = str(c0.data(Qt.UserRole) or c0.text() or "").strip()
        _fe_install(ver)

    def _on_fe_back_required() -> None:
        req = str(fe["required"] or "").strip()
        if not req:
            QMessageBox.information(panel, "提示", "未能从内核 requirements 中读取配套前端版本。")
            return
        _fe_install(req)

    # ---------- PyTorch：交互 ----------
    def _on_to_select() -> None:
        row = to_table.currentRow()
        to["selected"] = row if row >= 0 else None
        _apply_enabled()

    def _on_to_x_toggle() -> None:
        if to["busy"] or pip["busy"]:
            return
        to["with_x"] = not bool(to["with_x"])
        _apply_enabled()

    def _on_to_force_toggle() -> None:
        if to["busy"] or pip["busy"]:
            return
        to["force"] = not bool(to["force"])
        _apply_enabled()

    def _on_to_install() -> None:
        if to["busy"] or pip["busy"]:
            return
        if to["selected"] is None or not (0 <= to["selected"] < len(_TORCH_ROWS)):
            QMessageBox.information(panel, "提示", "请先在列表中选择一个 PyTorch 环境。")
            return
        tv, cv, xv = _TORCH_ROWS[to["selected"]]
        with_x = bool(to["with_x"]) and bool(xv)
        force = bool(to["force"])
        extra = []
        if with_x:
            extra.append(f"同时安装 xformers {xv}")
        else:
            extra.append("不同时安装 xformers")
        if force:
            extra.append("强制重装已安装的包")
        ans = QMessageBox.question(
            panel, "安装 PyTorch 环境",
            f"确定为整合包安装以下环境吗？\n\nTorch {tv} / CUDA {cv}（{('，'.join(extra))}）\n\n"
            "将联网从 PyTorch 官方源下载并安装，体积约 2-3 GB，视网速需要几分钟。\n"
            "安装前请先停止 ComfyUI；安装过程中可在页面右上角点「强行终止」。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        target = f"{tv} / CUDA {cv}"
        _start_pip("torch", f"正在安装 Torch {tv} / CUDA {cv}", target,
                   lambda: _torch_install(cfg, tv, cv, xv, with_x, force, pip))

    # ---------- 标签切换与顶部按钮 ----------
    _TAB_INDEX = {"kernel": 0, "frontend": 1, "torch": 2, "accel": 3}

    def _sync_main_tabs(which: str) -> None:
        tab_main_kernel.setChecked(which == "kernel")
        tab_main_frontend.setChecked(which == "frontend")
        tab_main_torch.setChecked(which == "torch")
        tab_main_accel.setChecked(which == "accel")

    def _switch_main_tab(which: str) -> None:
        if st["busy"] or fe["busy"] or to["busy"] or pip["busy"]:
            _sync_main_tabs(st["tab"])
            return
        st["tab"] = which
        _sync_main_tabs(which)
        stack.setCurrentIndex(_TAB_INDEX[which])
        if which == "frontend" and not fe["loaded"] and not fe["busy"]:
            _load_frontend()
        elif which == "torch" and not to["loaded"] and not to["busy"]:
            _load_env()
        elif which == "accel":
            handler = getattr(accel_page, "_accel_page", None)
            if handler is not None and not handler.st.get("busy"):
                handler.refresh()

    def _on_refresh_top() -> None:
        if st["busy"] or fe["busy"] or to["busy"] or pip["busy"]:
            return
        cur = st["tab"]
        if cur == "kernel":
            _load_info(notice="已刷新版本信息")
        elif cur == "frontend":
            _load_frontend(fetch_list=True)
        elif cur == "accel":
            handler = getattr(accel_page, "_accel_page", None)
            if handler is not None:
                handler.refresh()
        else:
            _load_env()

    def _on_abort() -> None:
        if snap["busy"]:
            snap["cancel"] = True
            _set_status("正在终止回滚…")
        if not pip["busy"]:
            return
        pip["killed"] = True
        pip["msg"] = "正在终止…"
        _pip_msg_label().setText("正在终止安装…")
        _kill_proc(pip.get("proc"))

    # ---------- E2：快照列表与一键回滚 ----------
    def _open_snapshots() -> None:
        if snap["busy"]:
            return
        dlg = QDialog(panel)
        dlg.setWindowTitle("快照与回滚")
        dlg.resize(640, 420)
        dv = QVBoxLayout(dlg)
        dv.setContentsMargins(16, 14, 16, 14)
        dv.setSpacing(10)

        tip = QLabel("每次更新前会自动保存一份环境快照。选中一份后点「一键回滚」，可把内核与插件恢复到当时的版本。")
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        dv.addWidget(tip)

        snap_table = QTableWidget(0, 4)
        snap_table.setObjectName("VersionsTable")
        snap_table.setHorizontalHeaderLabels(["时间", "原因", "内核提交", "插件数"])
        snap_table.verticalHeader().setVisible(False)
        snap_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        snap_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        snap_table.setSelectionMode(QAbstractItemView.SingleSelection)
        snap_table.setAlternatingRowColors(True)
        snap_table.setShowGrid(False)
        sh = snap_table.horizontalHeader()
        sh.setHighlightSections(False)
        sh.setSectionResizeMode(0, QHeaderView.Fixed)
        sh.setSectionResizeMode(1, QHeaderView.Stretch)
        sh.setSectionResizeMode(2, QHeaderView.Fixed)
        sh.setSectionResizeMode(3, QHeaderView.Fixed)
        snap_table.setColumnWidth(0, 170)
        snap_table.setColumnWidth(2, 110)
        snap_table.setColumnWidth(3, 70)
        dv.addWidget(snap_table, 1)

        prog = QLabel("就绪")
        prog.setObjectName("Muted")
        prog.setWordWrap(True)
        dv.addWidget(prog)

        brow = QHBoxLayout()
        brow.setSpacing(8)
        restore_btn = QPushButton("一键回滚")
        restore_btn.setObjectName("PrimaryButton")
        kill_btn = QPushButton("强行终止")
        kill_btn.setObjectName("StopButton")
        kill_btn.setEnabled(False)
        close_btn = QPushButton("关闭")
        for b in (restore_btn, kill_btn, close_btn):
            b.setCursor(Qt.PointingHandCursor)
        brow.addWidget(restore_btn)
        brow.addWidget(kill_btn)
        brow.addStretch(1)
        brow.addWidget(close_btn)
        dv.addLayout(brow)

        msgs: list[str] = []
        snap["msgs"] = msgs
        snap["idx"] = 0

        def _alive() -> bool:
            try:
                return dlg.isVisible()
            except RuntimeError:
                return False

        def _fill(rows) -> None:
            if not _alive():
                return
            rows = rows if isinstance(rows, list) else []
            snap_table.blockSignals(True)
            snap_table.setRowCount(len(rows))
            for r, m in enumerate(rows):
                if not isinstance(m, dict):
                    continue
                vals = [
                    str(m.get("time") or "").replace("T", " ")[:19],
                    str(m.get("reason") or ""),
                    str(m.get("core_commit") or "-"),
                    str(m.get("plugins") or 0),
                ]
                for c, text in enumerate(vals):
                    cell = QTableWidgetItem(text)
                    cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
                    if c == 0:
                        cell.setData(Qt.UserRole, str(m.get("id") or ""))
                    snap_table.setItem(r, c, cell)
            snap_table.blockSignals(False)
            restore_btn.setEnabled(bool(rows) and not snap["busy"])
            if not rows:
                prog.setText("暂无快照，执行一次更新后会自动生成")

        def _cancel_restore() -> None:
            snap["cancel"] = True

        def _after_restore(res) -> None:
            snap["busy"] = False
            if _alive():
                restore_btn.setEnabled(snap_table.rowCount() > 0)
                kill_btn.setEnabled(False)
            _apply_enabled()
            if not isinstance(res, dict):
                res = {"errors": ["回滚失败"]}
            pl = res.get("plugins") or {}
            lines = [
                f"内核：{(res.get('core') or {}).get('message', '未处理')}",
                f"插件：成功 {len(pl.get('ok') or [])} 个，失败 {len(pl.get('failed') or [])} 个",
            ]
            pip_info = res.get("pip") or {}
            missing = list(pip_info.get("missing") or []) if isinstance(pip_info, dict) else []
            if missing:
                lines.append("依赖差异（仅记录，未自动安装）：" + "、".join(str(x) for x in missing[:5]))
            if res.get("canceled"):
                lines.insert(0, "已强行终止，回滚保护快照仍保留")
            elif not res.get("ok"):
                lines.insert(0, "部分项目未恢复成功，详情已记入报告")
            msg = "\n".join(lines)
            if _alive():
                prog.setText(msg.replace("\n", "  "))
            if res.get("ok"):
                QMessageBox.information(panel, "回滚完成", msg)
            else:
                QMessageBox.warning(panel, "回滚结果", msg)
            _load_info(notice="已回滚到所选快照" if res.get("ok") else "回滚未全部成功，请让助手处理")
            bg.run(lambda: snapshots.list_snapshots(cfg), _fill, lambda err: _fill([]))

        def _do_restore() -> None:
            if snap["busy"]:
                return
            r = snap_table.currentRow()
            if r < 0:
                QMessageBox.information(dlg, "提示", "请先选中一份快照。")
                return
            c0 = snap_table.item(r, 0)
            sid = str(c0.data(Qt.UserRole) or "") if c0 is not None else ""
            if not sid:
                return
            ans = QMessageBox.question(
                dlg, "一键回滚",
                "确定把内核与插件恢复到该快照的状态吗？\n\n"
                "回滚前会自动再保存一份保护快照；操作前请先停止 ComfyUI。",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return
            snap["busy"] = True
            snap["cancel"] = False
            restore_btn.setEnabled(False)
            kill_btn.setEnabled(True)
            prog.setText("正在回滚…")
            _apply_enabled()
            bg.run(
                lambda: snapshots.restore_snapshot(cfg, sid, progress=msgs.append, cancel=lambda: snap["cancel"]),
                _after_restore,
                lambda err: _after_restore({"ok": False, "errors": [str(err)], "core": {}, "plugins": {}, "pip": {}}),
            )

        close_btn.clicked.connect(dlg.reject)
        kill_btn.clicked.connect(_cancel_restore)
        restore_btn.clicked.connect(_do_restore)
        dlg.finished.connect(lambda _r: _cancel_restore() if snap["busy"] else None)

        def _tick_progress() -> None:
            while snap["idx"] < len(msgs):
                text = str(msgs[snap["idx"]])
                snap["idx"] += 1
                if snap["busy"] and _alive():
                    prog.setText(text)

        prog_timer = QTimer(dlg)
        prog_timer.timeout.connect(_tick_progress)
        prog_timer.start(120)

        bg.run(lambda: snapshots.list_snapshots(cfg), _fill, lambda err: _fill([]))
        dlg.exec()

    # ---------- 内核：按钮动作 ----------
    def _on_fetch() -> None:
        if st["busy"] or pip["busy"] or not (st["is_repo"] and st["git_ok"]):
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
        if st["busy"] or pip["busy"] or not (st["is_repo"] and st["git_ok"]):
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
            lambda: _snapshot_guard(cfg, "内核拉取最新前保护",
                                    lambda: _do_pull(comfy_dir, git_exe)),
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
        if st["busy"] or pip["busy"] or not (st["is_repo"] and st["git_ok"]):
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
        if st["busy"] or pip["busy"] or not (st["is_repo"] and st["git_ok"]):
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
        if st["busy"] or pip["busy"] or not (st["is_repo"] and st["git_ok"]):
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

    # ---------- 信号连接 ----------
    tab_main_kernel.clicked.connect(lambda: _switch_main_tab("kernel"))
    tab_main_frontend.clicked.connect(lambda: _switch_main_tab("frontend"))
    tab_main_torch.clicked.connect(lambda: _switch_main_tab("torch"))
    tab_main_accel.clicked.connect(lambda: _switch_main_tab("accel"))
    refresh_btn.clicked.connect(_on_refresh_top)
    snap_btn.clicked.connect(_open_snapshots)
    abort_btn.clicked.connect(_on_abort)
    tab_stable.clicked.connect(lambda: _on_tab_kernel("stable"))
    tab_dev.clicked.connect(lambda: _on_tab_kernel("dev"))
    prev_page_btn.clicked.connect(lambda: _on_page(-1))
    next_page_btn.clicked.connect(lambda: _on_page(1))
    refresh_btn_k.clicked.connect(lambda: _load_info(notice="已刷新版本信息"))
    refresh_remote_btn.clicked.connect(_on_fetch)
    fetch_btn.clicked.connect(_on_fetch)
    update_btn.clicked.connect(_on_pull)
    pull_btn.clicked.connect(_on_pull)
    switch_btn.clicked.connect(_on_switch_selected)
    switch_branch_btn.clicked.connect(_on_switch_branch)
    back_latest_btn.clicked.connect(_on_back_latest)
    back_prev_btn.clicked.connect(_on_back_prev)
    table.itemSelectionChanged.connect(lambda: _on_select_row())
    table.cellDoubleClicked.connect(lambda row, col: _on_switch_selected())
    fe_table.itemSelectionChanged.connect(_on_fe_select)
    fe_prev_btn.clicked.connect(lambda: _on_fe_page(-1))
    fe_next_btn.clicked.connect(lambda: _on_fe_page(1))
    fe_switch_btn.clicked.connect(_on_fe_switch)
    fe_back_btn.clicked.connect(_on_fe_back_required)
    to_table.itemSelectionChanged.connect(_on_to_select)
    to_install_btn.clicked.connect(_on_to_install)
    to_x_btn.clicked.connect(_on_to_x_toggle)
    to_force_btn.clicked.connect(_on_to_force_toggle)

    # ---------- 内核标签与分页（沿用原逻辑） ----------
    def _switch_tab(which: str) -> None:
        if st["busy"] or pip["busy"]:
            return
        st["tab_k"] = which
        st["page"] = 1
        st["selected"] = None
        tab_stable.setChecked(which == "stable")
        tab_dev.setChecked(which == "dev")
        _render_table()
        _apply_enabled()

    def _on_tab_kernel(which: str) -> None:
        _switch_tab(which)

    def _on_page(delta: int) -> None:
        if st["busy"] or pip["busy"]:
            return
        st["page"] = min(max(1, st["page"] + delta), _total_pages())
        st["selected"] = None
        _render_table()
        _apply_enabled()

    def _on_select_row() -> None:
        row = table.currentRow()
        st["selected"] = row if row >= 0 else None
        _apply_enabled()

    # ---------- 轮询 pip 输出 ----------
    def _tick_pip() -> None:
        if pip["busy"]:
            msg = str(pip.get("msg") or "").strip()
            if msg:
                _pip_msg_label().setText(f"正在安装：{msg}"[:160])
        if to["busy"]:
            to_msg.setText("正在检测当前 PyTorch 环境…")

    pip_timer = QTimer(panel)
    pip_timer.timeout.connect(_tick_pip)
    pip_timer.start(150)

    _apply_enabled()
    _load_info()
