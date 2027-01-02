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


_PYTHON_CANDIDATES = (
    "python/python.exe", "python_embeded/python.exe", "python_embedded/python.exe",
    "ComfyUI/venv/Scripts/python.exe", "ComfyUI/.venv/Scripts/python.exe", "venv/Scripts/python.exe",
)


def _is_valid_bundle(path: Path, python_exe: str = "") -> tuple[bool, bool]:
    """返回 (has_main, has_python)：是否含 ComfyUI/main.py 与常见内嵌 Python。"""
    try:
        if not path.is_dir():
            return False, False
        has_main = any((path / n / "main.py").is_file() for n in ("ComfyUI", "comfyui"))
        has_python = any((path / rel).is_file() for rel in _PYTHON_CANDIDATES)
        py = str(python_exe or "").strip()
        if not has_python and py:
            py_path = Path(py)
            has_python = (py_path if py_path.is_absolute() else path / py_path).is_file()
        return has_main, has_python
    except Exception:  # noqa: BLE001
        return False, False


def _fixed_drive_roots() -> list[Path]:
    """仅枚举本地固定盘符根路径，跳过光驱与网络映射盘。"""
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        roots: list[Path] = []
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = f"{letter}:\\"
            try:
                if ctypes.windll.kernel32.GetDriveTypeW(drive) == 3:
                    roots.append(Path(drive))
            except Exception:  # noqa: BLE001
                continue
        return roots
    except Exception:  # noqa: BLE001
        return []


def _norm_path(p: Path | str) -> str:
    try:
        return os.path.normpath(str(p))
    except Exception:  # noqa: BLE001
        return str(p or "")


def auto_detect_bundle_root(current: str, python_exe: str = "", exe_dir: Path | None = None,
                            scan_drives: bool = True) -> str:
    """按优先级定位整合包根目录：exe 所在层级 > 当前有效配置 > 浅层扫描候选目录。"""
    from core.runtime import resolve_bundle_root

    # 优先级 1：随整合包一起解压/移动目录时，绑定 exe 所在目录或其上一层
    try:
        if exe_dir is not None:
            exe_candidates = (exe_dir, exe_dir.parent)
            best_no_py = ""
            for cand in exe_candidates:
                has_main, has_python = _is_valid_bundle(cand, python_exe)
                if has_main and has_python:
                    return _norm_path(cand)
                if has_main and not best_no_py:
                    best_no_py = _norm_path(cand)
            if best_no_py:
                return best_no_py
    except Exception:  # noqa: BLE001
        pass

    # 优先级 2：当前配置已有效则保留规范化后的用户选择
    try:
        resolved = resolve_bundle_root(current, python_exe)
        if resolved and _is_valid_bundle(Path(resolved), python_exe)[0]:
            return _norm_path(resolved)
    except Exception:  # noqa: BLE001
        pass

    # 优先级 3：仅扫描一层直接子目录，避免深层递归拖慢启动
    try:
        scan_roots: list[Path] = []
        if exe_dir is not None:
            scan_roots.append(exe_dir)
        if scan_drives:
            scan_roots.extend(_fixed_drive_roots())
        found: list[tuple[bool, bool, str]] = []
        seen: set[str] = set()
        for root in scan_roots:
            try:
                children = list(root.iterdir())
            except Exception:  # noqa: BLE001
                continue
            for child in children:
                try:
                    key = os.path.normcase(_norm_path(child))
                    if key in seen or not child.is_dir():
                        continue
                    seen.add(key)
                    has_main, has_python = _is_valid_bundle(child, python_exe)
                    if has_main:
                        found.append((has_python, "comfy" in child.name.lower(), _norm_path(child)))
                except Exception:  # noqa: BLE001
                    continue
        if found:
            found.sort(key=lambda x: (not x[0], not x[1], x[2]))
            return found[0][2]
    except Exception:  # noqa: BLE001
        pass

    return _norm_path(current) if current else ""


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
        # 首次导航完成且用户手动清空路径：保持为空，不再自动填回
        keep_empty = cur == "" and bool((d.get("wizard") or {}).get("done", False))
        if not keep_empty:
            from core.runtime import resolve_bundle_root
            py_rel = str(d.get("python_exe") or "")
            if os.environ.get("COMFY_LAUNCHER_CONFIG", "").strip():
                fixed = resolve_bundle_root(cur, py_rel) if cur else ""
            else:
                exe_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None
                fixed = auto_detect_bundle_root(cur, py_rel, exe_dir=exe_dir)
            cur_norm = os.path.normpath(cur).lower() if cur else ""
            if fixed and os.path.normpath(fixed).lower() != cur_norm:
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
