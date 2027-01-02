"""插件管理：小珠光风格五段式布局（顶栏 / 统计卡 / 筛选 / 批量操作条 / 九列表格）。

保留全部原有能力：刷新、安装新扩展、检查更新、更新全部、单个与批量更新、
启用/禁用、卸载（直接永久删除）。耗时操作全部在后台线程执行，结果经 Bg 交回主线程；
面向不懂代码的学生：报错只给中文友好提示，不展示 traceback / 原始命令输出。
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import branding, changelog, gitops, plugin, snapshots, ui
from core.bg import Bg as _Bg

TITLE = "插件管理"
ORDER = 2

_TONE_COLOR = {
    "ok": "#34c759",
    "warn": "#ff9500",
    "info": "#007aff",
    "muted": "#8e8e93",
}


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


def _git_homepage(url: str) -> str:
    """把 git 仓库地址转成可在浏览器打开的仓库主页；不支持的地址返回空串。"""
    u = str(url or "").strip()
    if not u:
        return ""
    if u.startswith("git@"):
        u = "https://" + u[len("git@"):].replace(":", "/", 1)
    elif u.startswith("ssh://"):
        u = "https://" + u[len("ssh://"):].split("@", 1)[-1]
    if not u.startswith(("https://", "http://")):
        return ""
    return re.sub(r"\.git$", "", u.rstrip("/"), flags=re.IGNORECASE)


def _probe_plugin(path: Path, git_exe: str) -> dict:
    """探测单个插件目录的 git 状态，返回展示用摘要。

    加速要点：每个插件只起 2 个 git 子进程（status --porcelain=v2 --branch 拿上游与
    修改状态，log -1 拿作者最后提交日期），远端地址直接读 .git/config。
    远端日期仅在用户点「检查更新」时单独查询，不进入常规扫描。
    """
    try:
        if not gitops.is_repo(path):
            return {
                "is_git": False, "status": "非 git 目录", "tone": "muted",
                "updated": "", "behind": 0, "upstream": "", "remote_updated": "", "remote": "",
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
            status = "git · 尚未获取远程信息" if url else "git · 本地仓库（未关联远程）"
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
        rc_dt, out_dt = gitops.run_git(
            ["log", "-1", "--date=format-local:%Y-%m-%d", "--pretty=format:%ad"],
            path, timeout=12, git_exe=git_exe,
        )
        updated = out_dt.strip()[:10] if (rc_dt == 0 and out_dt.strip()) else ""
        return {
            "is_git": True,
            "status": status,
            "tone": tone,
            "updated": updated,
            "behind": up.get("behind", 0) if up else 0,
            "upstream": up.get("upstream", "") if up else "",
            "remote_updated": "",
            "remote": url or "",
            "detail": url if url else f"本地目录：{path}",
        }
    except Exception:  # noqa: BLE001
        return {
            "is_git": False, "status": "非 git 目录", "tone": "muted",
            "updated": "", "behind": 0, "upstream": "", "remote_updated": "", "remote": "",
            "detail": f"本地目录：{path}",
        }


def _collect_plugins(custom_dir: Path, git_exe: str) -> list[dict]:
    """扫描 custom_nodes：忽略 __pycache__ 和以 "." 开头的目录，识别 .disabled 后缀。

    每个 git 插件要跑 2 个 git 子进程（状态与作者提交日期）；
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
                "is_git": False, "status": "非 git 目录", "tone": "muted",
                "updated": "", "behind": 0, "upstream": "", "remote_updated": "", "remote": "",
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


def _probe_remote_date(path: Path, upstream: str, git_exe: str) -> str:
    """读取插件远端分支的最后作者日期（YYYY-MM-DD），仅在点「检查更新」时调用。"""
    if not upstream:
        return ""
    try:
        rc, out = gitops.run_git(
            ["log", "-1", "--date=format-local:%Y-%m-%d", "--pretty=format:%ad", upstream],
            path, timeout=12, git_exe=git_exe,
        )
        return out.strip()[:10] if (rc == 0 and out.strip()) else ""
    except Exception:  # noqa: BLE001
        return ""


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


def _normalize_install_url(url: str) -> str:
    """规整安装地址：GitHub SSH 转 HTTPS、补全协议头、浏览器子页面归到仓库根；其它原样返回。"""
    u = str(url or "").strip()
    m = re.match(r"^git@github\.com:([^/\s]+)/([^/\s]+?)(?:\.git)?/*$", u, flags=re.I)
    if not m:
        m = re.match(r"^ssh://git@github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/*$", u, flags=re.I)
    if m:
        u = f"https://github.com/{m.group(1)}/{m.group(2)}.git"
    elif u.lower().startswith("github.com/"):
        u = "https://" + u
    m = re.match(r"^https?://github\.com/([^/\s]+)/([^/\s]+)", u, flags=re.I)
    if not m:
        return u
    tail = u[m.end():]
    if not tail:
        return u
    repo = re.sub(r"\.git$", "", m.group(2), flags=re.I)
    return f"https://github.com/{m.group(1)}/{repo}"


_GITHUB_PROXY_BACKUPS = ("https://gh-proxy.org/", "https://v6.gh-proxy.com/")


def _github_proxy_urls(url: str, cfg: dict | None) -> list[str]:
    """返回去重后的 GitHub 镜像候选地址列表；非 GitHub 地址返回空列表。"""
    u = str(url or "").strip()
    if not u.lower().startswith(("https://github.com/", "http://github.com/")):
        return []
    mirrors = ((cfg or {}).get("defaults") or {}).get("mirrors") or {}
    proxy = str(mirrors.get("github_proxy") or "https://gh-proxy.com/").strip()
    if not proxy:
        proxy = "https://gh-proxy.com/"
    urls: list[str] = []
    for base in (proxy, *_GITHUB_PROXY_BACKUPS):
        b = str(base or "").strip()
        if not b:
            continue
        if not b.endswith("/"):
            b += "/"
        full = b + u
        if full not in urls:
            urls.append(full)
    return urls


def _github_proxy_url(url: str, cfg: dict | None) -> str:
    """把 github.com 仓库地址转换为 gh-proxy 加速地址（取第一条候选）；非 GitHub 地址返回空串。"""
    urls = _github_proxy_urls(url, cfg)
    return urls[0] if urls else ""


