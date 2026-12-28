"""运行环境（NVIDIA / AMD / Intel）定义、创建与切换。

约定：
- NVIDIA 环境沿用整合包自带 `python/`（默认环境，不新建）。
- AMD / Intel 环境在整合包根目录下新建独立 venv：`python_amd/`、`python_intel/`，
  用整合包自带 python 创建并继承其已安装依赖（--system-site-packages），
  再覆盖安装对应厂商的 PyTorch 轮子。
- 配置：`defaults.env`（nvidia|amd|intel）与 `defaults.envs`
  （每种环境各自的 python_exe 相对路径）。
- 轮子下载走多连接断点续传（core.downloader.DownloadManager），
  下载到 `<root>/_launcher/wheels/` 本地缓存后 pip 只装本地文件；
  pip 安装自带 --retries/--timeout 与外层重试，网络波动后可续传重来。
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from core import downloader, runtime

# 环境标识 -> 下拉框展示名
ENV_LABELS = {
    "nvidia": "NVIDIA 显卡（推荐）",
    "amd": "AMD 显卡",
    "intel": "Intel 显卡",
}

# 每种环境的独立 venv 目录名（相对整合包根目录）
ENV_DIRS = {
    "amd": "python_amd",
    "intel": "python_intel",
}

# 切换代价：一句话说明（用户要求只保留一句）
ENV_WARNINGS = {
    "amd": "切换到 AMD 环境后，SageAttention、xformers、flash-attn 等 N 卡专属加速功能将无法使用。",
    "intel": "切换到 Intel 环境后，SageAttention、xformers、flash-attn 等 N 卡专属加速功能将无法使用。",
}

# ---------- 各环境的 PyTorch 安装参数 ----------
# NVIDIA 沿用「版本切换 → PyTorch 环境」页按 CUDA 版本安装，这里不处理。
_ROCM_BASE = "https://repo.radeon.com/rocm/windows/rocm-rel-7.2.1"
_ROCM_SDK = (
    f"{_ROCM_BASE}/rocm_sdk_core-7.2.1-py3-none-win_amd64.whl",
    f"{_ROCM_BASE}/rocm_sdk_devel-7.2.1-py3-none-win_amd64.whl",
    f"{_ROCM_BASE}/rocm_sdk_libraries_custom-7.2.1-py3-none-win_amd64.whl",
    f"{_ROCM_BASE}/rocm-7.2.1.tar.gz",
)
_ROCM_TORCH = (
    f"{_ROCM_BASE}/torch-2.9.1%2Brocm7.2.1-cp312-cp312-win_amd64.whl",
    f"{_ROCM_BASE}/torchvision-0.24.1%2Brocm7.2.1-cp312-cp312-win_amd64.whl",
    f"{_ROCM_BASE}/torchaudio-2.9.1%2Brocm7.2.1-cp312-cp312-win_amd64.whl",
)
_INTEL_INDEX = "https://download.pytorch.org/whl/xpu"
_INTEL_PKGS = ("torch", "torchvision", "torchaudio")

_PIP_RETRIES = 3          # pip 外层重试次数
_PIP_BACKOFF = 3.0        # 重试间隔基数（秒，逐次递增）
_PIP_ARGS = ["--retries", "5", "--timeout", "60"]


def current_env(cfg: dict) -> str:
    """当前生效的运行环境（nvidia|amd|intel），默认 nvidia。"""
    d = cfg.get("defaults", {}) or {}
    env = str(d.get("env", "") or "").strip().lower()
    return env if env in ENV_LABELS else "nvidia"


def env_python_rel(cfg: dict, env: str) -> str:
    """某环境使用的 python_exe（相对整合包根目录）。"""
    d = cfg.get("defaults", {}) or {}
    envs = d.get("envs")
    if isinstance(envs, dict):
        rel = str(envs.get(env, "") or "").strip()
        if rel:
            return rel
    if env in ENV_DIRS:
        return f"{ENV_DIRS[env]}\\Scripts\\python.exe"
    # nvidia 环境固定为整合包自带 python，不能沿用当前 python_exe
    return "python\\python.exe"


def env_python_path(cfg: dict, env: str) -> Path:
    """某环境 python 的绝对路径（未创建时也返回预期路径）。"""
    root = Path(str((cfg.get("defaults", {}) or {}).get("comfyui_root", "") or ""))
    rel = Path(env_python_rel(cfg, env))
    return rel if rel.is_absolute() else root / rel


def env_exists(cfg: dict, env: str) -> bool:
    """该环境的 python 是否已就绪。"""
    return env_python_path(cfg, env).is_file()


def set_active_env(cfg: dict, env: str) -> None:
    """把配置切到指定环境：写 defaults.env 与 defaults.python_exe。"""
    d = cfg.setdefault("defaults", {})
    env = env if env in ENV_LABELS else "nvidia"
    d["env"] = env
    rel = env_python_rel(cfg, env)
    envs = d.get("envs")
    if not isinstance(envs, dict):
        envs = {}
    envs[env] = rel
    d["envs"] = envs
    d["python_exe"] = rel


def torch_state(cfg: dict, env: str) -> dict:
    """检测指定环境的 torch 状态（复用 runtime.detect_torch）。"""
    py = env_python_path(cfg, env)
    if not py.is_file():
        return {"version": "", "available": False, "missing": True}
    fake_cfg = {"defaults": {"comfyui_root": (cfg.get("defaults", {}) or {}).get("comfyui_root", ""),
                             "python_exe": env_python_rel(cfg, env)}}
    try:
        r = runtime.detect_torch(fake_cfg)
    except Exception:  # noqa: BLE001
        r = {}
    return {
        "version": str(r.get("version") or ""),
        "available": bool(r.get("available")),
        "missing": False,
        "error": str(r.get("error") or ""),
    }


# ---------- 轮子缓存目录 ----------
def wheels_dir(cfg: dict) -> Path:
    """本地轮子缓存目录：<root>/_launcher/wheels。"""
    root = Path(str((cfg.get("defaults", {}) or {}).get("comfyui_root", "") or ""))
    return root / "_launcher" / "wheels"


def _filename_from_url(url: str) -> str:
    """从 URL 取文件名（去掉 query，保留原编码解开后的名字）。"""
    name = url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    try:
        from urllib.parse import unquote
        name = unquote(name)
    except Exception:  # noqa: BLE001
        pass
    return name or "download.bin"


def _download_wheel(url: str, dest_dir: Path, holder: dict) -> tuple[Path | None, str]:
    """用 DownloadManager（多连接断点续传）下载单个轮子到本地缓存。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = _filename_from_url(url)
    dest = dest_dir / name
    if dest.is_file() and dest.stat().st_size > 0:
        return dest, ""
    dm = downloader.DownloadManager(default_connections=4)
    task_id = dm.enqueue(url, dest, sha256=None, connections=4)
    holder["dl"] = dm
    holder["dl_task"] = task_id
    deadline = time.time() + 3600 * 3   # 3 小时上限
    while time.time() < deadline:
        if holder.get("canceled"):
            dm.cancel(task_id)
            return None, "已取消"
        snaps = dm.observe()
        snap = next((s for s in snaps if s.get("id") == task_id), None)
        if snap is None:
            return None, "下载任务丢失"
        st = snap.get("status")
        if st == "done":
            return dest, ""
        if st in ("error", "canceled"):
            return None, str(snap.get("error") or "下载失败")
        # 进度写回 holder 供 UI 轮询
        holder["last"] = (
            f"下载 {name}：{snap.get('progress', 0):.0f}%  "
            f"{snap.get('speed', 0) / 1024 / 1024:.1f}MB/s"
        )
        holder["dl_progress"] = snap.get("progress", 0)
        time.sleep(0.3)
    dm.cancel(task_id)
    return None, "下载超时"


