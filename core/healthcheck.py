"""启动预检与一键修复（E5）：轻量、只读、不依赖 Qt。

run_preflight 返回 [{key, ok, message, fix}]；apply_fix 返回 (是否修复成功, 中文说明)。
耗时任务由调用方放进 core.bg.Bg；本模块只做本地文件、socket 与磁盘容量检查。
"""
from __future__ import annotations

import shutil
import socket
from pathlib import Path

from core import runtime

MIN_FREE_GB = 2.0
_FIX_LABELS = {
    "python": "修正 Python 路径",
    "main": "检查整合包路径",
    "port": "换空闲端口",
    "deps": "提示跳转重装依赖",
    "disk": "清理磁盘空间",
}


def _defaults(cfg: dict) -> dict:
    return (cfg or {}).get("defaults", {}) or {}


def _root(cfg: dict) -> Path:
    return Path(str(_defaults(cfg).get("comfyui_root") or ""))


def enabled(cfg: dict) -> bool:
    """defaults.healthcheck.enabled 开关，缺省开启。"""
    try:
        return bool(_defaults(cfg).get("healthcheck", {}).get("enabled", True))
    except Exception:  # noqa: BLE001
        return True


def _item(key: str, ok: bool, message: str) -> dict:
    return {"key": key, "ok": bool(ok), "message": message, "fix": "" if ok else _FIX_LABELS.get(key, "请助手协助处理")}


def _port_in_use(host: str, port: int) -> bool:
    """bind 探测 + 本地连接探测：任一失败/成功即视为端口已被占用。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, port))
    except (OSError, ValueError):
        return True
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except (OSError, ValueError):
        return False


def _find_free_port(host: str, start: int) -> int:
    for p in range(start + 1, start + 51):
        if not _port_in_use(host, p):
            return p
    return 0


def _python_candidates(cfg: dict) -> list[Path]:
    root = _root(cfg)
    cands = [
        root / "python" / "python.exe",
        root / "python_embeded" / "python.exe",
        root / "python_embedded" / "python.exe",
        root / "ComfyUI" / "venv" / "Scripts" / "python.exe",
        root / "ComfyUI" / ".venv" / "Scripts" / "python.exe",
        root / "venv" / "Scripts" / "python.exe",
    ]
    try:
        for p in sorted(root.glob("python*/python.exe")):
            if p not in cands:
                cands.append(p)
    except Exception:  # noqa: BLE001
        pass
    return cands


def run_preflight(cfg: dict) -> list[dict]:
    """启动前检查：Python 解释器 / main.py / 端口 / 关键依赖 / 磁盘空间。"""
    d = _defaults(cfg)
    root = _root(cfg)
    items: list[dict] = []

    try:
        py = runtime.comfy_python(cfg)
        items.append(_item(
            "python", py.is_file(),
            f"Python 解释器正常：{py}" if py.is_file() else f"找不到 Python 解释器：{py}，启动会失败",
        ))
    except Exception as e:  # noqa: BLE001
        items.append(_item("python", False, f"Python 解释器检查失败：{e}"))

    try:
        main_py = root / "ComfyUI" / "main.py"
        items.append(_item(
            "main", main_py.is_file(),
            "ComfyUI 主程序存在" if main_py.is_file() else f"找不到 ComfyUI/main.py：{main_py}，请检查整合包路径",
        ))
    except Exception as e:  # noqa: BLE001
        items.append(_item("main", False, f"主程序检查失败：{e}"))

    try:
        port = int(d.get("port", 8188) or 8188)
        listen = str(d.get("listen", "127.0.0.1") or "127.0.0.1")
        in_use = _port_in_use(listen, port)
        items.append(_item(
            "port", not in_use,
            f"端口 {port} 可用" if not in_use else f"端口 {port} 已被占用，可能有另一个 ComfyUI 正在运行",
        ))
    except Exception as e:  # noqa: BLE001
        items.append(_item("port", False, f"端口检查失败：{e}"))

    try:
        deps = runtime.check_dependencies(cfg)
        missing = [name for name, ok, _detail in deps if not ok and name != "FFmpeg"]
        optional = [name for name, ok, _detail in deps if not ok and name == "FFmpeg"]
        msg = "关键依赖齐全" if not missing else "缺少关键依赖：" + "、".join(missing)
        if optional:
            msg += "；FFmpeg 未找到（仅视频工作流需要）"
        items.append(_item("deps", not missing, msg))
    except Exception as e:  # noqa: BLE001
        items.append(_item("deps", False, f"依赖检查失败：{e}"))

    try:
        target = root if root.exists() else Path.cwd()
        usage = shutil.disk_usage(str(target))
        free_gb = usage.free / (1024 ** 3)
        items.append(_item(
            "disk", free_gb >= MIN_FREE_GB,
            f"可用空间 {free_gb:.1f} GB" if free_gb >= MIN_FREE_GB
            else f"磁盘可用空间仅 {free_gb:.1f} GB（建议至少 {MIN_FREE_GB:.0f} GB），请清理后再启动",
        ))
    except Exception as e:  # noqa: BLE001
        items.append(_item("disk", False, f"磁盘空间检查失败：{e}"))

    return items


def apply_fix(cfg: dict, key: str) -> tuple[bool, str]:
    """一键修复。只改内存中的 cfg（app.config 与 app.proc.cfg 为同一 dict），不落盘配置文件。

    key 可以是 run_preflight 的 key，也可以是该项目的 fix 文案。
    """
    k = str(key or "").strip()
    for real, label in _FIX_LABELS.items():
        if k == label:
            k = real
            break
    d = _defaults(cfg)
    if k == "python":
        root = _root(cfg)
        for cand in _python_candidates(cfg):
            try:
                if not cand.is_file():
                    continue
                rel = str(cand.relative_to(root)) if root and root.exists() else str(cand)
                d["python_exe"] = rel
                return True, f"已把 Python 路径修正为 {cand}"
            except Exception:  # noqa: BLE001
                continue
        return False, "整合包内没有找到可用的 python.exe，请把 launcher_error.json 交给助手协助处理"
    if k == "port":
        try:
            cur = int(d.get("port", 8188) or 8188)
            listen = str(d.get("listen", "127.0.0.1") or "127.0.0.1")
            free = _find_free_port(listen, cur)
            if not free:
                return False, f"在 {cur + 1}~{cur + 50} 范围内没有空闲端口，请让助手协助处理"
            d["port"] = free
            return True, f"端口已改为空闲的 {free}（如已运行 ComfyUI，请重启后生效）"
        except Exception as e:  # noqa: BLE001
            return False, f"换端口失败：{e}"
    if k == "deps":
        return False, "关键依赖需要联网重装：请到左侧「高级设置」页点击「重装依赖」，或把 launcher_error.json 交给助手协助处理"
    if k == "main":
        return False, f"请检查整合包路径 {_root(cfg)} 下是否有 ComfyUI\\main.py，或到「高级设置」重新选择整合包目录"
    if k == "disk":
        return False, f"请清理整合包所在磁盘，至少保留 {MIN_FREE_GB:.0f} GB 可用空间后再启动"
    return False, "该项暂不支持自动修复，请把 launcher_error.json 交给助手协助处理"


def failed_items(items: list[dict]) -> list[dict]:
    return [it for it in (items or []) if isinstance(it, dict) and not it.get("ok")]