def _git_error_summary(out: str) -> str:
    """从 git 输出提取最后 1~2 行有效错误摘要（优先 fatal/error），限长 220 字。"""
    lines = [ln.strip() for ln in str(out or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    key = [ln for ln in lines if re.search(r"(?:fatal|error)\s*:", ln, flags=re.I)]
    picked = key[-2:] if key else lines[-2:]
    text = " ".join(picked)
    if len(text) > 220:
        text = text[:217] + "..."
    return text


def _plugin_git_state(path: str, git_exe: str) -> dict:
    """读取插件当前提交信息与远端地址；读取失败时字段留空，不抛异常。"""
    info = {"hash": "", "short": "", "date": "", "subject": "", "branch": "", "url": ""}
    try:
        p = Path(path)
        exe = str(git_exe or "").strip() or None
        head = gitops.head_detail(p, git_exe=exe) or {}
        info["hash"] = str(head.get("hash") or "")
        info["short"] = str(head.get("short") or "")
        info["date"] = str(head.get("date") or "")
        info["subject"] = str(head.get("subject") or "")
        branch = gitops.current_branch(p, git_exe=exe)
        info["branch"] = "" if branch in ("", "HEAD") else branch
        url = _read_remote_url(p)
        if not url:
            url = gitops.remote_url(p, git_exe=exe)
        info["url"] = url or ""
    except Exception:  # noqa: BLE001
        pass
    return info


def _do_update(path: str, git_exe: str) -> dict:
    rc, out = gitops.pull_ff_only(path, timeout=180, git_exe=git_exe)
    return {"rc": rc, "out": out}


def _snapshot_guard(cfg: dict, reason: str, work) -> dict:
    """更新动作发生前自动留快照（与原动作在同一后台线程串行执行）；失败只告警不阻断。"""
    try:
        snapshots.create_snapshot(cfg, reason)
    except Exception as e:  # noqa: BLE001
        print(f"[快照] 自动快照失败（不阻断操作）：{e}", file=sys.stderr)
    return work()


def _do_update_many(cfg: dict, items: list[tuple[str, str]], git_exe: str, on_progress=None) -> dict:
    """串行更新多个插件（避免并发 git 操作冲突），返回成功与失败名单。"""
    ok, failed = [], []
    changed: list[dict] = []
    total = len(items)
    for i, (name, path) in enumerate(items, 1):
        before = _plugin_git_state(path, git_exe)
        try:
            res = _do_update(path, git_exe)
        except Exception:  # noqa: BLE001
            res = {"rc": 1, "out": ""}
        if res.get("rc") == 0:
            ok.append(name)
            after = _plugin_git_state(path, git_exe)
            before_hash = str(before.get("hash") or "")
            after_hash = str(after.get("hash") or "")
            if (not before_hash) or before_hash != after_hash:
                changed.append({
                    "name": name,
                    "url": str(after.get("url") or before.get("url") or ""),
                    "before_short": str(before.get("short") or before_hash[:7]),
                    "after_short": str(after.get("short") or after_hash[:7]),
                    "after_date": str(after.get("date") or ""),
                    "after_subject": str(after.get("subject") or ""),
                    "branch": str(after.get("branch") or before.get("branch") or ""),
                })
        else:
            failed.append(name)
        if on_progress is not None and total > 0:
            try:
                on_progress(int(i * 100 / total), f"正在更新插件（{i}/{total}）：{name}…")
            except Exception:  # noqa: BLE001
                pass
    if changed:
        changelog.record_plugin_updates(cfg, changed)
    return {"ok": ok, "failed": failed}


def _do_checkout(cfg: dict, name: str, path: Path, commit: str, git_exe: str) -> dict:
    before = _plugin_git_state(str(path), git_exe)
    before_short = str(before.get("short") or before.get("hash") or "")[:7]
    url = str(before.get("url") or "")
    rc, out = gitops.checkout(path, commit, timeout=90, git_exe=git_exe)
    if rc == 0:
        after = _plugin_git_state(str(path), git_exe)
        after_short = str(after.get("short") or after.get("hash") or "")[:7]
        changelog.record_plugin_rollback(cfg, name, url, before_short, after_short, str(path))
    return {"rc": rc, "out": out}


def _parse_git_progress(seg: str, emit) -> None:
    """解析 git clone 的单段 stderr 进度文本，回调 (pct, stage_text)。"""
    s = seg.strip()
    if not s:
        return
    if "Counting objects" in s or "Compressing objects" in s:
        emit(8, "正在连接仓库并统计对象…")
        return
    m = re.search(r"Receiving objects:\s*(\d+)%", s)
    if m:
        n = min(100, max(0, int(m.group(1))))
        emit(int(10 + n * 0.75), f"正在下载扩展对象 {n}%…")
        return
    m = re.search(r"Resolving deltas:\s*(\d+)%", s)
    if m:
        n = min(100, max(0, int(m.group(1))))
        emit(int(85 + n * 0.13), f"正在解压整理 {n}%…")
        return
    m = re.search(r"Updating files:\s*(\d+)%", s)
    if m:
        n = min(100, max(0, int(m.group(1))))
        emit(int(90 + n * 0.09), f"正在写入文件 {n}%…")


def _cleanup_dir(dest: Path) -> None:
    try:
        if dest.exists():
            shutil.rmtree(dest, onerror=_on_rm_error)
    except Exception:  # noqa: BLE001
        pass


def _is_repo_not_found(out: str) -> bool:
    return bool(re.search(
        r"repository .+ not found|repository not found|could not be found|\b404\b",
        str(out or ""), flags=re.I,
    ))


def _do_install(url: str, dest: Path, git_exe: str, on_progress=None,
                cfg: dict | None = None) -> dict:
    def _emit(pct: int, text: str) -> None:
        if on_progress is not None:
            try:
                on_progress(pct, text)
            except Exception:  # noqa: BLE001
                pass

    if not git_exe:
        return _do_install_fallback(url, dest, git_exe)

    def _run_clone(target_url: str, env: dict[str, str]) -> dict:
        proc = None
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            cmd = [git_exe, "clone", "--progress", "--depth", "1", "--", target_url, str(dest)]
            proc = subprocess.Popen(
                cmd,
                cwd=str(dest.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env=env,
                creationflags=0x08000000 if sys.platform == "win32" else 0,
            )
        except Exception:  # noqa: BLE001
            proc = None
        if proc is None:
            return {"ok": False, "out": "无法启动 git 进程"}

        seg_q: queue.Queue = queue.Queue()

        def _reader() -> None:
            try:
                stream = proc.stderr
                if stream is not None:
                    pending = ""
                    while True:
                        chunk = stream.read(256)
                        if not chunk:
                            break
                        pending += chunk.decode("utf-8", errors="replace")
                        parts = re.split(r"[\r\n]", pending)
                        pending = parts.pop()
                        for seg in parts:
                            if seg.strip():
                                seg_q.put(seg)
                    if pending.strip():
                        seg_q.put(pending)
            except Exception:  # noqa: BLE001
                pass
            finally:
                seg_q.put(None)

        threading.Thread(target=_reader, daemon=True).start()
        err_lines: list[str] = []
        deadline = time.monotonic() + 300
        timed_out = False
        while True:
            if time.monotonic() > deadline:
                timed_out = True
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
                break
            try:
                seg = seg_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if seg is None:
                break
            err_lines.append(seg)
            _parse_git_progress(seg, _emit)
        try:
            rc = proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            rc = 1
        if not timed_out and rc == 0 and dest.exists():
            return {"ok": True}
        _cleanup_dir(dest)
        out = chr(10).join(err_lines[-20:])
        if timed_out:
            out = (out + chr(10) + "clone timeout").strip()
        return {"ok": False, "out": out}

    env_proxy = gitops.build_git_env(use_system_proxy=True)
    proxy_used = any(k.upper() in ("HTTP_PROXY", "HTTPS_PROXY") for k in env_proxy)
    res = _run_clone(url, env_proxy)
    if res.get("ok"):
        return res
    out = str(res.get("out") or "")

    if proxy_used and not _is_repo_not_found(out):
        _cleanup_dir(dest)
        res = _run_clone(url, gitops.build_git_env(use_system_proxy=False))
        if res.get("ok"):
            return res
        out = str(res.get("out") or out)

    if not _is_repo_not_found(out):
        for proxy_url in _github_proxy_urls(url, cfg):
            _cleanup_dir(dest)
            res = _run_clone(proxy_url, gitops.build_git_env(use_system_proxy=False))
            if res.get("ok"):
                gitops.run_git(["remote", "set-url", "origin", url], dest, timeout=30, git_exe=git_exe)
                return res
            _cleanup_dir(dest)
            out = str(res.get("out") or out)

    return {"ok": False, "out": out}


def _do_install_fallback(url: str, dest: Path, git_exe: str) -> dict:
    rc, out = gitops.clone(url, dest, depth=1, timeout=300, git_exe=git_exe)
    if rc == 0 and dest.exists():
        return {"ok": True}
    try:
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": False, "out": out}


def _on_rm_error(func, path, _exc_info) -> None:
    """Windows 只读文件（如 git 对象）删除失败时先去掉只读再重试。"""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _do_uninstall(src: Path, name: str) -> dict:
    """直接永久删除插件目录，不进入回收站、不保留备份。"""
    try:
        if not src.exists() and not src.is_symlink():
            return {"ok": True}
        if src.is_symlink() or src.is_file():
            os.chmod(src, stat.S_IWRITE)
            src.unlink()
        else:
            shutil.rmtree(src, onerror=_on_rm_error)
        return {"ok": True}
    except Exception:  # noqa: BLE001
        return {"ok": False, "msg": "删除失败，可能正被 ComfyUI 占用，请先停止 ComfyUI 后重试。"}


def _do_uninstall_many(cfg: dict, items: list[tuple[str, str]], on_progress=None) -> dict:
    ok, failed = [], []
    removed: list[dict] = []
    total = len(items)
    git_exe = gitops.find_git(cfg)
    for i, (name, path) in enumerate(items, 1):
        state = _plugin_git_state(path, git_exe)
        sample = {
            "name": name,
            "path": path,
            "url": str(state.get("url") or ""),
            "short": str(state.get("short") or state.get("hash") or "")[:7],
        }
        res = _do_uninstall(Path(path), name)
        if res.get("ok"):
            ok.append(name)
            removed.append(sample)
        else:
            failed.append(name)
        if on_progress is not None and total > 0:
            try:
                on_progress(int(i * 100 / total), f"正在删除插件（{i}/{total}）：{name}…")
            except Exception:  # noqa: BLE001
                pass
    if removed:
        changelog.record_plugin_uninstall(cfg, removed)
    return {"ok": ok, "failed": failed}


# ---------------- 页面 ----------------

def register(app, panel) -> None:
    lay = panel.layout()
    lay.setContentsMargins(0, 0, 0, 10)
    lay.setSpacing(12)
    cfg = app.config
    d = cfg.get("defaults", {}) or {}

    def _cur_root() -> Path:
        return Path(str((cfg.get("defaults", {}) or {}).get("comfyui_root", "") or ""))

    def _cur_custom_dir() -> Path:
        return _cur_root() / "ComfyUI" / "custom_nodes"

    port = int(d.get("port", 8188) or 8188)
    pal = branding.palette_for(branding.theme_key(cfg))

    # ---------- 1. 顶栏：标题 + 主操作 ----------
    titlebar = QHBoxLayout()
    titlebar.setSpacing(10)
    title_v = QVBoxLayout()
    title_v.setSpacing(2)
    title_v.setContentsMargins(0, 0, 0, 0)
    head = QLabel("插件管理")
    head.setObjectName("PageTitle")
    sub = QLabel("已安装 custom_nodes，支持勾选后批量操作")
    sub.setObjectName("PageSub")
    title_v.addWidget(head)
    title_v.addWidget(sub)
    titlebar.addLayout(title_v)
    titlebar.addStretch(1)

    refresh_btn = QPushButton("刷新列表")
    install_btn = QPushButton("安装新扩展…")
    install_btn.setToolTip("输入扩展的 Git 仓库地址，自动下载到 custom_nodes")
    check_btn = QPushButton("检查更新")
    check_btn.setToolTip("读取各插件远端分支的最新日期，可更新项会排到前面")
    update_all_btn = QPushButton("更新全部")
    update_all_btn.setObjectName("CompactPrimary")
    update_all_btn.setToolTip("更新所有有更新的 git 插件（不会改动模型和工作流）")
    for b in (refresh_btn, install_btn, check_btn, update_all_btn):
        b.setCursor(Qt.PointingHandCursor)
        titlebar.addWidget(b)
    lay.addLayout(titlebar)

    # ---------- 2. 四张统计卡 ----------
    stat_row = QHBoxLayout()
    stat_row.setSpacing(12)
    stat_style_refs: list[tuple[QLabel, QLabel, str]] = []

    def _stat_card(label: str, color_key: str) -> QLabel:
        accent = pal.get(color_key, pal["primary"])
        card = QFrame()
        card.setObjectName("PluginStatCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(16, 12, 16, 12)
        v.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(8)
        dot = QLabel()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f"background: {accent}; border-radius: 4px;")
        lbl = QLabel(label)
        lbl.setObjectName("PluginStatLabel")
        top.addWidget(dot)
        top.addWidget(lbl)
        top.addStretch(1)
        v.addLayout(top)
        val = QLabel("0")
        val.setObjectName("PluginStatValue")
        val.setStyleSheet(f"color: {accent}; font-size: 23px; font-weight: 700;")
        v.addWidget(val)
        stat_row.addWidget(card, 1)
        stat_style_refs.append((dot, val, color_key))
        return val

    stat_total = _stat_card("插件总数", "primary")
    stat_outdated = _stat_card("可更新", "warning")
    stat_enabled = _stat_card("已启用", "success")
    stat_disabled = _stat_card("已禁用", "muted")
    lay.addLayout(stat_row)

    # ---------- 3. 筛选栏：Apple 分段控制器 + 搜索 ----------
    filter_row = QHBoxLayout()
    filter_row.setSpacing(12)
    tab_container = QWidget()
    tab_container.setObjectName("PluginFilterTabs")
    tab_l = QHBoxLayout(tab_container)
    tab_l.setContentsMargins(4, 4, 4, 4)
    tab_l.setSpacing(3)
    tab_btns: dict[str, QPushButton] = {}
    tab_icon_keys = {
        "all": "all", "git": "git", "local": "local",
        "outdated": "outdated", "disabled": "disabled",
    }

    def _sync_tab_icons() -> None:
        cur_pal = branding.palette_for(branding.theme_key(cfg))
        active_fg = cur_pal.get("segment_active_text", cur_pal["text"])
        idle_fg = cur_pal["muted"]
        for k, b in tab_btns.items():
            color = active_fg if b.isChecked() else idle_fg
            b.setIcon(branding.filter_icon(tab_icon_keys[k], color))

    for key, label in (
        ("all", "全部"), ("git", "Git"), ("local", "本地"),
        ("outdated", "可更新"), ("disabled", "已禁用"),
    ):
        b = QPushButton(label)
        b.setCheckable(True)
        b.setCursor(Qt.PointingHandCursor)
        b.setIconSize(QSize(18, 18))
        if key == "all":
            b.setChecked(True)
        b.clicked.connect(lambda checked=False, k=key: _set_filter(k))
        tab_btns[key] = b
        tab_l.addWidget(b)
    _sync_tab_icons()
    tab_l.addStretch(1)
    filter_row.addWidget(tab_container, 3)
    search_edit = QLineEdit()
    search_edit.setPlaceholderText("搜索插件名 / 版本…")
    search_edit.setClearButtonEnabled(True)
    search_edit.textChanged.connect(lambda _t: _render_filtered())
    filter_row.addWidget(search_edit, 2)
    lay.addLayout(filter_row)

    # ---------- 4. 批量操作条 ----------
    action_bar = QWidget()
    action_bar.setObjectName("PluginActionBar")
    action_bar.setFixedHeight(44)
    ab = QHBoxLayout(action_bar)
    ab.setContentsMargins(12, 5, 12, 5)
    ab.setSpacing(8)
    ab_hint = QLabel("勾选插件以显示批量操作")
    ab_hint.setObjectName("Muted")
    ab.addWidget(ab_hint)

    ab_active = QWidget()
    abl = QHBoxLayout(ab_active)
    abl.setContentsMargins(0, 0, 0, 0)
    abl.setSpacing(8)
    ab_label = QLabel("已选中")
    ab_label.setObjectName("Muted")
    ab_count = QLabel("0")
    ab_count.setObjectName("CountPill")
    upd_sel_btn = QPushButton("更新选中")
    ena_sel_btn = QPushButton("启用选中")
    dis_sel_btn = QPushButton("禁用选中")
    rem_sel_btn = QPushButton("卸载选中")
    for b in (upd_sel_btn, ena_sel_btn, dis_sel_btn, rem_sel_btn):
        b.setCursor(Qt.PointingHandCursor)
        abl.addWidget(b)
    abl.addWidget(ab_label)
    abl.addWidget(ab_count)
    abl.addStretch(1)
    ab.addWidget(ab_active)
    ab_active.hide()
    lay.addWidget(action_bar)

    # ---------- 5. 列表容器（九列表格） ----------
    list_container = QWidget()
    list_container.setObjectName("PluginListContainer")
    lc = QVBoxLayout(list_container)
    lc.setContentsMargins(0, 0, 0, 0)
    lc.setSpacing(0)
    table = QTableWidget(0, 9)
    table.setObjectName("PluginTable")
    table.setHorizontalHeaderLabels(["", "操作", "插件", "可更新", "版本", "远端日期", "类型", "Git 页", "状态"])
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(40)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setSortingEnabled(False)
    table.setContextMenuPolicy(Qt.CustomContextMenu)
    table.setToolTip("勾选插件后可批量更新、启用/禁用或卸载；右键插件行可启用/禁用、卸载或打开其 Git 介绍页")
    hh = table.horizontalHeader()
    hh.setHighlightSections(False)
    hh.setSectionsMovable(False)
    # 全部列允许拖动表头分隔线调整宽度，最后一列自动补满剩余空间
    for col in range(9):
        hh.setSectionResizeMode(col, QHeaderView.Interactive)
    hh.setStretchLastSection(True)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    table.setColumnWidth(0, 34)
    table.setColumnWidth(1, 62)
    table.setColumnWidth(2, 260)
    table.setColumnWidth(3, 84)
    table.setColumnWidth(4, 108)
    table.setColumnWidth(5, 108)
    table.setColumnWidth(6, 58)
    table.setColumnWidth(7, 56)
    table.setColumnWidth(8, 68)
    lc.addWidget(table)
    lay.addWidget(list_container, 1)

    status_lbl = QLabel("就绪")
    status_lbl.setObjectName("Muted")
    lay.addWidget(status_lbl)

    prog_bar = QProgressBar()
    prog_bar.setObjectName("ResBar")
    prog_bar.setTextVisible(False)
    prog_bar.setFixedHeight(6)
    prog_bar.setRange(0, 100)
    prog_bar.setValue(0)
    prog_bar.hide()
    lay.addWidget(prog_bar)

    prog: dict = {"pct": -1, "text": ""}
    prog_timer = QTimer(panel)
    prog_timer.setInterval(100)

    def _poll_prog() -> None:
        pct = prog.get("pct", -1)
        if pct < 0:
            if prog_bar.minimum() != 0 or prog_bar.maximum() != 0:
                prog_bar.setRange(0, 0)
        else:
            if prog_bar.minimum() == 0 and prog_bar.maximum() == 0:
                prog_bar.setRange(0, 100)
            prog_bar.setValue(int(pct))
        txt = str(prog.get("text") or "")
        if txt and status_lbl.text() != txt:
            status_lbl.setText(txt)

    prog_timer.timeout.connect(_poll_prog)

    bg = _Bg(panel)
    st: dict = {
        "busy": False, "rows": [], "filter": "all", "selected": set(),
        "checked_updates": False, "row_btns": [], "prev_commits": {}, "visible": [],
    }

    # ---------- 小工具 ----------
    def _set_status(text: str) -> None:
        status_lbl.setText(text)

    def _open_plugin_dir(row: dict | None) -> None:
        if not row:
            return
        p = Path(str(row.get("path") or ""))
        if not p.exists():
            ui.info(panel, "打开当前插件目录", f"插件目录不存在：{p}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
        _set_status(f"已打开插件目录：{row['name']}")

    def _open_git_page(row: dict | None) -> None:
        if not row:
            return
        url = _git_homepage(row.get("remote") or "")
        if not url:
            ui.info(panel, "打开 Git 介绍页", f"插件「{row['name']}」未关联可访问的 Git 仓库地址。")
            return
        QDesktopServices.openUrl(QUrl(url))
        _set_status(f"已在浏览器打开「{row['name']}」的 Git 介绍页")

    def _restart_suffix() -> str:
        return ui.restart_suffix(app, port)

    def _set_filter(key: str) -> None:
        st["filter"] = key
        for k, b in tab_btns.items():
            b.setChecked(k == key)
        _sync_tab_icons()
        _render_filtered()

    def _selected_rows() -> list[dict]:
        return [r for r in st["rows"] if r["dir_name"] in st["selected"]]

    def _apply_buttons() -> None:
        busy = st["busy"]
        for b in (refresh_btn, install_btn, check_btn, update_all_btn,
                  upd_sel_btn, ena_sel_btn, dis_sel_btn, rem_sel_btn):
            b.setEnabled(not busy)
        for b in st.get("row_btns") or []:
            try:
                b.setEnabled(not busy)
            except RuntimeError:
                pass
        sel = _selected_rows()
        can_update = (not busy) and any(r["is_git"] for r in sel)
        upd_sel_btn.setEnabled(can_update)
        ena_sel_btn.setEnabled((not busy) and any(r["disabled"] for r in sel))
        dis_sel_btn.setEnabled((not busy) and any(not r["disabled"] for r in sel))
        rem_sel_btn.setEnabled((not busy) and bool(sel))
        update_all_btn.setEnabled(
            (not busy) and any(r["is_git"] and r.get("behind", 0) > 0 for r in st["rows"])
        )
        if not busy:
            prog_timer.stop()
            prog_bar.hide()

    def _update_action_bar() -> None:
        sel = _selected_rows()
        ab_hint.setVisible(not sel)
        ab_active.setVisible(bool(sel))
        ab_count.setText(str(len(sel)))
        _apply_buttons()

    def _set_busy(text: str) -> None:
        # 先主动清除焦点，避免禁用当前按钮时 Qt 把焦点甩到左侧导航，
        # 导致 QScrollArea / 表格的焦点跟随机制改变浏览位置。
        fw = app.focusWidget()
        if fw is not None and panel.isAncestorOf(fw):
            fw.clearFocus()
        st["busy"] = True
        prog["pct"] = -1
        prog["text"] = text
        _set_status(text)
        prog_bar.setRange(0, 0)
        prog_bar.show()
        prog_timer.start(100)
        _apply_buttons()

    # ---------- 表格渲染（仅主线程） ----------
    def _render_filtered() -> None:
        vbar = table.verticalScrollBar()
        keep_scroll = vbar.value()
        rows = st["rows"]
        st["selected"].intersection_update(r["dir_name"] for r in rows)
        stat_total.setText(str(len(rows)))
        stat_outdated.setText(str(sum(1 for r in rows if r.get("behind", 0) > 0)))
        stat_enabled.setText(str(sum(1 for r in rows if not r["disabled"])))
        stat_disabled.setText(str(sum(1 for r in rows if r["disabled"])))

        key = st["filter"]
        kw = search_edit.text().strip().lower()
        visible = []
        for r in rows:
            if key == "git" and not r["is_git"]:
                continue
            if key == "local" and r["is_git"]:
                continue
            if key == "outdated" and not (r.get("behind", 0) > 0):
                continue
            if key == "disabled" and not r["disabled"]:
                continue
            if kw and kw not in " ".join((
                r["name"], r.get("updated") or "", r.get("detail") or "",
                r.get("status") or "",
            )).lower():
                continue
            visible.append(r)
        # 有更新的插件排到前面（与「检查更新」口径一致）
        if st["checked_updates"]:
            visible.sort(key=lambda r: (-(r.get("behind", 0) > 0), r["name"].lower()))

        prev_map = st.get("prev_commits") or {}
        need_two = any(
            r["is_git"] and r.get("behind", 0) > 0 and prev_map.get(r["dir_name"])
            for r in visible
        )
        table.setColumnWidth(1, 112 if need_two else 62)
        table.setColumnWidth(2, 212 if need_two else 260)

        table.setUpdatesEnabled(False)
        table.blockSignals(True)
        try:
            st["row_btns"] = []
            st["visible"] = visible
            table.setRowCount(0)
            table.setRowCount(len(visible))
            for row_i, r in enumerate(visible):
                c0 = QTableWidgetItem()
                c0.setFlags(c0.flags() | Qt.ItemIsUserCheckable)
                c0.setCheckState(Qt.Checked if r["dir_name"] in st["selected"] else Qt.Unchecked)
                c0.setData(Qt.UserRole, r["dir_name"])
                table.setItem(row_i, 0, c0)

                acts: list[QPushButton] = []
                if r["is_git"] and r.get("behind", 0) > 0:
                    ubtn = QPushButton("更新")
                    ubtn.setObjectName("RowUpdateBtn")
                    ubtn.setCursor(Qt.PointingHandCursor)
                    ubtn.setFixedSize(48, 24)
                    ubtn.setEnabled(not st["busy"])
                    ubtn.setToolTip(f"更新 {r['name']}")
                    ubtn.clicked.connect(lambda checked=False, row=r: _on_update_one(row))
                    acts.append(ubtn)
                prev_commit = prev_map.get(r["dir_name"]) if r["is_git"] else ""
                if prev_commit:
                    rbtn = QPushButton("回退")
                    rbtn.setObjectName("RowUpdateBtn")
                    rbtn.setCursor(Qt.PointingHandCursor)
                    rbtn.setFixedSize(48, 24)
                    rbtn.setEnabled(not st["busy"])
                    rbtn.setToolTip(f"把 {r['name']} 回退到更新前的版本 {str(prev_commit)[:7]}")
                    rbtn.clicked.connect(lambda checked=False, row=r, c=prev_commit: _on_rollback(row, c))
                    acts.append(rbtn)
                if acts:
                    holder = QWidget()
                    hl = QHBoxLayout(holder)
                    hl.setContentsMargins(0, 0, 0, 0)
                    hl.setSpacing(4)
                    hl.setAlignment(Qt.AlignCenter)
                    for b in acts:
                        hl.addWidget(b)
                    holder.setStyleSheet("background: transparent; border: none;")
                    table.setCellWidget(row_i, 1, holder)
                    st["row_btns"].extend(acts)

                cur_pal = branding.palette_for(branding.theme_key(cfg))
                c1 = QTableWidgetItem(r["name"])
                f = c1.font()
                f.setBold(True)
                c1.setFont(f)
                if r["disabled"]:
                    c1.setForeground(QColor(cur_pal["muted"]))
                c1.setToolTip(f"{r['status']}\n{r['path']}")
                table.setItem(row_i, 2, c1)

                if not r["is_git"]:
                    badge, badge_color = "未检查", cur_pal["muted"]
                elif r.get("behind", 0) > 0:
                    badge, badge_color = "有更新", cur_pal.get("warning", "#ff9500")
                elif r.get("behind", 0) == 0 and r.get("upstream"):
                    badge, badge_color = "已是最新", cur_pal.get("success", "#34c759")
                else:
                    badge, badge_color = "未检查", cur_pal["muted"]
                c2 = QTableWidgetItem(badge)
                c2.setForeground(QColor(badge_color))
                c2.setToolTip(r["status"])
                table.setItem(row_i, 3, c2)

                c3 = QTableWidgetItem(r.get("updated") or "-")
                table.setItem(row_i, 4, c3)
                c4 = QTableWidgetItem(r.get("remote_updated") or "-")
                table.setItem(row_i, 5, c4)
                c5 = QTableWidgetItem("Git" if r["is_git"] else "本地")
                table.setItem(row_i, 6, c5)

                url = _git_homepage(r.get("remote") or "")
                home_btn = QPushButton("↗")
                home_btn.setObjectName("RowUpdateBtn")
                home_btn.setCursor(Qt.PointingHandCursor)
                home_btn.setFixedSize(34, 24)
                home_btn.setEnabled(bool(url))
                home_btn.setToolTip(
                    f"打开「{r['name']}」的 Git 介绍页\n{url}" if url
                    else f"「{r['name']}」未关联 Git 仓库地址"
                )
                home_btn.clicked.connect(lambda checked=False, row=r: _open_git_page(row))
                table.setCellWidget(row_i, 7, home_btn)

                c6 = QTableWidgetItem("已禁用" if r["disabled"] else "启用")
                table.setItem(row_i, 8, c6)
        finally:
            table.blockSignals(False)
            table.setUpdatesEnabled(True)
        _update_action_bar()
        if keep_scroll > 0:
            vbar.setValue(min(keep_scroll, vbar.maximum()))

    table.itemChanged.connect(lambda item: (
        _sync_selection(item) if item.column() == 0 else None
    ))

    def _on_context_menu(pos: QPoint) -> None:
        row_i = table.rowAt(pos.y())
        visible = st.get("visible") or []
        if row_i < 0 or row_i >= len(visible):
            return
        row = visible[row_i]
        menu = QMenu(table)
        busy = bool(st["busy"])
        act_toggle = menu.addAction("启用" if row.get("disabled") else "禁用")
        act_toggle.setEnabled(not busy)
        act_uninstall = menu.addAction("卸载")
        act_uninstall.setEnabled(not busy)
        menu.addSeparator()
        act_dir = menu.addAction("打开当前插件目录")
        act_dir.setEnabled(bool(row.get("path")) and Path(str(row.get("path"))).exists())
        act = menu.addAction("打开 Git 介绍页")
        act.setEnabled(bool(_git_homepage(row.get("remote") or "")))
        chosen = menu.exec(table.viewport().mapToGlobal(pos))
        if chosen == act:
            _open_git_page(row)
        elif chosen == act_dir:
            _open_plugin_dir(row)
        elif chosen == act_toggle:
            _toggle_rows([row], bool(row.get("disabled")))
        elif chosen == act_uninstall:
            _uninstall_rows([row])

    table.customContextMenuRequested.connect(_on_context_menu)

    def _sync_selection(item: QTableWidgetItem) -> None:
        target = item.data(Qt.UserRole)
        if not target:
            return
        if item.checkState() == Qt.Checked:
            st["selected"].add(target)
        else:
            st["selected"].discard(target)
        _update_action_bar()

    def _rescan(notice: str | None = None) -> None:
        if st["busy"]:
            return
        st.pop("pending_rescan", None)
        _set_busy("正在读取插件列表…")
        git_exe = gitops.find_git(cfg)
        custom_dir = _cur_custom_dir()
        bg.run(
            lambda: _collect_plugins(custom_dir, git_exe),
            lambda rows: _finish_scan(rows, notice),
            lambda err: _finish_scan([], "读取插件列表失败，请稍后重试或请助手协助处理"),
        )

    def _finish_scan(rows: list[dict], notice: str | None) -> None:
        st["busy"] = False
        st["rows"] = rows
        # 保留已检查过的远端日期，避免刷新后远端日期列被清空
        old = {r["dir_name"]: r.get("remote_updated") or "" for r in st["rows"]}
        for r in rows:
            if r.get("remote_updated"):
                continue
            prev = old.get(r["dir_name"])
            if prev:
                r["remote_updated"] = prev
        st["checked_updates"] = st["checked_updates"] and any(
            r.get("remote_updated") for r in rows
        )
        _render_filtered()
        if not st["busy"]:
            _set_status(notice if notice is not None else "就绪")
        _load_prev_commits()
        if st.pop("pending_rescan", False):
            _rescan(notice="整合包路径已切换，正在刷新插件列表…")

    # ---------- 检查更新（查询远端日期） ----------
    def _on_check_updates() -> None:
        if st["busy"]:
            return
        targets = [
            (r["dir_name"], Path(r["path"]), r.get("upstream") or "", gitops.find_git(cfg))
            for r in st["rows"] if r["is_git"]
        ]
        if not targets:
            _set_status("没有可检查的 git 插件")
            return
        _set_busy("正在检查插件更新…")

        def _work():
            def _one(t):
                return t[0], _probe_remote_date(t[1], t[2], t[3])
            with cf.ThreadPoolExecutor(max_workers=min(12, max(2, (os.cpu_count() or 4)))) as pool:
                return dict(pool.map(_one, targets))

        bg.run(_work, _after_check_updates, lambda err: _after_check_updates({}))

    def _after_check_updates(dates: dict) -> None:
        st["busy"] = False
        by_name = {r["dir_name"]: r for r in st["rows"]}
        checked = 0
        for name, date in dates.items():
            r = by_name.get(name)
            if r is not None and date:
                r["remote_updated"] = date
                checked += 1
        st["checked_updates"] = True
        _render_filtered()
        _set_status(f"已检查 {checked} 个插件的远端日期" if checked else "检查完成，暂无远端日期信息")
        if st.pop("pending_rescan", False):
            _rescan(notice="整合包路径已切换，正在刷新插件列表…")

    # ---------- 更新（单个 / 选中 / 全部） ----------
    def _start_update(items: list[tuple[str, str]], label: str, reason: str = "插件更新前保护") -> None:
        if st["busy"] or not items:
            return
        git_exe = gitops.find_git(cfg)
        _set_busy(f"正在更新 {label}…")

        def _on_prog(pct: int, stage: str) -> None:
            prog["pct"] = max(0, min(100, int(pct)))
            prog["text"] = stage

        bg.run(
            lambda: _snapshot_guard(cfg, reason, lambda: _do_update_many(cfg, items, git_exe, _on_prog)),
            lambda res: _after_update_many(label, res),
            lambda err: _after_update_many(label, {"ok": [], "failed": [n for n, _ in items]}),
        )

    def _after_update_many(label: str, res: dict) -> None:
        st["busy"] = False
        ok, failed = res.get("ok") or [], res.get("failed") or []
        if failed:
            QMessageBox.warning(
                panel, "更新失败",
                f"{label} 中有 {len(failed)} 个插件更新失败，可能有冲突，请让助手处理。",
            )
        notice = (f"{label} 已更新" if ok and not failed else
                  f"{label} 更新失败，请让助手处理" if failed else "没有需要更新的插件")
        if ok:
            notice += f"，{_restart_suffix()}"
        st["checked_updates"] = False
        _rescan(notice=notice)

    def _on_update_one(row: dict) -> None:
        if st["busy"] or not row.get("is_git"):
            return
        _start_update([(row["name"], row["path"])], row["name"], f"更新插件 {row['name']} 前保护")

    def _on_update_selected() -> None:
        sel = _selected_rows()
        items = [(r["name"], r["path"]) for r in sel if r["is_git"]]
        _start_update(items, f"选中的 {len(items)} 个插件", "批量更新前保护")

    def _on_update_all() -> None:
        items = [(r["name"], r["path"]) for r in st["rows"] if r["is_git"] and r.get("behind", 0) > 0]
        _start_update(items, f"全部 {len(items)} 个可更新插件", "更新全部前保护")

    # ---------- E3：单节点回退到上一次更新前的提交 ----------
    def _load_prev_commits() -> None:
        bg.run(
            lambda: snapshots.previous_commits_map(cfg, _cur_custom_dir()),
            lambda m: _after_prev_commits(m),
            lambda err: _after_prev_commits({}),
        )

    def _after_prev_commits(m: dict) -> None:
        st["prev_commits"] = m if isinstance(m, dict) else {}
        _render_filtered()

    def _on_rollback(row: dict, commit: str) -> None:
        if st["busy"] or not commit:
            return
        _set_busy(f"正在检查 {row['name']} 的本地修改…")
        path = Path(row["path"])
        bg.run(
            lambda: gitops.status_porcelain(path, git_exe=gitops.find_git(cfg)),
            lambda changes, r=row, c=commit: _after_dirty_check(r, c, changes),
            lambda _err, r=row, c=commit: _after_dirty_check(r, c, []),
        )

    def _after_dirty_check(row: dict, commit: str, changes: list) -> None:
        st["busy"] = False
        _apply_buttons()
        if changes:
            QMessageBox.warning(
                panel, "无法回退",
                f"「{row['name']}」有 {len(changes)} 处未提交的本地修改。\n"
                "为避免覆盖你的改动，已取消回退；请先让助手协助处理这些修改。",
            )
            _set_status("已取消回退：插件存在未提交修改")
            if st.pop("pending_rescan", False):
                _rescan(notice="整合包路径已切换，正在刷新插件列表…")
            return
        if not ui.confirm(
            panel, "回退插件",
            f"确定把「{row['name']}」回退到更新前的版本（{str(commit)[:7]}）吗？\n\n"
            "操作前请先停止 ComfyUI；回退前会自动保存一份保护快照。",
        ):
            if st.pop("pending_rescan", False):
                _rescan(notice="整合包路径已切换，正在刷新插件列表…")
            return
        _set_busy(f"正在回退 {row['name']}…")
        path = Path(row["path"])
        bg.run(
            lambda: _snapshot_guard(
                cfg, f"回退插件 {row['name']} 前保护",
                lambda: _do_checkout(cfg, row["name"], path, commit, gitops.find_git(cfg)),
            ),
            lambda res, r=row: _after_rollback(r, res),
            lambda err, r=row: _after_rollback(r, {"rc": 1}),
        )

    def _after_rollback(row: dict, res: dict) -> None:
        st["busy"] = False
        if res.get("rc") == 0:
            _set_status(f"{row['name']} 已回退到更新前的版本，{_restart_suffix()}")
            ui.info(panel, "回退完成", f"「{row['name']}」已回退到更新前的版本，重启 ComfyUI 后生效。")
        else:
            _set_status(f"{row['name']} 回退失败")
            QMessageBox.warning(panel, "回退失败", "回退失败，可能是本地仓库缺少该版本或存在冲突，请让助手协助处理。")
        st["checked_updates"] = False
        _rescan(notice=f"{row['name']} 已回退，{_restart_suffix()}" if res.get("rc") == 0 else "回退失败")

    # ---------- 启用 / 禁用（目录改名） ----------
    def _toggle_rows(targets: list[dict], enable: bool) -> None:
        if st["busy"] or not targets:
            return
        action = "启用" if enable else "禁用"
        if len(targets) == 1:
            msg = f"确定{action}插件「{targets[0]['name']}」吗？\n{action}后需重启 ComfyUI 生效。"
        else:
            msg = f"确定{action}选中的 {len(targets)} 个插件吗？\n{action}后需重启 ComfyUI 生效，确定吗？"
        if not ui.confirm(panel, f"{action}插件", msg):
            return
        failed = []
        custom_dir = _cur_custom_dir()
        for r in targets:
            src = custom_dir / r["dir_name"]
            dst_name = r["name"] if enable else f"{r['name']}.disabled"
            dst = custom_dir / dst_name
            try:
                if not src.exists() or dst.exists():
                    failed.append(r["name"])
                    continue
                src.rename(dst)
            except Exception:  # noqa: BLE001
                failed.append(r["name"])
        if failed:
            QMessageBox.warning(
                panel, "操作失败",
                f"以下插件无法{action}：{'、'.join(failed)}\n可能正被 ComfyUI 占用或存在同名目录，请让助手协助处理。",
            )
        done = [r["name"] for r in targets if r["name"] not in failed]
        _rescan(notice=f"{'、'.join(done[:3])} 已{action}，{_restart_suffix()}" if done else "就绪")

    def _on_toggle_selected(enable: bool) -> None:
        if st["busy"]:
            return
        sel = _selected_rows()
        targets = [r for r in sel if (r["disabled"] if enable else not r["disabled"])]
        if not targets:
            return
        _toggle_rows(targets, enable)

    # ---------- 卸载（直接永久删除） ----------
    def _uninstall_rows(rows: list[dict]) -> None:
        if st["busy"] or not rows:
            return
        if len(rows) == 1:
            msg = (
                f"确定要卸载插件「{rows[0]['name']}」吗？\n\n"
                "将直接永久删除该插件目录（不会保留备份），操作不可恢复。\n"
                "卸载后需重启 ComfyUI 生效。"
            )
        else:
            preview = "、".join(r["name"] for r in rows[:3]) + ("等" if len(rows) > 3 else "")
            msg = (
                f"确定要卸载选中的 {len(rows)} 个插件吗？\n\n"
                f"{preview}\n\n"
                "将直接永久删除这些插件目录（不会保留备份），操作不可恢复。\n"
                "卸载后需重启 ComfyUI 生效。"
            )
        if not ui.confirm(panel, "卸载插件", msg):
            return
        items = [(r["name"], r["path"]) for r in rows]
        _set_busy(f"正在卸载 {len(items)} 个插件…")

        def _on_prog(pct: int, stage: str) -> None:
            prog["pct"] = max(0, min(100, int(pct)))
            prog["text"] = stage

        bg.run(
            lambda: _do_uninstall_many(cfg, items, _on_prog),
            _after_uninstall_many,
            lambda err: _after_uninstall_many({"ok": [], "failed": [n for n, _ in items]}),
        )

    def _on_uninstall_selected() -> None:
        if st["busy"]:
            return
        sel = _selected_rows()
        if not sel:
            return
        _uninstall_rows(sel)

    def _after_uninstall_many(res: dict) -> None:
        st["busy"] = False
        ok, failed = res.get("ok") or [], res.get("failed") or []
        if failed:
            QMessageBox.warning(panel, "卸载失败", f"以下插件卸载失败：{'、'.join(failed)}\n请先停止 ComfyUI 后重试，或请助手协助处理。")
        else:
            ui.info(
                panel, "已卸载",
                f"已永久删除 {len(ok)} 个插件，重启 ComfyUI 后生效。",
            )
        _rescan(notice=f"已删除 {len(ok)} 个插件，{_restart_suffix()}" if ok else "就绪")

    # ---------- 安装新扩展（git clone） ----------
    def _on_install() -> None:
        if st["busy"]:
            return
        url, ok = QInputDialog.getText(
            panel, "安装新扩展",
            "请输入扩展的 Git 仓库地址（推荐填写 https://github.com/作者/插件名）：\n"
            "例如：https://github.com/作者/插件名；粘贴 git@github.com:... 也会自动转为 HTTPS。",
        )
        if not ok:
            return
        url = _normalize_install_url(str(url or ""))
        if not url.startswith(("https://", "http://", "git@")):
            QMessageBox.warning(
                panel, "地址格式不正确",
                "请填写有效的 Git 仓库地址，推荐：https://github.com/作者/插件名\n"
                "（粘贴 git@github.com:... 也会自动转为 HTTPS 使用）",
            )
            return
        name = _repo_name(url)
        if not name:
            QMessageBox.warning(panel, "地址格式不正确", "无法从地址中识别仓库名，请检查地址是否完整（例如末尾应为 /插件名.git）。")
            return
        custom_dir = _cur_custom_dir()
        dest = custom_dir / name
        disabled_dest = custom_dir / f"{name}.disabled"
        try:
            exists = dest.exists() or disabled_dest.exists()
        except Exception:  # noqa: BLE001
            exists = False
        if exists:
            ui.info(
                panel, "插件已存在",
                f"已存在名为「{name}」的插件目录，无需重复安装。\n如需重装，请先卸载旧版本或请助手协助处理。",
            )
            return
        git_exe = gitops.find_git(cfg)
        _set_busy(f"正在安装 {name}…")

        def _on_prog(pct: int, stage: str) -> None:
            prog["pct"] = max(0, min(100, int(pct)))
            prog["text"] = f"正在安装 {name}：{stage}"

        bg.run(
            lambda: _do_install(url, dest, git_exe, _on_prog, cfg),
            lambda res: _after_install(name, url, dest, git_exe, res),
            lambda err: _after_install(name, url, dest, git_exe, {"ok": False, "out": str(err)}),
        )

    def _after_install(name: str, url: str, dest: Path, git_exe: str, res: dict) -> None:
        st["busy"] = False
        if res.get("ok"):
            changelog.record_plugin_install(cfg, name, url, dest, git_exe)
            ui.info(
                panel, "安装完成",
                f"「{name}」安装完成，重启 ComfyUI 后生效。\n部分插件首次加载时还需要安装依赖，若启动报错请让助手协助处理。",
            )
            _rescan(notice=f"{name} 已安装，{_restart_suffix()}")
        else:
            _set_status(f"{name} 安装失败")
            _apply_buttons()
            msg = (
                f"「{name}」安装失败。请检查网络是否正常、仓库地址是否正确；\n"
                "也可能是国内网络访问较慢，可稍后重试或请助手协助处理。"
            )
            detail = _git_error_summary(str(res.get("out") or ""))
            if detail:
                msg += f"\n\n错误详情：{detail}"
            QMessageBox.warning(panel, "安装失败", msg)
            _rescan(notice=f"{name} 安装失败，请让助手处理")

    def _on_theme_changed() -> None:
        cur_pal = branding.palette_for(branding.theme_key(cfg))
        for dot, val, key in stat_style_refs:
            accent = cur_pal.get(key, cur_pal["primary"])
            dot.setStyleSheet(f"background: {accent}; border-radius: 4px;")
            val.setStyleSheet(f"color: {accent}; font-size: 23px; font-weight: 700;")
        _sync_tab_icons()
        if st["rows"]:
            _render_filtered()

    panel._on_theme_changed = _on_theme_changed

    def _on_root_changed() -> None:
        st["rows"] = []
        st["selected"] = set()
        st["checked_updates"] = False
        st["prev_commits"] = {}
        st["visible"] = []
        st["row_btns"] = []
        table.setRowCount(0)
        _render_filtered()
        if st["busy"]:
            st["pending_rescan"] = True
            return
        _rescan(notice="整合包路径已切换，正在刷新插件列表…")

    panel._on_root_changed = _on_root_changed

    # ---------- 信号与首次加载 ----------
    refresh_btn.clicked.connect(lambda: _rescan(notice="就绪"))
    install_btn.clicked.connect(_on_install)
    check_btn.clicked.connect(_on_check_updates)
    update_all_btn.clicked.connect(_on_update_all)
    upd_sel_btn.clicked.connect(_on_update_selected)
    ena_sel_btn.clicked.connect(lambda: _on_toggle_selected(True))
    dis_sel_btn.clicked.connect(lambda: _on_toggle_selected(False))
    rem_sel_btn.clicked.connect(_on_uninstall_selected)
    _apply_buttons()
    plugin.on_first_show(panel, lambda: _rescan(notice="就绪"))
