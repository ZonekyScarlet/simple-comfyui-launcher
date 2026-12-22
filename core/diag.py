"""后台诊断与运行状态：launcher_error.json、env.json、state.json。

约定（详见 docs 与原方案第十节）：
- 启动失败：写 <ComfyUI 根目录>/launcher_error.json，同时存 _launcher/error/<时间戳>.json
- 启动成功：删除根目录 launcher_error.json（历史档保留）
- Agent 只要读 ComfyUI 根目录即可发现报错并处理
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

from core import runtime
from core.config import APP_DIR

ERROR_FILE = "launcher_error.json"


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _ensure_root(cfg: dict) -> Path:
    """优先 ComfyUI 根目录；根目录不存在时退回程序目录，保证报告仍可落盘。"""
    root = Path(cfg.get("defaults", {}).get("comfyui_root", ""))
    if str(root) and root.exists():
        return root
    return APP_DIR


def _launcher_dir(cfg: dict, create: bool = True) -> Path:
    d = _ensure_root(cfg) / "_launcher"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def classify_error(text: str) -> tuple[str, str]:
    """从日志文本里识别错误类型与关键行。"""
    text = text or ""
    patterns = [
        ("ModuleNotFoundError", r"ModuleNotFoundError\s*:.*"),
        ("ImportError", r"ImportError\s*:.*"),
        ("CUDAOutOfMemory", r"(CUDA out of memory|OutOfMemoryError).*"),
        ("PortInUse", r"(WinError 10048|Address already in use|address already in use|端口.*占用).*"),
        ("CudaNotAvailable", r"(Torch not compiled with CUDA|CUDA is not available|CUDA not available).*"),
        ("FileNotFoundError", r"FileNotFoundError\s*:.*"),
        ("PermissionError", r"PermissionError\s*:.*"),
        ("NetworkError", r"(ConnectionError|TimeoutError|SSLError|HTTPError|Read timed out).*"),
    ]
    for etype, pat in patterns:
        m = re.search(pat, text, re.I)
        if m:
            return etype, m.group(0).strip()[:300]
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return "UnknownError", (lines[-1][:300] if lines else "")


def _find_tool(cfg: dict, name: str) -> str:
    root = Path(cfg.get("defaults", {}).get("comfyui_root", ""))
    if name == "git":
        cands = [root / "git" / "cmd" / "git.exe", root / "git" / "bin" / "git.exe"]
        w = shutil.which("git")
    elif name == "ffmpeg":
        cands = [root / "ffmpeg" / "bin" / "ffmpeg.exe", root / "ffmpeg" / "ffmpeg.exe"]
        w = shutil.which("ffmpeg")
    else:
        return ""
    for p in cands:
        if p.exists():
            return str(p)
    return w or ""


def build_env_snapshot(cfg: dict, gpu: dict | None = None) -> dict:
    gpus = [gpu] if gpu else runtime.detect_gpus()
    g = next((x for x in gpus if x and x.get("vram_mb")), gpus[0] if gpus else None)
    torch_info = runtime.detect_torch(cfg)
    return {
        "torch": torch_info.get("version", ""),
        "cuda": torch_info.get("cuda", ""),
        "cuda_available": bool(torch_info.get("available")),
        "gpu": (g or {}).get("name", ""),
        "vram_mb": (g or {}).get("vram_mb"),
        "python": str(runtime.comfy_python(cfg)),
        "port": int(cfg.get("defaults", {}).get("port", 8188)),
    }


def write_error_report(
    cfg: dict,
    stage: str,
    exit_code: int | None,
    logs: list[str] | str,
    cmd: str = "",
    message: str | None = None,
    gpu: dict | None = None,
) -> dict:
    """写诊断报告：根目录 launcher_error.json + 历史档。返回报告 dict。"""
    if isinstance(logs, str):
        log_lines = logs.splitlines()
    else:
        log_lines = [str(x) for x in (logs or [])]
    if message:
        log_lines = log_lines + [message]
    text = "\n".join(log_lines)
    error_type, error_line = classify_error(text)

    root = _ensure_root(cfg)
    err_dir = _launcher_dir(cfg) / "error"
    err_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y-%m-%d_%H%M%S")
    hist_name = f"{ts}.json"
    hist_path = err_dir / hist_name
    # 同一秒重复写时避免覆盖
    n = 1
    while hist_path.exists():
        hist_name = f"{ts}_{n}.json"
        hist_path = err_dir / hist_name
        n += 1

    report = {
        "schema": 1,
        "time": _now_iso(),
        "status": "pending",
        "stage": stage,
        "exit_code": exit_code,
        "error_type": error_type,
        "error_line": error_line,
        "last_logs": log_lines[-80:],
        "report_file": f"_launcher/error/{hist_name}",
        "env": build_env_snapshot(cfg, gpu),
        "cmd": cmd,
        "recent_changes": [],
    }
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    try:
        hist_path.write_text(payload, encoding="utf-8")
        (root / ERROR_FILE).write_text(payload, encoding="utf-8")
    except Exception:
        pass
    return report


def clear_error_report(cfg: dict) -> None:
    """启动成功时删除根目录 launcher_error.json（历史档保留）。"""
    try:
        p = _ensure_root(cfg) / ERROR_FILE
        if p.exists():
            p.unlink()
    except Exception:
        pass


def write_env_json(cfg: dict, gpu: dict | None = None) -> None:
    """导出环境描述文件 _launcher/env.json 与隐藏的 env.cmd，供 Agent / 人工使用。"""
    d = cfg.get("defaults", {})
    root = Path(d.get("comfyui_root", ""))
    if not root.exists():
        return
    ld = _launcher_dir(cfg)
    mirrors = d.get("mirrors", {})
    env_map = {}
    if mirrors.get("pypi"):
        env_map["PIP_INDEX_URL"] = mirrors["pypi"]
    if mirrors.get("huggingface"):
        env_map["HF_ENDPOINT"] = mirrors["huggingface"]
    data = {
        "schema": 1,
        "updated_at": _now_iso(),
        "root": str(root),
        "python": str(runtime.comfy_python(cfg)),
        "git": _find_tool(cfg, "git"),
        "ffmpeg": _find_tool(cfg, "ffmpeg"),
        "port": int(d.get("port", 8188)),
        "listen": d.get("listen", "127.0.0.1"),
        "env": env_map,
    }
    try:
        (ld / "env.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        lines = ["@echo off", "rem launcher env (hidden helper)", f'set "COMFY_ROOT={root}"']
        if data["python"]:
            lines.append(f'set "LAUNCHER_PYTHON={data["python"]}"')
        if data["git"]:
            lines.append(f'set "PATH={Path(data["git"]).parent};%PATH%"')
        if data["ffmpeg"]:
            lines.append(f'set "PATH={Path(data["ffmpeg"]).parent};%PATH%"')
        for k, v in env_map.items():
            lines.append(f'set "{k}={v}"')
        lines.append("cmd /k")
        (ld / "env.cmd").write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    except Exception:
        pass


# ---------------- 状态文件 state.json（供 CLI / Agent 读取） ----------------

def state_path(cfg: dict) -> Path:
    return _launcher_dir(cfg, create=False) / "state.json"


def read_state(cfg: dict) -> dict:
    p = state_path(cfg)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_state(cfg: dict, state: str, pid: int | None = None, error_hint: str = "") -> None:
    d = cfg.get("defaults", {})
    port = int(d.get("port", 8188))
    try:
        _launcher_dir(cfg).mkdir(parents=True, exist_ok=True)
        data = {
            "state": state,
            "pid": pid,
            "port": port,
            "url": f"http://127.0.0.1:{port}",
            "error_hint": error_hint,
            "updated_at": _now_iso(),
        }
        state_path(cfg).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def base_info() -> dict:
    return {"platform": platform.platform(), "launcher": str(APP_DIR)}
