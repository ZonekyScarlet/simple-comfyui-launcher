"""环境同步：把当前 ComfyUI 内核版本 + git 插件清单发布到启动器仓库的 sync 分支，
或读取远端 snapshot.json 并同步到目标环境。

同步范围：内核提交 + 每个 git 插件的仓库地址 / commit / 启停状态。
不同步：模型、工作流、启动器个人配置；学生本地额外插件保留且不提示。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from core import accel, changelog, config, gitops, runtime

SCHEMA = 1
SYNC_PACKAGES = (
    "tokenizers",
    "transformers",
    "diffusers",
    "accelerate",
    "peft",
    "safetensors",
    "comfyui-workflow-templates",
    "comfyui-embedded-docs",
    "comfy-kitchen",
)
_FRONTEND_PKG = "comfyui-frontend-package"
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _norm_pkg(name: str) -> str:
    """PEP 503 包名规范化：小写并把连续 -_. 归一为 -。"""
    return re.sub(r"[-_.]+", "-", str(name or "")).strip().lower()


def _site_packages_dirs(py: Path) -> list[Path]:
    return [py.parent / "Lib" / "site-packages", py.parent.parent / "Lib" / "site-packages"]


def _read_installed_packages(cfg: dict, names: tuple[str, ...]) -> dict[str, str]:
    """快速读取整合包中指定包的版本：先扫 dist-info 元数据，未命中再用 python -c 兜底。"""
    wanted = {_norm_pkg(n): n for n in names if n}
    found: dict[str, str] = {}
    if not wanted:
        return found
    try:
        py = runtime.comfy_python(cfg)
        if py.exists():
            for base in _site_packages_dirs(py):
                try:
                    infos = list(base.glob("*.dist-info"))
                except OSError:
                    continue
                for info in infos:
                    try:
                        text = (info / "METADATA").read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    m_name = re.search(r"(?m)^Name:\s*(\S+)", text)
                    m_ver = re.search(r"(?m)^Version:\s*(\S+)", text)
                    if not m_name or not m_ver:
                        continue
                    key = _norm_pkg(m_name.group(1))
                    if key in wanted and wanted[key] not in found:
                        found[wanted[key]] = m_ver.group(1).strip()
            missing = [n for n in names if n and n not in found]
            if missing:
                code = (
                    "import importlib.metadata as m, json\n"
                    "names = " + json.dumps(missing) + "\n"
                    "out = {}\n"
                    "for n in names:\n"
                    "    try:\n"
                    "        out[n] = m.version(n)\n"
                    "    except Exception:\n"
                    "        pass\n"
                    "print('PKGV|' + json.dumps(out))\n"
                )
                try:
                    p = subprocess.run(
                        [str(py), "-c", code], capture_output=True, text=True, timeout=15,
                        creationflags=_CREATE_NO_WINDOW, encoding="utf-8", errors="replace",
                        env=gitops.build_git_env(use_system_proxy=True),
                    )
                    for line in (p.stdout or "").splitlines():
                        if line.startswith("PKGV|"):
                            data = json.loads(line[5:].strip())
                            if isinstance(data, dict):
                                found.update({str(k): str(v) for k, v in data.items() if k in missing})
                            break
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001
        pass
    return found


def _now_id() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _norm_url(url: str) -> str:
    u = str(url or "").strip().rstrip("/")
    if u.lower().endswith(".git"):
        u = u[:-4]
    # 本地路径仓库里可能出现重复反斜杠，统一成单个，避免误判来源不同
    u = re.sub(r"\\+", r"\\", u)
    return u.lower()


def _decode_git_cfg_value(s: str) -> str:
    """还原 git config 值里的转义（\\ → \\、\\" → " 等）。"""
    s = str(s or "").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    out: list[str] = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            if nxt in ("\\", '"'):
                out.append(nxt)
                i += 2
                continue
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "t":
                out.append("\t")
                i += 2
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _read_origin_url(path: Path) -> str:
    """直接读 .git/config 的 origin.url（已还原转义）；读不到返回 ""。"""
    try:
        cfg_file = Path(path) / ".git" / "config"
        if not cfg_file.is_file():
            return ""
        text = cfg_file.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'\[remote\s+"origin"\][^\[]*?^\s*url\s*=\s*(.+?)\s*$', text, re.M)
        return _decode_git_cfg_value(m.group(1)) if m else ""
    except Exception:  # noqa: BLE001
        return ""


# ---------------- 本地环境快照 ----------------

def _collect_local_plugins(custom_dir: Path, git_exe: str) -> list[dict]:
    """收集 custom_nodes 下可同步的 git 插件：{name, url, commit, short, disabled}。"""
    try:
        if not custom_dir.is_dir():
            return []
        entries = list(custom_dir.iterdir())
    except Exception:  # noqa: BLE001
        return []

    targets: list[tuple[Path, str, bool]] = []
    for p in entries:
        try:
            if not p.is_dir():
                continue
            n = p.name
            if n == "__pycache__" or n.startswith("."):
                continue
            disabled = n.endswith(".disabled")
            base = n[: -len(".disabled")] if disabled else n
            if not base or base.startswith("."):
                continue
            if not (p / ".git").exists():
                continue
            targets.append((p, base, disabled))
        except Exception:  # noqa: BLE001
            continue

    def _probe(item):
        p, base, disabled = item
        try:
            url = _read_origin_url(p)
            if not url:
                url = gitops.remote_url(p, git_exe=git_exe)
            rc, out = gitops.run_git(["rev-parse", "HEAD"], p, timeout=10, git_exe=git_exe)
            commit = [ln.strip() for ln in (out or "").splitlines() if ln.strip()][-1] if rc == 0 else ""
            if not url or not commit or len(commit) < 7:
                return None
            return {
                "name": base,
                "url": url,
                "commit": commit,
                "short": commit[:7],
                "disabled": disabled,
            }
        except Exception:  # noqa: BLE001
            return None

    rows: list[dict] = []
    if targets:
        workers = min(12, max(2, len(targets)))
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for r in pool.map(_probe, targets):
                    if r:
                        rows.append(r)
        except Exception:  # noqa: BLE001
            for t in targets:
                r = _probe(t)
                if r:
                    rows.append(r)
    rows.sort(key=lambda r: r["name"].lower())
    return rows


def snapshot_local(cfg: dict) -> dict:
    """读取当前环境生成快照 dict（只读，不修改任何文件）。"""
    d = cfg.get("defaults", {}) or {}
    root = Path(str(d.get("comfyui_root", "") or ""))
    comfy = root / "ComfyUI"
    git_exe = gitops.find_git(cfg) or "git"
    head = {}
    branch = ""
    try:
        if gitops.is_repo(comfy):
            head = gitops.head_detail(comfy, git_exe=git_exe) or {}
            branch = gitops.current_branch(comfy, git_exe=git_exe)
    except Exception:  # noqa: BLE001
        head, branch = {}, ""
    plugins = _collect_local_plugins(comfy / "custom_nodes", git_exe)

    wheel_names = [str(w.get("name") or "") for w in accel.WHEELS if w.get("name")]
    query_names = tuple(dict.fromkeys(
        [_FRONTEND_PKG, "torchvision", "torchaudio", *SYNC_PACKAGES, *wheel_names]
    ))
    vers = _read_installed_packages(cfg, query_names)
    torch_info = runtime.detect_torch(cfg)
    torch_ver = str(torch_info.get("version") or "")
    cuda = str(torch_info.get("cuda") or "")
    torch = {
        "torch": torch_ver,
        "cuda": cuda,
        "torchvision": vers.get("torchvision", ""),
        "torchaudio": vers.get("torchaudio", ""),
    }
    frontend = {"version": vers.get(_FRONTEND_PKG, "")}
    enabled_map = ((d.get("accel") or {}).get("enabled") or {})
    accel_rows = [
        {"name": n, "version": vers[n], "enabled": bool(enabled_map.get(n))}
        for n in wheel_names if n in vers
    ]
    packages = {p: vers[p] for p in SYNC_PACKAGES if p in vers}
    return {
        "schema": SCHEMA,
        "snapshot_id": _now_id(),
        "created_at": _now_iso(),
        "core": {
            "branch": branch if branch != "HEAD" else "",
            "commit": str(head.get("hash") or ""),
            "short": str(head.get("short") or ""),
            "date": str(head.get("date") or ""),
            "subject": str(head.get("subject") or ""),
        },
        "plugins": plugins,
        "frontend": frontend,
        "torch": torch,
        "accel": accel_rows,
        "packages": packages,
        "counts": {
            "plugins": len(plugins),
            "disabled": sum(1 for p in plugins if p.get("disabled")),
            "accel": len(accel_rows),
            "packages": len(packages),
        },
    }


# ---------------- 远端快照读取 ----------------

def check_remote(cfg: dict, timeout: int = 15) -> tuple[dict | None, str, str]:
    """读取远端快照。返回 (snapshot, 成功源 URL, 错误信息)。

    兼容代理环境：先沿用系统代理请求，失败后用强制直连重试一次，
    避免本机代理异常（SSL EOF / 连接被拒）导致检查更新整体失败。
    """
    sync = cfg.get("sync", {}) or {}
    urls = []
    for k in ("feed_url", "feed_url_fallback"):
        u = str(sync.get(k) or "").strip()
        if u and u not in urls:
            urls.append(u)
    if not urls:
        return None, "", "未配置快照地址"
    opener_sys = urllib.request.build_opener()
    opener_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    errors: list[str] = []
    for u in urls:
        is_http = u.lower().startswith(("http://", "https://"))
        # raw 分支链接有数分钟 CDN 缓存；优先走 Contents API 取最新内容，失败再退回原地址
        targets = [u]
        m = re.match(r"https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)$", u)
        if m:
            targets.insert(0, f"https://api.github.com/repos/{m[1]}/{m[2]}/contents/{m[4]}?ref={m[3]}")
        for target in targets:
            attempts = (("系统网络", opener_sys), ("直连", opener_direct)) if is_http else (("本地", None),)
            for label, opener in attempts:
                try:
                    if is_http:
                        headers = {"User-Agent": "SimpleComfyUILauncher/1.0"}
                        if "api.github.com" in target:
                            headers["Accept"] = "application/vnd.github.raw"
                        req = urllib.request.Request(target, headers=headers)
                        with opener.open(req, timeout=timeout) as resp:
                            raw = resp.read()
                    else:
                        p = Path(target[8:]) if target.lower().startswith("file://") else Path(target)
                        raw = p.read_bytes()
                    snap = json.loads(raw.decode("utf-8"))
                    if (not isinstance(snap, dict) or snap.get("schema") != SCHEMA
                            or not isinstance(snap.get("core"), dict) or not isinstance(snap.get("plugins"), list)):
                        raise ValueError("快照格式不正确")
                    return snap, u, ""
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{label} {target}: {e}")
    return None, "", "；".join(errors)


# ---------------- Git 网络兜底（gh-proxy 回退） ----------------

def _proxy_git_url(url: str, cfg: dict) -> str:
    """把 github.com 仓库地址转换为 gh-proxy 加速地址；非 GitHub 地址返回空串。"""
    u = str(url or "").strip()
    if not u.lower().startswith(("https://github.com/", "http://github.com/")):
        return ""
    mirrors = ((cfg or {}).get("defaults") or {}).get("mirrors") or {}
    proxy = str(mirrors.get("github_proxy") or "https://gh-proxy.com/").strip()
    if not proxy:
        proxy = "https://gh-proxy.com/"
    if not proxy.endswith("/"):
        proxy += "/"
    return proxy + u


def _clone_with_fallback(url: str, path: Path, cfg: dict, git_exe: str) -> tuple[int, str]:
    """克隆仓库；主地址失败时自动改用 gh-proxy 回退，成功后还原 origin 为原始地址。"""
    rc, out = gitops.clone(url, path, depth=0, timeout=300, git_exe=git_exe)
    if rc == 0:
        return rc, out
    proxy_url = _proxy_git_url(url, cfg)
    if not proxy_url:
        return rc, out
    # git clone 失败偶尔留下空目录，仅清理空目录后再重试
    try:
        if path.exists() and path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    except OSError:
        pass
    rc2, out2 = gitops.clone(proxy_url, path, depth=0, timeout=300, git_exe=git_exe)
    if rc2 == 0:
        gitops.run_git(["remote", "set-url", "origin", url], path, timeout=20, git_exe=git_exe)
        return rc2, out2
    return rc, out + "\n" + out2


def _fetch_with_fallback(path: Path, cfg: dict, git_exe: str) -> tuple[int, str]:
    """git fetch origin；主地址失败时临时切换 gh-proxy 重试并恢复原 origin。"""
    rc, out = gitops.run_git(["fetch", "origin"], path, timeout=180, git_exe=git_exe)
    if rc == 0:
        return rc, out
    rc0, raw = gitops.run_git(["remote", "get-url", "origin"], path, timeout=20, git_exe=git_exe)
    orig = _last_line(raw) if rc0 == 0 else ""
    proxy_url = _proxy_git_url(orig, cfg)
    if not proxy_url:
        return rc, out
    gitops.run_git(["remote", "set-url", "origin", proxy_url], path, timeout=20, git_exe=git_exe)
    try:
        rc2, out2 = gitops.run_git(["fetch", "origin"], path, timeout=180, git_exe=git_exe)
    finally:
        gitops.run_git(["remote", "set-url", "origin", orig], path, timeout=20, git_exe=git_exe)
    return (rc2, out2) if rc2 == 0 else (rc, out + "\n" + out2)


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1] if lines else ""


# ---------------- 差异比对 ----------------

def compute_diff(target: dict, current: dict) -> dict:
    """对比目标快照与当前环境。学生本地多出的插件忽略（保留不提示）。"""
    tcore = target.get("core", {}) or {}
    ccore = current.get("core", {}) or {}
    core_needed = bool(tcore.get("commit")) and tcore.get("commit") != ccore.get("commit")
    cur_map = {p.get("name"): p for p in (current.get("plugins") or []) if p.get("name")}

    actions: list[dict] = []
    for tp in target.get("plugins") or []:
        name = str(tp.get("name") or "")
        url = str(tp.get("url") or "")
        commit = str(tp.get("commit") or "")
        if not name or not url or not commit:
            continue
        tgt_dis = bool(tp.get("disabled"))
        lp = cur_map.get(name)
        if lp is None:
            actions.append({
                "name": name, "action": "install", "url": url, "commit": commit,
                "short": commit[:7], "target_disabled": tgt_dis,
            })
            continue
        cur_url = str(lp.get("url") or "")
        cur_commit = str(lp.get("commit") or "")
        cur_dis = bool(lp.get("disabled"))
        if _norm_url(cur_url) != _norm_url(url):
            actions.append({
                "name": name, "action": "conflict", "url": url, "commit": commit,
                "short": commit[:7], "target_disabled": tgt_dis, "current_commit": cur_commit[:7],
                "current_disabled": cur_dis, "current_url": cur_url,
            })
            continue
        if cur_commit != commit:
            act = "update"
        elif cur_dis != tgt_dis:
            act = "toggle"
        else:
            act = "ok"
        actions.append({
            "name": name, "action": act, "url": url, "commit": commit, "short": commit[:7],
            "target_disabled": tgt_dis, "current_commit": cur_commit[:7], "current_disabled": cur_dis,
        })

    cnt = {"install": 0, "update": 0, "toggle": 0, "conflict": 0, "ok": 0}
    for a in actions:
        cnt[a["action"]] = cnt.get(a["action"], 0) + 1

    t_fe = str(((target.get("frontend") or {}) if isinstance(target.get("frontend"), dict) else {}).get("version") or "")
    c_fe = str(((current.get("frontend") or {}) if isinstance(current.get("frontend"), dict) else {}).get("version") or "")
    fe_needed = bool(t_fe) and t_fe != c_fe

    tt = target.get("torch") if isinstance(target.get("torch"), dict) else {}
    ct = current.get("torch") if isinstance(current.get("torch"), dict) else {}
    t_torch = str(tt.get("torch") or "")
    c_torch = str(ct.get("torch") or "")
    t_cuda = str(tt.get("cuda") or "")
    c_cuda = str(ct.get("cuda") or "")
    torch_needed = bool(t_torch) and (t_torch != c_torch or (bool(t_cuda) and t_cuda != c_cuda))

    cur_accel = {str(x.get("name")): x for x in (current.get("accel") or [])
                 if isinstance(x, dict) and x.get("name")}
    accel_actions: list[dict] = []
    for ta in target.get("accel") or []:
        if not isinstance(ta, dict) or not ta.get("name"):
            continue
        name = str(ta.get("name"))
        tver = str(ta.get("version") or "")
        ten = bool(ta.get("enabled"))
        ca = cur_accel.get(name)
        if ca is None:
            act, cver, cen = "install", "", False
        else:
            cver = str(ca.get("version") or "")
            cen = bool(ca.get("enabled"))
            if cver != tver:
                act = "update"
            elif cen != ten:
                act = "toggle"
            else:
                act = "ok"
        accel_actions.append({
            "name": name, "action": act, "current": cver, "target": tver,
            "enabled": ten, "current_enabled": cen,
        })

    cur_pkgs = current.get("packages") if isinstance(current.get("packages"), dict) else {}
    tgt_pkgs = target.get("packages") if isinstance(target.get("packages"), dict) else {}
    pkg_actions: list[dict] = []
    for name, ver in tgt_pkgs.items():
        if not name:
            continue
        tver = str(ver or "")
        cver = str(cur_pkgs.get(name) or "")
        if cver == tver:
            act = "ok"
        elif not cver:
            act = "install"
        else:
            act = "update"
        pkg_actions.append({"name": str(name), "action": act, "current": cver, "target": tver})

    accel_changes = sum(1 for a in accel_actions if a["action"] != "ok")
    package_changes = sum(1 for a in pkg_actions if a["action"] != "ok")
    changes = ((1 if core_needed else 0) + cnt["install"] + cnt["update"] + cnt["toggle"]
               + (1 if fe_needed else 0) + (1 if torch_needed else 0)
               + accel_changes + package_changes)
    return {
        "core": {
            "needed": core_needed,
            "current_commit": str(ccore.get("commit") or ""),
            "target_commit": str(tcore.get("commit") or ""),
            "current_short": str(ccore.get("short") or ""),
            "target_short": str(tcore.get("short") or ""),
        },
        "plugins": actions,
        "frontend": {"needed": fe_needed, "current": c_fe, "target": t_fe},
        "torch": {
            "needed": torch_needed,
            "current": c_torch,
            "target": t_torch,
            "cuda": t_cuda,
            "torchvision": str(tt.get("torchvision") or ""),
            "torchaudio": str(tt.get("torchaudio") or ""),
        },
        "accel": accel_actions,
        "packages": pkg_actions,
        "summary": {
            **cnt,
            "core_changed": bool(core_needed),
            "frontend_changed": bool(fe_needed),
            "torch_changed": bool(torch_needed),
            "accel_changes": accel_changes,
            "package_changes": package_changes,
            "changes": changes,
        },
    }


# ---------------- 发布到 sync 分支 ----------------

def _sync_repo_dir(cfg: dict) -> Path:
    sync = cfg.get("sync", {}) or {}
    s = str(sync.get("local_dir") or "").strip()
    return Path(s) if s else Path("")


def publish(cfg: dict, snapshot: dict | None = None) -> dict:
    """把当前环境快照提交并推送到发布仓库的 sync 分支（手动触发）。

    返回 {ok, message, detail?, snapshot?}；不抛异常。
    """
    sync = cfg.get("sync", {}) or {}
    branch = str(sync.get("branch") or "sync").strip() or "sync"
    remote = str(sync.get("remote_url") or "").strip()
    if not remote:
        return {"ok": False, "message": "未配置同步仓库地址（config.json 的 sync.remote_url）"}
    local_dir = _sync_repo_dir(cfg)
    if not str(local_dir):
        return {"ok": False, "message": "请先选择「发布仓库目录」（启动器仓库的本地克隆目录）"}
    git_exe = gitops.find_git(cfg) or "git"
    try:
        snap = snapshot or snapshot_local(cfg)
    except Exception:  # noqa: BLE001
        return {"ok": False, "message": "生成环境快照失败，请稍后重试"}
    if not snap.get("core", {}).get("commit") and not snap.get("plugins"):
        return {"ok": False, "message": "没有可发布的环境信息（找不到 ComfyUI 内核或插件）"}

    try:
        # 1) 准备同步仓库（不存在或空目录时自动克隆）
        need_clone = (not local_dir.exists()) or (not any(local_dir.iterdir()))
        if need_clone:
            local_dir.parent.mkdir(parents=True, exist_ok=True)
            rc, out = gitops.run_git(["clone", remote, str(local_dir)], local_dir.parent, timeout=300, git_exe=git_exe)
            if rc != 0:
                return {"ok": False, "message": "无法连接同步仓库，请检查网络或确认仓库已创建", "detail": out[-400:]}
        if not gitops.is_repo(local_dir):
            return {"ok": False, "message": "发布仓库目录不是 git 仓库，请重新选择启动器仓库的本地克隆目录"}
        rc, _ = gitops.run_git(["remote", "set-url", "origin", remote], local_dir, timeout=20, git_exe=git_exe)
        if rc != 0:
            gitops.run_git(["remote", "add", "origin", remote], local_dir, timeout=20, git_exe=git_exe)
        gitops.run_git(["fetch", "origin", "--prune"], local_dir, timeout=180, git_exe=git_exe)
        has_remote = gitops.run_git(
            ["rev-parse", "--verify", f"refs/remotes/origin/{branch}"], local_dir, timeout=20, git_exe=git_exe
        )[0] == 0
        has_local = gitops.run_git(
            ["rev-parse", "--verify", f"refs/heads/{branch}"], local_dir, timeout=20, git_exe=git_exe
        )[0] == 0
        if has_remote:
            rc, _ = gitops.run_git(["checkout", "-B", branch, f"origin/{branch}"], local_dir, timeout=30, git_exe=git_exe)
            if rc != 0:
                gitops.run_git(["checkout", branch], local_dir, timeout=30, git_exe=git_exe)
                gitops.run_git(["reset", "--hard", f"origin/{branch}"], local_dir, timeout=30, git_exe=git_exe)
        elif has_local:
            gitops.run_git(["checkout", branch], local_dir, timeout=30, git_exe=git_exe)
        else:
            # 远端还没有 sync 分支：创建孤立分支，只提交快照文件，不带其它源码
            rc, _ = gitops.run_git(["checkout", "--orphan", branch], local_dir, timeout=30, git_exe=git_exe)
            if rc != 0:
                return {"ok": False, "message": "创建 sync 分支失败，请检查发布目录是否被占用或有未提交改动"}
            gitops.run_git(["rm", "-rf", "--cached", "."], local_dir, timeout=30, git_exe=git_exe)

        # 2) 写入快照
        (local_dir / "snapshot.json").write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
        hist = local_dir / "snapshots"
        hist.mkdir(parents=True, exist_ok=True)
        hist_name = f"{snap.get('snapshot_id') or _now_id()}.json"
        (hist / hist_name).write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
        gitops.run_git(
            ["add", "--", "snapshot.json", f"snapshots/{hist_name}"], local_dir, timeout=30, git_exe=git_exe
        )
        rc_di, out_di = gitops.run_git(
            ["diff", "--cached", "--quiet"], local_dir, timeout=20, git_exe=git_exe
        )
        committed = False
        msg = (f"snapshot: {snap.get('snapshot_id')} "
               f"core={snap.get('core', {}).get('short', '')} "
               f"plugins={len(snap.get('plugins', []))}")
        if rc_di != 0:
            rc, out = gitops.run_git(
                ["-c", "user.name=ComfyUI Launcher", "-c", "user.email=launcher@local",
                 "commit", "-m", msg, "--", "snapshot.json", f"snapshots/{hist_name}"],
                local_dir, timeout=30, git_exe=git_exe,
            )
            if rc != 0:
                return {"ok": False, "message": "提交快照失败", "detail": out[-400:]}
            committed = True

        # 3) 推送 sync 分支
        rc, out = gitops.run_git(
            ["push", "-u", "origin", f"HEAD:refs/heads/{branch}"], local_dir, timeout=180, git_exe=git_exe
        )
        if rc != 0:
            return {"ok": False, "message": "推送失败：请检查本机 GitHub 登录状态与仓库权限", "detail": out[-400:]}
        return {
            "ok": True,
            "message": "已发布" if committed else "环境未变化，已确认远端为最新",
            "committed": committed,
            "snapshot": snap,
        }
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"发布失败：{e}"}


# ---------------- 应用到当前环境 ----------------

def _pip_install(cfg: dict, spec_args: list[str], index_url: str = "",
                 extra_mirrors: bool = True, no_deps: bool = False,
                 timeout: int = 600) -> tuple[int, str]:
    """在整合包 Python 中执行 pip install；未指定源时按主镜像→备镜像→默认源尝试。"""
    py = runtime.comfy_python(cfg)
    if not py.exists():
        return 1, "找不到整合包 Python"
    base = [str(py), "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
    if no_deps:
        base.append("--no-deps")
    mirrors = (cfg.get("defaults", {}) or {}).get("mirrors", {}) or {}
    env = gitops.build_git_env(use_system_proxy=True)
    cmds: list[list[str]] = []
    if index_url:
        cmd = list(base) + ["-i", index_url]
        if extra_mirrors:
            for key in ("pypi", "pypi_fallback"):
                m = str(mirrors.get(key, "") or "").strip()
                if m and m != index_url:
                    cmd += ["--extra-index-url", m]
        cmds.append(cmd + spec_args)
    else:
        seen: set[str] = set()
        for key in ("pypi", "pypi_fallback", ""):
            src = str(mirrors.get(key, "") or "").strip() if key else ""
            if key and (not src or src in seen):
                continue
            if src:
                seen.add(src)
            cmds.append(list(base) + (["-i", src] if src else []) + spec_args)
    last_out = ""
    for cmd in cmds:
        try:
            p = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout,
                creationflags=_CREATE_NO_WINDOW, encoding="utf-8", errors="replace",
                stdin=subprocess.DEVNULL, env=env,
            )
            last_out = (p.stdout or "") + (p.stderr or "")
            if p.returncode == 0:
                return 0, last_out
        except Exception as e:  # noqa: BLE001
            last_out = str(e)
    return 1, last_out


def apply_snapshot(cfg: dict, target: dict, diff: dict | None = None) -> dict:
    """按目标快照与 diff 同步当前环境：内核→PyTorch→加速组件→前端→核心包→git 插件。

    返回 {"applied": [...], "failed": [{"name","reason"}], "skipped": [...], "core": "ok|failed|noop",
          "frontend": "ok|failed|noop", "torch": "ok|failed|noop",
          "accel_applied": [...], "packages_applied": [...]}
    学生本地多余插件与额外加速组件不动。不抛异常。
    """
    d = cfg.get("defaults", {}) or {}
    root = Path(str(d.get("comfyui_root", "") or ""))
    comfy = root / "ComfyUI"
    custom = comfy / "custom_nodes"
    git_exe = gitops.find_git(cfg) or "git"
    out_res: dict = {
        "applied": [], "failed": [], "skipped": [], "core": "noop",
        "frontend": "noop", "torch": "noop",
        "accel_applied": [], "packages_applied": [],
    }
    try:
        if diff is None:
            diff = compute_diff(target, snapshot_local(cfg))
    except Exception:  # noqa: BLE001
        pass
    if not diff:
        return out_res

    # 1) 内核
    core = diff.get("core") or {}
    if core.get("needed") and core.get("target_commit"):
        try:
            _fetch_with_fallback(comfy, cfg, git_exe)
            rc, _ = gitops.checkout(comfy, core["target_commit"], timeout=60, git_exe=git_exe)
            out_res["core"] = "ok" if rc == 0 else "failed"
        except Exception:  # noqa: BLE001
            out_res["core"] = "failed"

    # 2) PyTorch 环境
    td = diff.get("torch") or {}
    if td.get("needed") and td.get("target"):
        try:
            torch_ver = str(td.get("target") or "")
            m_cu = re.search(r"\+cu(\d+)", torch_ver, re.I)
            cu = "cu" + m_cu.group(1) if m_cu else ""
            if not cu and td.get("cuda"):
                cu = "cu" + str(td.get("cuda")).replace(".", "")
            specs = [f"torch=={torch_ver}"]
            if td.get("torchvision"):
                specs.append(f"torchvision=={td['torchvision']}")
            if td.get("torchaudio"):
                specs.append(f"torchaudio=={td['torchaudio']}")
            index_url = f"https://download.pytorch.org/whl/{cu}" if cu else ""
            rc, _ = _pip_install(cfg, specs, index_url=index_url, timeout=1200)
            out_res["torch"] = "ok" if rc == 0 else "failed"
            if rc != 0:
                out_res["failed"].append({"name": "PyTorch", "reason": "安装失败"})
        except Exception:  # noqa: BLE001
            out_res["torch"] = "failed"
            out_res["failed"].append({"name": "PyTorch", "reason": "安装失败"})

    # 3) 加速组件（先按 name==version --no-deps 镜像安装，失败回退 install_wheel）
    accel_rows: list[dict] | None = None
    for a in diff.get("accel") or []:
        if not isinstance(a, dict) or not a.get("name"):
            continue
        name = str(a.get("name"))
        act = str(a.get("action") or "")
        if act == "ok":
            continue
        ok = True
        if act in ("install", "update"):
            ver = str(a.get("target") or "")
            rc = 1
            if ver:
                rc, _ = _pip_install(cfg, [f"{name}=={ver}"], no_deps=True)
            if rc != 0:
                if accel_rows is None:
                    accel_rows = accel.match_wheels(cfg)
                row = next((r for r in accel_rows if r.get("name") == name), None)
                item = dict(row or {"name": name})
                res = accel.install_wheel(cfg, item, force=(act == "update"))
                rc = 0 if res.get("ok") else 1
            if rc == 0:
                out_res["accel_applied"].append(name)
            else:
                ok = False
                out_res["failed"].append({"name": name, "reason": "加速组件安装失败"})
        if ok and bool(a.get("enabled")) != bool(a.get("current_enabled")):
            try:
                ac = cfg.setdefault("defaults", {}).setdefault("accel", {})
                ac.setdefault("enabled", {})[name] = bool(a.get("enabled"))
                config.save_config(cfg)
                if name not in out_res["accel_applied"]:
                    out_res["accel_applied"].append(name)
            except Exception:  # noqa: BLE001
                out_res["failed"].append({"name": name, "reason": "保存启用状态失败"})
    if out_res["accel_applied"]:
        accel.invalidate_cache()

    # 4) 前端
    fd = diff.get("frontend") or {}
    if fd.get("needed") and fd.get("target"):
        try:
            rc, _ = _pip_install(cfg, [f"{_FRONTEND_PKG}=={fd['target']}"], no_deps=True)
            out_res["frontend"] = "ok" if rc == 0 else "failed"
            if rc != 0:
                out_res["failed"].append({"name": "前端", "reason": "安装失败"})
        except Exception:  # noqa: BLE001
            out_res["frontend"] = "failed"
            out_res["failed"].append({"name": "前端", "reason": "安装失败"})

    # 5) 核心 Python 包（放在加速组件与前端之后，避免被前序依赖降级）
    for p in diff.get("packages") or []:
        if not isinstance(p, dict) or not p.get("name"):
            continue
        if str(p.get("action") or "") not in ("install", "update"):
            continue
        name = str(p.get("name"))
        ver = str(p.get("target") or "")
        if not ver:
            continue
        try:
            rc, _ = _pip_install(cfg, [f"{name}=={ver}"], no_deps=True)
        except Exception:  # noqa: BLE001
            rc = 1
        if rc == 0:
            out_res["packages_applied"].append(name)
        else:
            out_res["failed"].append({"name": name, "reason": "依赖包安装失败"})

    # 6) Git 插件
    for a in diff.get("plugins") or []:
        name = str(a.get("name") or "")
        act = str(a.get("action") or "")
        if not name or act == "ok":
            continue
        if act == "conflict":
            out_res["skipped"].append(name)
            continue
        tgt_dis = bool(a.get("target_disabled"))
        try:
            custom.mkdir(parents=True, exist_ok=True)
            path = custom / name
            dis_path = custom / (name + ".disabled")
            if act == "install":
                if path.exists() or dis_path.exists():
                    out_res["failed"].append({"name": name, "reason": "目录已存在"})
                    continue
                rc, _ = _clone_with_fallback(a["url"], path, cfg, git_exe)
                if rc != 0:
                    out_res["failed"].append({"name": name, "reason": "下载失败"})
                    continue
                rc, _ = gitops.checkout(path, a["commit"], timeout=60, git_exe=git_exe)
                if rc != 0:
                    out_res["failed"].append({"name": name, "reason": "切换到指定版本失败"})
                    continue
                if tgt_dis:
                    path.rename(dis_path)
                out_res["applied"].append(name)
                continue

            cur_path = dis_path if (dis_path.exists() and not path.exists()) else path
            if not cur_path.exists():
                out_res["failed"].append({"name": name, "reason": "目录不存在"})
                continue
            if act == "update":
                _fetch_with_fallback(cur_path, cfg, git_exe)
                rc, _ = gitops.checkout(cur_path, a["commit"], timeout=60, git_exe=git_exe)
                if rc != 0:
                    out_res["failed"].append({"name": name, "reason": "更新失败"})
                    continue
                if tgt_dis and cur_path == path and not dis_path.exists():
                    path.rename(dis_path)
                elif (not tgt_dis) and cur_path == dis_path and not path.exists():
                    dis_path.rename(path)
                out_res["applied"].append(name)
                continue
            if act == "toggle":
                if tgt_dis and path.exists() and not dis_path.exists():
                    path.rename(dis_path)
                elif (not tgt_dis) and dis_path.exists() and not path.exists():
                    dis_path.rename(path)
                else:
                    out_res["failed"].append({"name": name, "reason": "目录状态异常"})
                    continue
                out_res["applied"].append(name)
                continue
        except Exception:  # noqa: BLE001
            out_res["failed"].append({"name": name, "reason": "操作失败"})
            continue

    changelog.record_env_sync(cfg, target, diff, out_res)
    return out_res
