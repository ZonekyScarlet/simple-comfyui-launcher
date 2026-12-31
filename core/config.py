"""配置读写与资源路径。"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent


def resource_path(rel: str) -> Path:
    """兼容源码运行与 PyInstaller 打包后的资源路径。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        p = Path(base) / rel
        if p.exists():
            return p
    return APP_DIR / rel


def _app_data_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "ComfyUILauncher"
    return Path.home() / ".comfyui_launcher"


def _user_config_path() -> Path:
    if getattr(sys, "frozen", False):
        return _app_data_dir() / "config.json"
    return APP_DIR / "config.json"


def _backup_dir(path: Path) -> Path:
    if getattr(sys, "frozen", False):
        return path.parent / "backups"
    return path.parent / "_launcher" / "backups"


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _normalize_root(cfg: dict) -> dict:
    """仅在内存中纠正错层级的整合包路径，不改写磁盘配置。"""
    d = cfg.get("defaults")
    if isinstance(d, dict):
        # 运行环境：defaults.env 为 nvidia|amd|intel，以此对齐 python_exe
        env = str(d.get("env", "") or "").strip().lower()
        if env in ("amd", "intel"):
            envs = d.get("envs")
            rel = str(envs.get(env, "") if isinstance(envs, dict) else "").strip()
            if not rel:
                rel = f"python_{env}\\Scripts\\python.exe"
            d["python_exe"] = rel
        elif env == "nvidia":
            envs = d.get("envs")
            rel = str(envs.get("nvidia", "") if isinstance(envs, dict) else "").strip()
            if rel:
                d["python_exe"] = rel
        cur = str(d.get("comfyui_root") or "")
        if cur:
            from core.runtime import resolve_bundle_root
            fixed = resolve_bundle_root(cur, str(d.get("python_exe") or ""))
            if fixed and os.path.normpath(fixed).lower() != os.path.normpath(cur).lower():
                d["comfyui_root"] = fixed
    return cfg


def load_config() -> dict:
    # 仅供开发/测试：用环境变量指向另一份配置文件
    override = os.environ.get("COMFY_LAUNCHER_CONFIG", "").strip()
    if override and Path(override).exists():
        with open(override, encoding="utf-8") as f:
            return _normalize_root(json.load(f))
    path = resource_path("config.json")
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    # 打包后：内置默认值 + 用户配置；用户配置优先，缺失时兼容 exe 同级旧版 config.json
    if getattr(sys, "frozen", False):
        up = _user_config_path()
        if not up.exists():
            legacy = Path(sys.executable).resolve().parent / "config.json"
            if legacy.exists() and legacy.resolve() != path.resolve():
                up = legacy
        if up.exists() and up.resolve() != path.resolve():
            try:
                with open(up, encoding="utf-8") as f:
                    cfg = _deep_merge(cfg, json.load(f))
            except Exception:
                pass
    return _normalize_root(cfg)


def save_config(cfg: dict) -> Path:
    path = _user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        bdir = _backup_dir(path)
        bdir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        try:
            shutil.copy2(path, bdir / f"config_{stamp}.json.bak")
            backups = sorted(
                bdir.glob("config_*.json.bak"),
                key=lambda p: (p.name, p.stat().st_mtime),
                reverse=True,
            )
            for old in backups[10:]:
                try:
                    old.unlink()
                except Exception:
                    pass
        except Exception:
            pass
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def runtime_dir(cfg: dict) -> Path:
    """运行期数据目录：<ComfyUI 根目录>/_launcher。"""
    root = Path(cfg.get("defaults", {}).get("comfyui_root", ""))
    d = root / "_launcher"
    return d


def _on_rm_error(func, path, _exc_info) -> None:
    """Windows 只读文件删除失败时先去掉只读属性再重试。"""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def launcher_data_paths(cfg: dict) -> list[Path]:
    """列出「一键清理配置」会清理的启动器自身数据路径（去重，仅返回当前存在的项）。"""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(_app_data_dir())
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend([
            exe_dir / "config.json",
            exe_dir / "_launcher",
            exe_dir / "launcher_update.bat",
        ])
    root_s = str((cfg.get("defaults") or {}).get("comfyui_root", "") or "").strip()
    if root_s:
        root = Path(root_s)
        candidates.extend([
            root / "_launcher",
            root / "launcher_error.json",
        ])
    out: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        try:
            key = os.path.normcase(os.path.normpath(str(p)))
        except Exception:  # noqa: BLE001
            continue
        if key in seen:
            continue
        seen.add(key)
        try:
            if p.exists() or p.is_symlink():
                out.append(p)
        except Exception:  # noqa: BLE001
            continue
    return out


def cleanup_launcher_data(cfg: dict) -> dict:
    """清理启动器自身配置与运行数据（绝不触碰 ComfyUI 本体、模型、插件或工作流）。"""
    removed: list[str] = []
    failed: list[str] = []
    for p in launcher_data_paths(cfg):
        try:
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p, onerror=_on_rm_error)
            else:
                try:
                    os.chmod(p, stat.S_IWRITE)
                except Exception:  # noqa: BLE001
                    pass
                p.unlink()
            removed.append(str(p))
        except Exception:  # noqa: BLE001
            failed.append(str(p))
    return {"removed": removed, "failed": failed}
