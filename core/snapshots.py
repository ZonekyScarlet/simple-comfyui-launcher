"""更新保护快照：更新前自动留档、一键回滚、单节点回退上一版本。

纯标准库 + core.gitops / core.runtime，不依赖 Qt；所有耗时函数由调用方放进 core.bg.Bg。
快照写入 <comfyui_root>/_launcher/snapshots/snap_<时间戳>.json，只保留最近 keep 份。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from core import gitops, runtime

SCHEMA = 1
SNAP_PREFIX = "snap_"
FALLBACK_DIR = Path("D:/ComfyUI-XS-3.0/_launcher/snapshots")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_CONFIG_KEYS = ("vram_mode", "prec_mode", "cross_attn", "port", "extra_args", "python_exe")


def _defaults(cfg: dict) -> dict:
    return (cfg or {}).get("defaults", {}) or {}


def _root(cfg: dict) -> Path:
    return Path(str(_defaults(cfg).get("comfyui_root") or ""))


def _snap_conf(cfg: dict) -> dict:
    return _defaults(cfg).get("snapshots", {}) or {}


def _keep(cfg: dict) -> int:
    try:
        n = int(_snap_conf(cfg).get("keep", 20))
    except (TypeError, ValueError):
        n = 20
    return min(200, max(1, n))


def _git_exe(cfg: dict) -> str:
    return gitops.find_git(cfg) or "git"


def _comfy_dir(cfg: dict) -> Path:
    return _root(cfg) / "ComfyUI"


def _custom_dir(cfg: dict) -> Path:
    return _comfy_dir(cfg) / "custom_nodes"


def snapshot_dir(cfg: dict) -> Path:
    """快照目录：defaults.comfyui_root + defaults.snapshots.dir；读不到时用内置兜底路径。"""
    try:
        rel = Path(str(_snap_conf(cfg).get("dir") or "_launcher/snapshots").strip())
        if rel.is_absolute():
            return rel
        root = _root(cfg)
        if not str(root):
            return FALLBACK_DIR
        return root / rel
    except Exception:  # noqa: BLE001
        return FALLBACK_DIR


def _head(path: Path, git_exe: str) -> str:
    rc, out = gitops.run_git(["rev-parse", "HEAD"], path, timeout=15, git_exe=git_exe)
    if rc != 0:
        return ""
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _same_commit(a: str, b: str) -> bool:
    x, y = str(a or "").strip().lower(), str(b or "").strip().lower()
    if not x or not y:
        return False
    if len(x) < 7 or len(y) < 7:
        return x == y
    return x.startswith(y) or y.startswith(x)


def _probe_plugin(item: tuple[Path, str, bool, str, str]) -> dict | None:
    path, name, disabled, dir_name, git_exe = item
    commit = _head(path, git_exe)
    if not commit:
        return None
    return {
        "name": name,
        "dir_name": dir_name,
        "disabled": disabled,
        "commit": commit,
        "short": commit[:7],
        "url": gitops.remote_url(path, git_exe=git_exe),
        "branch": gitops.current_branch(path, git_exe=git_exe),
    }


def _collect_plugins(cfg: dict, git_exe: str) -> list[dict]:
    """扫描 custom_nodes 下的 git 插件，记录提交与远程地址（线程池并发，不抛异常）。"""
    custom = _custom_dir(cfg)
    try:
        entries = list(custom.iterdir()) if custom.is_dir() else []
    except Exception:  # noqa: BLE001
        return []
    items: list[tuple[Path, str, bool, str, str]] = []
    for p in entries:
        try:
            if not p.is_dir() or p.name == "__pycache__" or p.name.startswith("."):
                continue
            if not (p / ".git").exists():
                continue
            disabled = p.name.endswith(".disabled")
            name = p.name[: -len(".disabled")] if disabled else p.name
            items.append((p, name, disabled, p.name, git_exe))
        except Exception:  # noqa: BLE001
            continue
    if not items:
        return []
    rows: list[dict] = []
    try:
        workers = min(8, max(2, os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for r in pool.map(_probe_plugin, items):
                if r:
                    rows.append(r)
    except Exception:  # noqa: BLE001
        for it in items:
            try:
                r = _probe_plugin(it)
                if r:
                    rows.append(r)
            except Exception:  # noqa: BLE001
                continue
    rows.sort(key=lambda r: r["name"].lower())
    return rows


def _pip_freeze(cfg: dict) -> tuple[list[str], str]:
    """读取整合包 Python 的 pip freeze（短超时，失败只返回原因）。"""
    py = runtime.comfy_python(cfg)
    if not py.exists():
        return [], "找不到 Python 解释器，已跳过依赖清单"
    try:
        p = subprocess.run(
            [str(py), "-m", "pip", "freeze"],
            capture_output=True, text=True, timeout=20,
            creationflags=CREATE_NO_WINDOW, encoding="utf-8", errors="replace",
        )
    except Exception as e:  # noqa: BLE001
        return [], f"读取依赖清单失败：{e}"
    if p.returncode != 0:
        return [], "读取依赖清单失败（pip freeze 未成功），已跳过"
    return [ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()], ""


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _unique_id(directory: Path) -> str:
    base = datetime.now().strftime("%Y%m%d_%H%M%S")
    sid = base
    n = 2
    while (directory / f"{SNAP_PREFIX}{sid}.json").exists():
        sid = f"{base}_{n}"
        n += 1
    return sid


def _prune(directory: Path, keep: int) -> None:
    try:
        files = sorted(directory.glob(f"{SNAP_PREFIX}*.json"), key=lambda p: p.name, reverse=True)
        for p in files[keep:]:
            try:
                p.unlink()
            except OSError:
                continue
    except Exception:  # noqa: BLE001
        pass


def _safe_id(snapshot_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]", "", str(snapshot_id or ""))


def snapshot_path(cfg: dict, snapshot_id: str) -> Path:
    return snapshot_dir(cfg) / f"{SNAP_PREFIX}{_safe_id(snapshot_id)}.json"


def load_snapshot(cfg: dict, snapshot_id: str) -> dict:
    """读取单份快照；文件缺失或格式损坏返回 {}。"""
    try:
        p = snapshot_path(cfg, snapshot_id)
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def create_snapshot(cfg: dict, reason: str) -> dict:
    """采集内核 / 插件 / 依赖 / 关键配置并落盘，返回快照元数据。"""
    directory = snapshot_dir(cfg)
    directory.mkdir(parents=True, exist_ok=True)
    git_exe = _git_exe(cfg)
    comfy = _comfy_dir(cfg)

    core = {"branch": "", "commit": "", "short": "", "date": "", "subject": "", "url": ""}
    try:
        if gitops.is_repo(comfy):
            detail = gitops.head_detail(comfy, git_exe=git_exe) or {}
            core.update({
                "branch": gitops.current_branch(comfy, git_exe=git_exe),
                "commit": str(detail.get("hash") or "") or _head(comfy, git_exe),
                "short": str(detail.get("short") or ""),
                "date": str(detail.get("date") or ""),
                "subject": str(detail.get("subject") or ""),
                "url": gitops.remote_url(comfy, git_exe=git_exe),
            })
    except Exception:  # noqa: BLE001
        pass

    plugins = _collect_plugins(cfg, git_exe)
    pip_lines, pip_error = _pip_freeze(cfg)
    d = _defaults(cfg)
    sid = _unique_id(directory)
    data = {
        "schema": SCHEMA,
        "id": sid,
        "created_at": _now_iso(),
        "reason": str(reason or "手动快照"),
        "core": core,
        "plugins": plugins,
        "pip_freeze": pip_lines,
        "pip_error": pip_error,
        "config": {k: d.get(k, "") for k in _CONFIG_KEYS},
    }
    path = directory / f"{SNAP_PREFIX}{sid}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    _prune(directory, _keep(cfg))
    return _meta_of(data, path)


def _meta_of(data: dict, path: Path) -> dict:
    return {
        "id": str(data.get("id") or ""),
        "time": str(data.get("created_at") or ""),
        "reason": str(data.get("reason") or ""),
        "core_commit": str((data.get("core") or {}).get("short") or (data.get("core") or {}).get("commit") or "")[:10],
        "plugins": len(data.get("plugins") or []),
        "path": str(path),
    }


def list_snapshots(cfg: dict) -> list[dict]:
    """按时间倒序返回 [{id, time, reason, core_commit, plugins, path}]。"""
    directory = snapshot_dir(cfg)
    try:
        files = directory.glob(f"{SNAP_PREFIX}*.json")
    except Exception:  # noqa: BLE001
        return []
    rows: list[dict] = []
    for p in files:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                rows.append(_meta_of(data, p))
        except Exception:  # noqa: BLE001
            continue
    rows.sort(key=lambda r: (r.get("time") or "", r.get("id") or ""), reverse=True)
    return rows


def restore_snapshot(
    cfg: dict,
    snapshot_id: str,
    progress: Callable[[str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict:
    """一键回滚：先留保护快照，再恢复内核与插件提交，pip 只核对不安装。

    progress(str) 由后台线程调用；cancel() 返回 True 时尽早退出。永不抛异常。
    """
    report: dict = {
        "id": str(snapshot_id or ""), "ok": False, "canceled": False,
        "protection": "", "core": {"ok": True, "message": "无需恢复"},
        "plugins": {"ok": [], "failed": []}, "pip": {"ok": True, "missing": [], "note": "未记录依赖清单"},
        "errors": [], "steps": [],
    }

    def emit(text: str) -> None:
        report["steps"].append(text)
        if progress is not None:
            try:
                progress(text)
            except Exception:  # noqa: BLE001
                pass

    def canceled() -> bool:
        if cancel is None:
            return False
        try:
            return bool(cancel())
        except Exception:  # noqa: BLE001
            return False

    data = load_snapshot(cfg, snapshot_id)
    if not data:
        report["errors"].append("找不到该快照，可能已被自动清理")
        emit("找不到该快照，回滚已取消")
        return report

    git_exe = _git_exe(cfg)
    comfy = _comfy_dir(cfg)
    custom = _custom_dir(cfg)

    if canceled():
        report["canceled"] = True
        return report
    emit("回滚前先保存当前环境…")
    try:
        meta = create_snapshot(cfg, "回滚前保护")
        report["protection"] = str(meta.get("id") or "")
    except Exception as e:  # noqa: BLE001
        print(f"[快照] 回滚前保护快照失败（不阻断回滚）：{e}", file=sys.stderr)
    emit("保护快照已保存，开始恢复内核…")

    if canceled():
        report["canceled"] = True
        return report
    core_commit = str((data.get("core") or {}).get("commit") or "")
    if core_commit and gitops.is_repo(comfy):
        rc, out = gitops.checkout(comfy, core_commit, timeout=90, git_exe=git_exe)
        report["core"] = {"ok": rc == 0, "message": "已恢复内核提交" if rc == 0 else f"内核恢复失败：{out.strip()[:160]}"}
        if rc != 0:
            report["errors"].append("内核提交恢复失败")
        emit("内核恢复" + ("完成" if rc == 0 else "失败（已记入报告）"))
    else:
        report["core"] = {"ok": True, "message": "快照未记录内核提交或内核不是 git 仓库，已跳过"}

    for p in data.get("plugins") or []:
        if canceled():
            report["canceled"] = True
            break
        name = str(p.get("name") or "")
        dir_name = str(p.get("dir_name") or name)
        commit = str(p.get("commit") or "")
        if not name or not dir_name or not commit:
            continue
        emit(f"正在恢复插件 {name}…")
        target = custom / dir_name
        if not gitops.is_repo(target):
            url = str(p.get("url") or "")
            if not url:
                report["plugins"]["failed"].append(f"{name}（目录缺失且无远程地址）")
                report["errors"].append(f"插件 {name} 无法补装")
                continue
            rc, _ = gitops.clone(url, target, depth=0, timeout=300, git_exe=git_exe)
            if rc != 0 or not gitops.is_repo(target):
                report["plugins"]["failed"].append(f"{name}（补装失败）")
                report["errors"].append(f"插件 {name} 补装失败")
                continue
        rc, out = gitops.checkout(target, commit, timeout=90, git_exe=git_exe)
        if rc == 0:
            report["plugins"]["ok"].append(name)
        else:
            report["plugins"]["failed"].append(f"{name}（{out.strip()[:80]}）")
            report["errors"].append(f"插件 {name} 恢复失败")
    emit("插件恢复完成，正在核对依赖清单…")

    if canceled():
        report["canceled"] = True
        return report
    snap_lines = data.get("pip_freeze") or []
    if snap_lines:
        cur_lines, err = _pip_freeze(cfg)
        if err:
            report["pip"] = {"ok": False, "missing": [], "note": f"未能核对依赖：{err}"}
        else:
            def _key(line: str) -> str:
                return re.split(r"[=<>!~\[ ]", str(line), maxsplit=1)[0].strip().lower().replace("_", "-")

            present = {_key(ln) for ln in cur_lines}
            missing = [ln for ln in snap_lines if _key(ln) and _key(ln) not in present]
            report["pip"] = {
                "ok": not missing, "missing": missing[:40],
                "note": "仅核对未自动安装，缺失项已记入报告" if missing else "依赖一致",
            }
        emit("依赖清单核对完成（不会自动联网安装）")

    report["ok"] = not report["canceled"] and not report["errors"]
    emit("已强行终止" if report["canceled"] else "回滚完成" if report["ok"] else "回滚完成，但有部分项目未成功")
    return report


def previous_commits_map(cfg: dict, custom_dir: Path | str | None = None) -> dict[str, str]:
    """返回 {插件目录名: 最近一次更新前的提交}，供表格显示「回退」按钮。

    从最新快照往回找，取第一个与当前 HEAD 不同的提交；当前不存在该插件目录时忽略。
    """
    snaps = list_snapshots(cfg)
    if not snaps:
        return {}
    custom = Path(custom_dir) if custom_dir else _custom_dir(cfg)
    git_exe = _git_exe(cfg)
    cur_cache: dict[str, str] = {}
    out: dict[str, str] = {}
    for snap in snaps:
        data = load_snapshot(cfg, str(snap.get("id") or ""))
        for p in data.get("plugins") or []:
            key = str(p.get("dir_name") or p.get("name") or "")
            commit = str(p.get("commit") or "")
            if not key or not commit or key in out:
                continue
            if key not in cur_cache:
                path = custom / key
                cur_cache[key] = _head(path, git_exe) if gitops.is_repo(path) else ""
            cur = cur_cache[key]
            if cur and not _same_commit(cur, commit):
                out[key] = commit
    return out


def last_commit_before_update(cfg: dict, plugin_path: Path | str) -> str:
    """单个插件上一次更新前的提交；找不到返回 ""（供 E3 单节点回退）。"""
    p = Path(plugin_path)
    try:
        return previous_commits_map(cfg, p.parent).get(p.name, "")
    except Exception:  # noqa: BLE001
        return ""