def _pip_install(py: Path, args: list[str], holder: dict, label: str = "") -> tuple[int, str]:
    """执行一次 pip 安装（带 --retries/--timeout，失败自动重试）。"""
    base = [
        str(py), "-m", "pip", "install",
        "--disable-pip-version-check",
        *_PIP_ARGS,
        *args,
    ]

    def _run_once() -> tuple[int, str]:
        try:
            p = subprocess.Popen(
                base, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            holder["proc"] = p
            text = ""
            assert p.stdout is not None
            for line in p.stdout:
                text += line
                holder["last"] = line.rstrip()[:200]
                if holder.get("canceled"):
                    try:
                        p.kill()
                    except Exception:  # noqa: BLE001
                        pass
            rc = p.wait()
            holder["proc"] = None
            return rc, text
        except Exception as e:  # noqa: BLE001
            holder["proc"] = None
            return 1, str(e)

    last_text = ""
    for attempt in range(1, _PIP_RETRIES + 1):
        holder["last"] = f"{label}（第 {attempt}/{_PIP_RETRIES} 次）"
        rc, text = _run_once()
        last_text = text
        if rc == 0:
            return 0, text
        if holder.get("canceled"):
            return 1, text
        if attempt < _PIP_RETRIES:
            holder["last"] = f"{label}失败，{int(_PIP_BACKOFF * attempt)} 秒后重试…"
            time.sleep(_PIP_BACKOFF * attempt)
    return 1, last_text


def create_env(cfg: dict, env: str, holder: dict | None = None) -> dict:
    """创建指定环境的独立 venv 并安装对应厂商的 PyTorch。

    holder 记录子进程、下载进度与最新输出（供 UI 展示/终止）。
    返回 {"ok": bool, "error": str, "out": str}。
    """
    env = env if env in ENV_LABELS else "nvidia"
    holder = holder if isinstance(holder, dict) else {}

    if env == "nvidia":
        return {"ok": True, "error": "", "out": ""}

    d = cfg.get("defaults", {}) or {}
    root = Path(str(d.get("comfyui_root", "") or ""))
    base_py = root / str(d.get("python_exe", "python\\python.exe") or "python\\python.exe")
    if not base_py.is_file():
        base_py = root / "python" / "python.exe"
    if not base_py.is_file():
        return {"ok": False, "error": "找不到整合包自带 python，无法创建独立环境", "out": ""}

    env_dir = root / ENV_DIRS.get(env, f"python_{env}")
    py = env_dir / "Scripts" / "python.exe"
    if not py.is_file():
        holder["last"] = "正在创建独立环境…"
        try:
            r = subprocess.run(
                [str(base_py), "-m", "venv", str(env_dir), "--system-site-packages"],
                capture_output=True, text=True, timeout=600,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            ok = r.returncode == 0 and py.is_file()
            out_text = (r.stdout or "") + (r.stderr or "")
        except Exception as e:  # noqa: BLE001
            ok, out_text = False, str(e)
        if not ok:
            return {"ok": False, "error": f"创建独立环境失败：{out_text[-300:]}", "out": out_text}

    wheel_cache = wheels_dir(cfg)

    def _install_from_urls(urls: tuple[str, ...], label: str) -> tuple[bool, str, str]:
        """先把每个轮子断点续传下载到本地缓存，再一次性 pip 装本地文件。"""
        local_files: list[str] = []
        for url in urls:
            fname = _filename_from_url(url)
            dest = wheel_cache / fname
            # 已完成文件直接复用（支持上次下载成功、本次安装失败后的快速重试）
            if not (dest.is_file() and dest.stat().st_size > 0):
                holder["last"] = f"准备下载 {fname}…"
                path, err = _download_wheel(url, wheel_cache, holder)
                if path is None:
                    return False, "", f"{label}下载失败：{err}"
            local_files.append(str(dest))
        holder["last"] = f"正在安装 {label}（本地文件）…"
        rc, text = _pip_install(py, local_files, holder, label=f"安装 {label}")
        if rc != 0:
            return False, text, f"{label}安装失败"
        return True, text, ""

    if env == "amd":
        ok, text, err = _install_from_urls(_ROCM_SDK, "ROCm 运行时")
        if not ok:
            return {"ok": False, "error": err, "out": text}
        ok, text2, err2 = _install_from_urls(_ROCM_TORCH, "AMD 版 PyTorch")
        if not ok:
            return {"ok": False, "error": err2, "out": text2}
        return {"ok": True, "error": "", "out": text2}

    if env == "intel":
        # Intel 轮子文件名需从 XPU 索引解析，直接用 pip（已带重试与缓存目录）
        holder["last"] = "正在安装 Intel 版 PyTorch…"
        cache_dir = wheel_cache / "_pip_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        args = [
            "--index-url", _INTEL_INDEX,
            "--cache-dir", str(cache_dir),
            *_INTEL_PKGS,
        ]
        rc, text = _pip_install(py, args, holder, label="安装 Intel 版 PyTorch")
        if rc != 0:
            return {"ok": False, "error": "Intel 版 PyTorch 安装失败", "out": text}
        return {"ok": True, "error": "", "out": text}

    return {"ok": False, "error": "未知环境", "out": ""}


# ---------- 轮子文件名校验（供测试/调试） ----------
def wheel_filenames(urls: tuple[str, ...]) -> list[str]:
    return [_filename_from_url(u) for u in urls]


__all__ = [
    "ENV_LABELS", "ENV_DIRS", "ENV_WARNINGS", "current_env", "env_python_rel",
    "env_python_path", "env_exists", "set_active_env", "torch_state",
    "wheels_dir", "create_env", "wheel_filenames",
]
