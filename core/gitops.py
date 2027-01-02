"""Git 操作封装（纯 subprocess，不依赖 Qt；所有函数都不抛异常）。

约定：
- 查询类函数失败时返回空列表 / 空字符串 / None；
- 动作类函数（pull / fetch / checkout / clone）返回 (returncode, 合并后的输出文本)，
  returncode == 0 表示成功，调用方只需判断成败，不要把原始输出直接展示给学生。
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _proxy_host_port(proxy_url: str, default_port: int = 0) -> tuple[str, int] | None:
    try:
        s = str(proxy_url or "").strip()
        if "://" in s:
            s = s.split("://", 1)[1]
        s = s.split("/", 1)[0]
        if "@" in s:
            s = s.rsplit("@", 1)[1]
        if s.startswith("["):
            end = s.find("]")
            if end < 0:
                return None
            host = s[1:end]
            rest = s[end + 1:]
            port = int(rest[1:]) if rest.startswith(":") else default_port
        elif ":" in s:
            host, p = s.rsplit(":", 1)
            port = int(p)
        else:
            host, port = s, default_port
        if not host or port <= 0 or port > 65535:
            return None
        return host, port
    except Exception:
        return None


def _proxy_alive(proxy_url: str) -> bool:
    """快速探测本地代理端口是否监听，避免残留注册表项拖死直连。"""
    hp = _proxy_host_port(proxy_url)
    if not hp:
        return False
    sock = None
    try:
        sock = socket.create_connection(hp, timeout=0.08)
        return True
    except OSError:
        return False
    except Exception:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _with_proxy_scheme(val: str, scheme: str) -> str:
    v = str(val or "").strip()
    if not v:
        return ""
    if "://" not in v:
        v = f"{scheme}://{v}"
    return v


def system_proxy_env() -> dict[str, str]:
    """读取 Windows 系统代理（注册表）并转成 git 可识别的环境变量；不可用时返回 {}。"""
    try:
        if any(k.upper() in ("HTTP_PROXY", "HTTPS_PROXY") for k in os.environ):
            return {}
        if sys.platform != "win32":
            return {}
        import winreg  # pyright: ignore[reportMissingImports]
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enable, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
        try:
            if int(enable) != 1:
                return {}
        except (TypeError, ValueError):
            return {}
        s = str(server or "").strip()
        if not s:
            return {}
        res: dict[str, str] = {}
        if "=" in s:
            parts: dict[str, str] = {}
            for seg in s.split(";"):
                if "=" in seg:
                    k, v = seg.split("=", 1)
                    k, v = k.strip().lower(), v.strip()
                    if k and v:
                        parts[k] = v
            http_v = parts.get("http", "")
            https_v = parts.get("https", "") or http_v
            socks_v = parts.get("socks", "")
            if http_v:
                pu = _with_proxy_scheme(http_v, "http")
                if _proxy_alive(pu):
                    res["HTTP_PROXY"] = pu
            elif socks_v:
                pu = _with_proxy_scheme(socks_v, "socks5h")
                if _proxy_alive(pu):
                    res["HTTP_PROXY"] = pu
            if https_v:
                pu = _with_proxy_scheme(https_v, "http")
                if _proxy_alive(pu):
                    res["HTTPS_PROXY"] = pu
            elif socks_v:
                pu = _with_proxy_scheme(socks_v, "socks5h")
                if _proxy_alive(pu):
                    res["HTTPS_PROXY"] = pu
        else:
            pu = _with_proxy_scheme(s, "http")
            if _proxy_alive(pu):
                res["HTTP_PROXY"] = pu
                res["HTTPS_PROXY"] = pu
        return res
    except Exception:
        return {}


def _strip_meipass_from_path(path_val: str, meipass: str) -> str:
    try:
        base = os.path.normcase(os.path.normpath(os.path.abspath(meipass)))
    except Exception:
        return path_val
    kept: list[str] = []
    for part in str(path_val or "").split(os.pathsep):
        if not part.strip():
            continue
        try:
            p = os.path.normcase(os.path.normpath(os.path.abspath(part)))
        except Exception:
            kept.append(part)
            continue
        if p == base or p.startswith(base + os.sep):
            continue
        kept.append(part)
    return os.pathsep.join(kept)


def build_git_env(env_extra: dict | None = None,
                  use_system_proxy: bool = True) -> dict[str, str]:
    """构造 git 子进程环境：去 PyInstaller 干扰、禁交互、可按需注入系统代理。"""
    env = os.environ.copy()
    for k in list(env):
        if k.startswith("_PYI_") or k.startswith("_MEIPASS"):
            env.pop(k, None)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        for k in list(env):
            if k.upper() == "PATH":
                env[k] = _strip_meipass_from_path(env[k], str(meipass))
    # 防止卡在输入账号密码 / 交互确认上
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_ASKPASS"] = "echo"
    if use_system_proxy:
        for k, v in system_proxy_env().items():
            env.setdefault(k, v)
    else:
        for k in list(env):
            if k.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                env.pop(k, None)
    if env_extra:
        try:
            env.update({str(k): str(v) for k, v in env_extra.items()})
        except Exception:
            pass
    return env


def _resolve_exe(git_exe: str | None) -> str:
    if git_exe:
        return str(git_exe)
    return shutil.which("git") or "git"


def find_git(cfg: dict | None) -> str:
    """优先使用整合包自带 git，其次系统 PATH 中的 git；找不到返回 ""。"""
    try:
        d = (cfg or {}).get("defaults") or {}
        root_s = str(d.get("comfyui_root") or "").strip()
        if root_s:
            root = Path(root_s)
            for rel in (("git", "cmd", "git.exe"), ("git", "bin", "git.exe")):
                p = root.joinpath(*rel)
                try:
                    if p.is_file():
                        return str(p)
                except OSError:
                    continue
        w = shutil.which("git")
        if w:
            return w
    except Exception:
        pass
    return ""


def run_git(args, cwd, timeout: int = 60, env_extra: dict | None = None,
            git_exe: str | None = None) -> tuple[int, str]:
    """执行 git 命令，返回 (returncode, stdout+stderr 合并文本)；永不抛异常。"""
    exe = _resolve_exe(git_exe)
    env = build_git_env(env_extra, use_system_proxy=True)
    cmd = [exe] + [str(a) for a in (args or [])]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            env=env,
            creationflags=CREATE_NO_WINDOW,
            encoding="utf-8",
            errors="replace",
        )
        return proc.returncode, (proc.stdout or "")
    except FileNotFoundError:
        return 1, "未找到 Git 程序，请让助手协助处理"
    except subprocess.TimeoutExpired:
        return 1, "Git 操作超时，可能是网络较慢，请稍后重试"
    except Exception as e:  # noqa: BLE001
        return 1, f"Git 操作失败：{e}"


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1] if lines else ""


# ---------------- 查询类 ----------------

def is_repo(path) -> bool:
    try:
        p = Path(path)
        return p.is_dir() and (p / ".git").exists()
    except Exception:
        return False


def current_branch(path, git_exe: str | None = None) -> str:
    """当前分支名；游离 HEAD（detached）返回 "HEAD"；失败返回 ""。"""
    rc, out = run_git(["rev-parse", "--abbrev-ref", "HEAD"], path, timeout=20, git_exe=git_exe)
    if rc != 0:
        return ""
    return _last_line(out)


def current_commit(path, git_exe: str | None = None) -> str:
    """当前 HEAD 的短 hash；失败返回 ""。"""
    rc, out = run_git(["rev-parse", "--short", "HEAD"], path, timeout=20, git_exe=git_exe)
    if rc != 0:
        return ""
    return _last_line(out)


def recent_commits(path, n: int = 20, git_exe: str | None = None) -> list[dict]:
    """最近 n 条提交：[{hash, short, date, subject}]；失败返回 []。"""
    try:
        count = max(1, int(n))
    except (TypeError, ValueError):
        count = 20
    rc, out = run_git(
        ["log", "-n", str(count), "--date=short", "--pretty=format:%H%x1f%h%x1f%ad%x1f%s"],
        path, timeout=30, git_exe=git_exe,
    )
    if rc != 0:
        return []
    commits: list[dict] = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 4:
            continue
        full = parts[0].strip()
        if not full:
            continue
        commits.append({
            "hash": full,
            "short": parts[1].strip(),
            "date": parts[2].strip(),
            "subject": "\x1f".join(parts[3:]).strip(),
        })
    return commits[:count]


def branches(path, git_exe: str | None = None) -> list[str]:
    """本地 + 远程分支名（已去掉 remotes/origin/ 前缀、去重、跳过 HEAD）；失败返回 []。"""
    rc, out = run_git(
        ["branch", "--no-color", "-a", "--format=%(refname)"],
        path, timeout=20, git_exe=git_exe,
    )
    if rc != 0:
        return []
    res: list[str] = []
    for raw in out.splitlines():
        ref = raw.strip()
        if not ref:
            continue
        if ref.startswith("refs/heads/"):
            name = ref[len("refs/heads/"):]
        elif ref.startswith("refs/remotes/"):
            tail = ref[len("refs/remotes/"):]
            if not tail or tail.endswith("/HEAD"):
                continue
            if tail.startswith("origin/"):
                name = tail[len("origin/"):]
            else:
                name = tail
        else:
            # 兼容非常规输出（带 * 标记 / 符号引用 "xxx -> yyy"）
            if ref.endswith("/HEAD") or ref == "HEAD" or " -> " in ref:
                continue
            name = ref.lstrip("*+").strip()
            if name.startswith("remotes/"):
                name = name[len("remotes/"):]
            if name.startswith("origin/"):
                name = name[len("origin/"):]
        if not name or name in ("HEAD", "origin") or name.endswith("/HEAD") or " -> " in name:
            continue
        if name not in res:
            res.append(name)
    return res


def status_porcelain(path, git_exe: str | None = None) -> list[str]:
    """工作区状态（git status --porcelain 的行）；干净或失败返回 []。"""
    rc, out = run_git(["status", "--porcelain"], path, timeout=30, git_exe=git_exe)
    if rc != 0:
        return []
    return [ln for ln in out.splitlines() if ln.strip()]


def remote_url(path, git_exe: str | None = None) -> str:
    """origin 的远程地址；没有 origin 时取第一个远程；失败返回 ""。"""
    rc, out = run_git(["remote", "get-url", "origin"], path, timeout=20, git_exe=git_exe)
    if rc == 0 and out.strip():
        return _last_line(out)
    rc, out = run_git(["remote"], path, timeout=20, git_exe=git_exe)
    if rc != 0:
        return ""
    names = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if not names:
        return ""
    rc, out = run_git(["remote", "get-url", names[0]], path, timeout=20, git_exe=git_exe)
    if rc == 0 and out.strip():
        return _last_line(out)
    return ""


def upstream_info(path, git_exe: str | None = None) -> dict | None:
    """当前分支相对上游的领先/落后提交数：{upstream, ahead, behind}；未关联返回 None。"""
    rc, out = run_git(
        ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
        path, timeout=20, git_exe=git_exe,
    )
    if rc != 0:
        return None
    upstream = _last_line(out)
    if not upstream:
        return None
    rc, out = run_git(
        ["rev-list", "--left-right", "--count", "HEAD...@{upstream}"],
        path, timeout=30, git_exe=git_exe,
    )
    if rc != 0:
        return {"upstream": upstream, "ahead": 0, "behind": 0}
    nums = out.strip().split()
    try:
        ahead, behind = int(nums[0]), int(nums[1])
    except (ValueError, IndexError):
        ahead, behind = 0, 0
    return {"upstream": upstream, "ahead": ahead, "behind": behind}


# ---------------- 动作类 ----------------

def pull_ff_only(path, timeout: int = 180, git_exe: str | None = None) -> tuple[int, str]:
    """git pull --ff-only（不会产生合并提交，有冲突直接失败）。"""
    return run_git(["pull", "--ff-only"], path, timeout=timeout, git_exe=git_exe)


def fetch_all(path, timeout: int = 180, git_exe: str | None = None) -> tuple[int, str]:
    """git fetch --all --prune：只更新远程分支信息，不改动本地文件。"""
    return run_git(["fetch", "--all", "--prune"], path, timeout=timeout, git_exe=git_exe)


def checkout(path, ref, timeout: int = 60, git_exe: str | None = None) -> tuple[int, str]:
    """git checkout <分支或提交>；拒绝以 "-" 开头的非法参数。"""
    r = str(ref or "").strip()
    if not r or r.startswith("-") or any(ch in r for ch in ("\n", "\r", "\x00")):
        return 1, "无效的版本或分支名"
    return run_git(["checkout", r], path, timeout=timeout, git_exe=git_exe)


def clone(url, dest, depth: int = 1, timeout: int = 300,
          git_exe: str | None = None) -> tuple[int, str]:
    """git clone 到 dest（dest 不存在时自动创建父目录）；已存在则直接失败。"""
    u = str(url or "").strip()
    if not u:
        return 1, "仓库地址为空"
    d = Path(dest)
    try:
        if d.exists():
            return 1, f"目标目录已存在：{d}"
        d.parent.mkdir(parents=True, exist_ok=True)
    except Exception as e:  # noqa: BLE001
        return 1, f"无法创建目标目录：{e}"
    args = ["clone"]
    try:
        dep = int(depth or 0)
    except (TypeError, ValueError):
        dep = 0
    if dep > 0:
        args += ["--depth", str(dep)]
    args += ["--", u, str(d)]
    return run_git(args, d.parent, timeout=timeout, git_exe=git_exe)


# ---------------- 版本页表格用：带本地时间的查询 ----------------

def _to_local(text: str) -> str:
    """把 git 的 iso8601 时间（如 2026-12-18 19:03:43 -0500）转成系统本地时间。"""
    s = (text or "").strip()
    if not s:
        return ""
    try:
        from datetime import datetime
        dt = datetime.strptime(s[:26], "%Y-%m-%d %H:%M:%S %z")
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return s[:19]


def head_detail(path, git_exe: str | None = None) -> dict | None:
    """当前 HEAD 详情：{hash, short, date, subject}（date 为本地时间）；失败返回 None。"""
    rc, out = run_git(
        ["log", "-1", "--date=format-local:%Y-%m-%d %H:%M:%S",
         "--pretty=format:%H%x1f%h%x1f%cd%x1f%s"],
        path, timeout=20, git_exe=git_exe,
    )
    if rc != 0 or not out.strip():
        return None
    parts = out.strip().split("\x1f")
    if len(parts) < 4 or not parts[0].strip():
        return None
    return {
        "hash": parts[0].strip(),
        "short": parts[1].strip(),
        "date": parts[2].strip(),
        "subject": "\x1f".join(parts[3:]).strip(),
    }


def recent_commits_detailed(path, n: int = 40, git_exe: str | None = None) -> list[dict]:
    """最近 n 条提交（日期带时分秒本地时间）：[{hash, short, date, subject}]；失败返回 []。"""
    try:
        count = max(1, int(n))
    except (TypeError, ValueError):
        count = 40
    rc, out = run_git(
        ["log", "-n", str(count), "--date=format-local:%Y-%m-%d %H:%M:%S",
         "--pretty=format:%H%x1f%h%x1f%cd%x1f%s"],
        path, timeout=30, git_exe=git_exe,
    )
    if rc != 0:
        return []
    commits: list[dict] = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 4 or not parts[0].strip():
            continue
        commits.append({
            "hash": parts[0].strip(),
            "short": parts[1].strip(),
            "date": parts[2].strip(),
            "subject": "\x1f".join(parts[3:]).strip(),
        })
    return commits[:count]


def recent_tags(path, n: int = 60, git_exe: str | None = None) -> list[dict]:
    """最近 n 个标签（按创建时间倒序）：[{tag, hash, short, date, subject, ref}]；失败返回 []。"""
    try:
        count = max(1, int(n))
    except (TypeError, ValueError):
        count = 60
    fmt = "%(refname:short)%09%(objectname)%09%(*objectname)%09%(creatordate:iso8601)%09%(subject)"
    rc, out = run_git(
        ["for-each-ref", "--sort=-creatordate", f"--count={count}",
         "--format=" + fmt, "refs/tags"],
        path, timeout=30, git_exe=git_exe,
    )
    if rc != 0:
        return []
    tags: list[dict] = []
    for line in out.splitlines():
        parts = line.split("\t", 4)
        if len(parts) < 4:
            continue
        tag = parts[0].strip()
        obj = parts[1].strip()
        peeled = parts[2].strip() if len(parts) > 2 else ""
        date_raw = parts[3].strip() if len(parts) > 3 else ""
        subject = parts[4].strip() if len(parts) > 4 else ""
        commit_hash = peeled or obj
        if not tag or not commit_hash:
            continue
        tags.append({
            "tag": tag,
            "hash": commit_hash,
            "short": commit_hash[:7],
            "date": _to_local(date_raw),
            "subject": subject,
            "ref": tag,
        })
    return tags[:count]
