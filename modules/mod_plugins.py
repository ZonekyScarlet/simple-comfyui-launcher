"""插件管理：扫描 custom_nodes，支持更新、启用/禁用、卸载与按 Git 地址安装。

规则：
- 耗时操作（扫描、更新、安装、卸载）全部在后台线程执行，结果经队列交回主线程 QTimer 处理，
  不跨线程操作任何控件；
- 面向不懂代码的学生：报错只给中文友好提示，不展示 traceback / 原始命令输出。
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import queue
import re
import shutil
import socket
import threading
import time
import traceback
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QInputDialog, QLabel, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from core import branding, gitops

TITLE = "插件管理"
ORDER = 2

_TONE_COLOR = {
    "ok": "#00b783",
    "warn": "#e1921b",
    "info": "#5acbb1",
    "muted": "#8794a5",
}


class _Bg:
    """后台任务：线程内只做计算和 git 操作，结果由主线程的 QTimer 取回。"""

    def __init__(self, parent):
        self._q: "queue.Queue" = queue.Queue()
        self._timer = QTimer(parent)
        self._timer.timeout.connect(self._drain)
        self._timer.start(100)

    def run(self, fn, callback, on_error=None) -> None:
        def _target():
            try:
                res = fn()
                self._q.put((callback, res, None))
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


# ---------------- 后台线程里的纯函数 ----------------

def _read_remote_url(path: Path) -> str | None:
    """直接读 .git/config 里的 origin.url（纯文件读取，不起子进程）；读不到返回 None。"""
    try:
        cfg_file = path / ".git" / "config"
        if not cfg_file.is_file():
            return None
        text = cfg_file.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'\[remote\s+"origin"\][^\[]*?^\s*url\s*=\s*(.+?)\s*$', text, re.M)
        if m:
            return m.group(1).strip()
        return ""
    except Exception:  # noqa: BLE001
        return None


def _probe_plugin(path: Path, git_exe: str) -> dict:
    """探测单个插件目录的 git 状态，返回展示用摘要。

    加速要点：每个插件只起 1 个 git 子进程（status --porcelain=v2 --branch 一次拿到
    上游分支、领先/落后数量、是否有本地修改），远端地址直接读 .git/config。
    """
    try:
        if not gitops.is_repo(path):
            return {
                "is_git": False,
                "status": "非 git 目录",
                "tone": "muted",
                "detail": f"本地目录：{path}",
            }
        url = _read_remote_url(path)
        if url is None:
            url = gitops.remote_url(path, git_exe=git_exe)

        rc_st, out_st = gitops.run_git(
            ["status", "--porcelain=v2", "--branch", "--untracked-files=no"],
            path, timeout=12, git_exe=git_exe,
        )
        upstream = ""
        ahead = behind = None
        dirty = False
        if rc_st == 0:
            for line in out_st.splitlines():
                if line.startswith("# branch.upstream "):
                    upstream = line[len("# branch.upstream "):].strip()
                elif line.startswith("# branch.ab "):
                    m = re.match(r"# branch\.ab \+(\d+) -(\d+)", line)
                    if m:
                        ahead, behind = int(m.group(1)), int(m.group(2))
                elif line and not line.startswith("#"):
                    dirty = True
        up = {"upstream": upstream, "ahead": ahead or 0, "behind": behind or 0} if (upstream and ahead is not None) else None

        if up is None:
            if url:
                status = "git · 尚未获取远程信息"
            else:
                status = "git · 本地仓库（未关联远程）"
            tone = "muted"
        elif up.get("behind", 0) > 0:
            status = "git · 有更新可拉取"
            tone = "warn"
        elif up.get("ahead", 0) > 0:
            status = "git · 有本地新提交"
            tone = "info"
        else:
            status = "git · 已是最新"
            tone = "ok"
        if dirty:
            status += " · 有本地修改"
            if tone == "ok":
                tone = "info"
        return {
            "is_git": True,
            "status": status,
            "tone": tone,
            "detail": url if url else f"本地目录：{path}",
        }
    except Exception:  # noqa: BLE001
        return {
            "is_git": False,
            "status": "非 git 目录",
            "tone": "muted",
            "detail": f"本地目录：{path}",
        }


def _collect_plugins(custom_dir: Path, git_exe: str) -> list[dict]:
    """扫描 custom_nodes：忽略 __pycache__ 和以 "." 开头的目录，识别 .disabled 后缀。

    每个 git 插件要跑 3 个 git 子进程，69 个插件串行约 14 秒；
    这里用线程池并发探测（Windows 上主要是进程创建等待），通常 2-3 秒完成。
    """
    rows: list[dict] = []
    try:
        if not custom_dir.is_dir():
            return rows
        entries = list(custom_dir.iterdir())
    except Exception:  # noqa: BLE001
        return rows
    targets: list[tuple[Path, str, bool, str]] = []
    for p in entries:
        try:
            if not p.is_dir():
                continue
            dir_name = p.name
            if dir_name == "__pycache__" or dir_name.startswith("."):
                continue
            disabled = dir_name.endswith(".disabled")
            base = dir_name[: -len(".disabled")] if disabled else dir_name
            if not base or base.startswith("."):
                continue
            targets.append((p, base, disabled, dir_name))
        except Exception:  # noqa: BLE001
            continue

    def _work(item):
        p, base, disabled, dir_name = item
        try:
            info = _probe_plugin(p, git_exe)
        except Exception:  # noqa: BLE001
            info = {
                "is_git": False,
                "status": "非 git 目录",
                "tone": "muted",
                "detail": f"本地目录：{p}",
            }
        info.update({
            "name": base,
            "dir_name": dir_name,
            "path": str(p),
            "disabled": disabled,
        })
        return info

    if targets:
        workers = min(12, max(2, (os.cpu_count() or 4)))
        try:
            with cf.ThreadPoolExecutor(max_workers=workers) as pool:
                rows = list(pool.map(_work, targets))
        except Exception:  # noqa: BLE001
            rows = [_work(t) for t in targets]
    rows.sort(key=lambda r: (r["name"].lower(), r["disabled"]))
    return rows


def _repo_name(url: str) -> str:
    """从 Git 地址提取仓库名（最后一段去掉 .git）；不合法返回 ""。"""
    u = str(url or "").strip().rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    last = re.split(r"[/:]", u)[-1].strip()
    if not last or last in (".", "..") or last.startswith("."):
        return ""
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', last):
        return ""
    if last.lower() == "__pycache__" or last.endswith(".disabled"):
        return ""
    return last


def _do_update(path: str, git_exe: str) -> dict:
    rc, out = gitops.pull_ff_only(path, timeout=180, git_exe=git_exe)
    return {"rc": rc, "out": out}


def _do_install(url: str, dest: Path, git_exe: str) -> dict:
    rc, out = gitops.clone(url, dest, depth=1, timeout=300, git_exe=git_exe)
    if rc == 0 and dest.exists():
        return {"ok": True}
    # 清理失败留下的不完整目录
    try:
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
    except Exception:
        pass
    return {"ok": False, "out": out}


def _do_uninstall(src: Path, name: str, trash_dir: Path) -> dict:
    """不直接删除：移动到 <root>\\_launcher\\trash\\插件卸载_<时间戳>_<name>，学生可恢复。"""
    try:
        trash_dir.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        dest = trash_dir / f"插件卸载_{ts}_{name}"
        n = 2
        while dest.exists():
            dest = trash_dir / f"插件卸载_{ts}_{name}_{n}"
            n += 1
        shutil.move(str(src), str(dest))
        return {"ok": True, "dest": str(dest)}
    except Exception:  # noqa: BLE001
        return {"ok": False, "msg": "卸载失败，可能正被 ComfyUI 占用，请先停止 ComfyUI 后重试。"}


# ---------------- 页面 ----------------

def register(app, panel) -> None:
    lay = panel.layout()
    cfg = app.config
    d = cfg.get("defaults", {}) or {}
    root = Path(str(d.get("comfyui_root", "") or ""))
    custom_dir = root / "ComfyUI" / "custom_nodes"
    trash_dir = root / "_launcher" / "trash"
    port = int(d.get("port", 8188) or 8188)

    # ---------- 标题区 ----------
    head = QLabel("插件管理")
    head.setObjectName("PageTitle")
    lay.addWidget(head)
    sub = QLabel("管理 ComfyUI 扩展节点，操作在后台进行")
    sub.setObjectName("PageSub")
    lay.addWidget(sub)
    hint = QLabel("若国内网络拉取或更新失败，可先在「高级设置」中配置镜像；遇到报错不用紧张，助手会协助处理。")
    hint.setObjectName("Muted")
    hint.setWordWrap(True)
    lay.addWidget(hint)

    # ---------- 工具行 ----------
    tool_row = QHBoxLayout()
    tool_row.setSpacing(8)
    refresh_btn = QPushButton("刷新")
    refresh_btn.setCursor(Qt.PointingHandCursor)
    install_btn = QPushButton("安装新扩展…")
    install_btn.setCursor(Qt.PointingHandCursor)
    install_btn.setToolTip("输入扩展的 Git 仓库地址，自动下载到 custom_nodes")
    tool_row.addWidget(refresh_btn)
    tool_row.addWidget(install_btn)
    tool_row.addStretch(1)
    status_lbl = QLabel("就绪")
    status_lbl.setObjectName("Muted")
    status_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    tool_row.addWidget(status_lbl)
    lay.addLayout(tool_row)

    # ---------- 插件列表（滚动区） ----------
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    body = QWidget()
    body.setObjectName("ScrollBody")
    list_lay = QVBoxLayout(body)
    list_lay.setContentsMargins(0, 0, 8, 0)
    list_lay.setSpacing(10)
    list_lay.addStretch(1)
    scroll.setWidget(body)
    lay.addWidget(scroll, 1)

    bg = _Bg(panel)
    # cards: [(plugin_dict, {"update": btn, "toggle": btn, "uninstall": btn})]
    st: dict = {"busy": False, "rows": [], "cards": []}

    # ---------- 小工具 ----------
    def _set_status(text: str) -> None:
        status_lbl.setText(text)

    def _apply_buttons() -> None:
        busy = st["busy"]
        refresh_btn.setEnabled(not busy)
        install_btn.setEnabled(not busy)
        for plugin, btns in st["cards"]:
            btns["update"].setEnabled((not busy) and bool(plugin["is_git"]))
            btns["toggle"].setEnabled(not busy)
            btns["uninstall"].setEnabled(not busy)

    def _set_busy(text: str) -> None:
        st["busy"] = True
        _set_status(text)
        _apply_buttons()

    def _comfy_running() -> bool:
        try:
            if getattr(getattr(app, "proc", None), "state", "") == "running":
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            return False

    def _restart_suffix() -> str:
        return "建议重启 ComfyUI 后生效" if _comfy_running() else "重启 ComfyUI 后生效"

    # ---------- 列表渲染（仅主线程） ----------
    def _clear_list() -> None:
        st["cards"] = []
        while list_lay.count():
            item = list_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _make_card(plugin: dict):
        card = QFrame()
        card.setObjectName("Card")
        h = QHBoxLayout(card)
        h.setContentsMargins(16, 12, 16, 12)
        h.setSpacing(12)

        left = QVBoxLayout()
        left.setSpacing(4)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        pal = branding.palette_for(branding.theme_key(app.config))
        name_lbl = QLabel(plugin["name"])
        name_lbl.setObjectName("H2")
        name_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if plugin["disabled"]:
            name_lbl.setStyleSheet(f"color: {pal['muted']};")
        name_row.addWidget(name_lbl)
        if plugin["disabled"]:
            tag = QLabel("已禁用")
            tag.setStyleSheet(
                f"color: {pal['muted']}; background: {pal['btn_bg']};"
                f" border: 1px solid {pal['card_border']};"
                " border-radius: 4px; padding: 1px 6px; font-size: 11px;"
            )
            name_row.addWidget(tag)
        name_row.addStretch(1)
        left.addLayout(name_row)

        status_item = QLabel(plugin["status"])
        tone = _TONE_COLOR.get(plugin["tone"], _TONE_COLOR["muted"])
        status_color = pal["muted"] if plugin["disabled"] else tone
        status_item.setStyleSheet(
            f"color: {status_color};"
            " font-size: 12px; background: transparent; border: none;"
        )
        status_item.setWordWrap(True)
        status_item.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        left.addWidget(status_item)

        detail = QLabel(plugin["detail"])
        detail.setObjectName("Muted")
        detail.setWordWrap(True)
        detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        detail.setToolTip(plugin["path"])
        left.addWidget(detail)
        h.addLayout(left, 1)

        upd_btn = QPushButton("更新")
        upd_btn.setCursor(Qt.PointingHandCursor)
        upd_btn.setToolTip("拉取该插件的最新代码（不会改动你的模型和工作流）")
        tog_btn = QPushButton("禁用" if not plugin["disabled"] else "启用")
        tog_btn.setCursor(Qt.PointingHandCursor)
        if plugin["disabled"]:
            tog_btn.setToolTip("去掉 .disabled 后缀，重启 ComfyUI 后恢复加载")
        else:
            tog_btn.setToolTip("改名加上 .disabled 后缀，重启 ComfyUI 后不再加载")
        rem_btn = QPushButton("卸载")
        rem_btn.setCursor(Qt.PointingHandCursor)
        rem_btn.setToolTip("移到启动器的回收目录，不会直接永久删除")

        btn_box = QWidget()
        btn_row = QHBoxLayout(btn_box)
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(6)
        btn_row.addWidget(upd_btn)
        btn_row.addWidget(tog_btn)
        btn_row.addWidget(rem_btn)
        h.addWidget(btn_box, 0, Qt.AlignVCenter)

        btns = {"update": upd_btn, "toggle": tog_btn, "uninstall": rem_btn}
        upd_btn.clicked.connect(lambda checked=False, p=plugin: _on_update(p))
        tog_btn.clicked.connect(lambda checked=False, p=plugin: _on_toggle(p))
        rem_btn.clicked.connect(lambda checked=False, p=plugin: _on_uninstall(p))
        return card, btns

    def _render(rows: list[dict], notice: str | None) -> None:
        _clear_list()
        st["rows"] = rows
        cards = []
        for plugin in rows:
            card, btns = _make_card(plugin)
            list_lay.addWidget(card)
            cards.append((plugin, btns))
        st["cards"] = cards
        if not rows:
            try:
                dir_ok = custom_dir.is_dir()
            except Exception:  # noqa: BLE001
                dir_ok = False
            if not dir_ok:
                empty_text = "未找到插件目录（ComfyUI\\custom_nodes）。请确认整合包路径是否正确，或请助手协助处理。"
            else:
                empty_text = "还没有安装任何插件。点击上方「安装新扩展…」，输入 Git 仓库地址即可安装。"
            empty = QLabel(empty_text)
            empty.setObjectName("Muted")
            empty.setWordWrap(True)
            list_lay.addWidget(empty)
        list_lay.addStretch(1)
        _apply_buttons()
        if not st["busy"]:
            _set_status(notice if notice is not None else "就绪")

    def _rescan(notice: str | None = None) -> None:
        if st["busy"]:
            return
        _set_status("正在读取插件列表…")
        git_exe = gitops.find_git(cfg)
        bg.run(
            lambda: _collect_plugins(custom_dir, git_exe),
            lambda rows: _render(rows, notice),
            lambda err: _render([], "读取插件列表失败，请稍后重试或请助手协助处理"),
        )

    # ---------- 更新 ----------
    def _on_update(plugin: dict) -> None:
        if st["busy"] or not plugin["is_git"]:
            return
        name = plugin["name"]
        path = plugin["path"]
        git_exe = gitops.find_git(cfg)
        _set_busy(f"正在更新 {name}…")
        bg.run(
            lambda: _do_update(path, git_exe),
            lambda res: _after_update(name, res),
            lambda err: _after_update(name, {"rc": 1, "out": str(err)}),
        )

    def _after_update(name: str, res: dict) -> None:
        st["busy"] = False
        if res.get("rc") == 0:
            _rescan(notice=f"{name} 已更新，{_restart_suffix()}")
        else:
            _set_status(f"{name} 更新失败")
            _apply_buttons()
            QMessageBox.warning(panel, "更新失败", f"{name} 更新失败，可能有冲突，请让助手处理。")
            _rescan(notice=f"{name} 更新失败，请让助手处理")

    # ---------- 启用 / 禁用（目录改名） ----------
    def _on_toggle(plugin: dict) -> None:
        if st["busy"]:
            return
        name = plugin["name"]
        disabling = not plugin["disabled"]
        if disabling:
            title = "禁用插件"
            text = f"确定禁用「{name}」吗？\n禁用后需重启 ComfyUI 生效，确定吗？"
            dst_name = f"{name}.disabled"
            action = "禁用"
        else:
            title = "启用插件"
            text = f"确定重新启用「{name}」吗？\n启用后需重启 ComfyUI 生效，确定吗？"
            dst_name = name
            action = "启用"
        ans = QMessageBox.question(panel, title, text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        src = custom_dir / plugin["dir_name"]
        dst = custom_dir / dst_name
        try:
            if not src.exists():
                QMessageBox.warning(panel, "操作失败", f"找不到插件目录「{plugin['dir_name']}」，可能已被移动或删除。")
                _rescan(notice="就绪")
                return
            if dst.exists():
                QMessageBox.warning(
                    panel, "操作失败",
                    f"目录中已存在同名文件夹「{dst_name}」，无法{action}。请让助手协助处理。",
                )
                _rescan(notice="就绪")
                return
            src.rename(dst)
        except Exception:  # noqa: BLE001
            try:
                conflict = dst.exists()
            except Exception:  # noqa: BLE001
                conflict = False
            if conflict:
                msg = f"目录中已存在同名文件夹「{dst_name}」，无法{action}，请让助手协助处理。"
            else:
                msg = "操作失败，可能正被 ComfyUI 占用，请先停止 ComfyUI 后重试。"
            QMessageBox.warning(panel, "操作失败", msg)
            _rescan(notice=f"{name} {action}失败")
            return
        _rescan(notice=f"{name} 已{action}，{_restart_suffix()}")

    # ---------- 卸载（移到回收目录） ----------
    def _on_uninstall(plugin: dict) -> None:
        if st["busy"]:
            return
        name = plugin["name"]
        src = Path(plugin["path"])
        ans = QMessageBox.question(
            panel, "卸载插件",
            f"确定要卸载「{name}」吗？\n\n"
            "插件会先被移到启动器的回收目录（_launcher\\trash），不会立刻永久删除，之后仍可手动找回。\n"
            "卸载后需重启 ComfyUI 生效。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        try:
            if not src.exists():
                QMessageBox.warning(panel, "操作失败", f"找不到插件目录「{plugin['dir_name']}」，可能已被移动或删除。")
                _rescan(notice="就绪")
                return
        except Exception:  # noqa: BLE001
            pass
        _set_busy(f"正在卸载 {name}…")
        bg.run(
            lambda: _do_uninstall(src, name, trash_dir),
            lambda res: _after_uninstall(name, res),
            lambda err: _after_uninstall(name, {"ok": False, "msg": "卸载失败，可能正被 ComfyUI 占用，请先停止 ComfyUI 后重试。"}),
        )

    def _after_uninstall(name: str, res: dict) -> None:
        st["busy"] = False
        if res.get("ok"):
            QMessageBox.information(
                panel, "已卸载",
                f"「{name}」已移到回收目录，重启 ComfyUI 后生效。\n如需恢复，可在整合包 _launcher\\trash 文件夹中找回。",
            )
            _rescan(notice=f"{name} 已卸载（已移到回收目录），{_restart_suffix()}")
        else:
            _set_status(f"{name} 卸载失败")
            _apply_buttons()
            QMessageBox.warning(panel, "卸载失败", res.get("msg") or "卸载失败，请先停止 ComfyUI 后重试，或请助手协助处理。")
            _rescan(notice=f"{name} 卸载失败")

    # ---------- 安装新扩展（git clone） ----------
    def _on_install() -> None:
        if st["busy"]:
            return
        url, ok = QInputDialog.getText(
            panel, "安装新扩展",
            "请输入扩展的 Git 仓库地址（以 https:// 或 git@ 开头）：\n例如：https://github.com/作者/插件名.git",
        )
        if not ok:
            return
        url = str(url or "").strip()
        if not (url.startswith("https://") or url.startswith("git@")):
            QMessageBox.warning(
                panel, "地址格式不正确",
                "请填写以 https:// 或 git@ 开头的 Git 仓库地址。\n例如：https://github.com/作者/插件名.git",
            )
            return
        name = _repo_name(url)
        if not name:
            QMessageBox.warning(panel, "地址格式不正确", "无法从地址中识别仓库名，请检查地址是否完整（例如末尾应为 /插件名.git）。")
            return
        dest = custom_dir / name
        disabled_dest = custom_dir / f"{name}.disabled"
        try:
            exists = dest.exists() or disabled_dest.exists()
        except Exception:  # noqa: BLE001
            exists = False
        if exists:
            QMessageBox.information(
                panel, "插件已存在",
                f"已存在名为「{name}」的插件目录，无需重复安装。\n如需重装，请先卸载旧版本或请助手协助处理。",
            )
            return
        git_exe = gitops.find_git(cfg)
        _set_busy(f"正在安装 {name}…")
        bg.run(
            lambda: _do_install(url, dest, git_exe),
            lambda res: _after_install(name, res),
            lambda err: _after_install(name, {"ok": False, "out": str(err)}),
        )

    def _after_install(name: str, res: dict) -> None:
        st["busy"] = False
        if res.get("ok"):
            QMessageBox.information(
                panel, "安装完成",
                f"「{name}」安装完成，重启 ComfyUI 后生效。\n部分插件首次加载时还需要安装依赖，若启动报错请让助手协助处理。",
            )
            _rescan(notice=f"{name} 已安装，{_restart_suffix()}")
        else:
            _set_status(f"{name} 安装失败")
            _apply_buttons()
            QMessageBox.warning(
                panel, "安装失败",
                f"「{name}」安装失败。请检查网络是否正常、仓库地址是否正确；\n也可能是国内网络访问较慢，可稍后重试或请助手协助处理。",
            )
            _rescan(notice=f"{name} 安装失败，请让助手处理")

    # ---------- 信号与首次加载 ----------
    refresh_btn.clicked.connect(lambda: _rescan(notice="就绪"))
    install_btn.clicked.connect(_on_install)
    _apply_buttons()
    _rescan(notice="就绪")
