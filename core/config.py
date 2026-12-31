"""配置读写与资源路径。"""
from __future__ import annotations

import json
import os
import shutil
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
