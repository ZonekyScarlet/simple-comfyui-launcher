"""运行时能力：硬件检测与自动启动参数（不依赖 Qt，便于测试）。"""
from __future__ import annotations

import ctypes
import json
import os
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

VRAM_MODES = [
    ("auto", "自动（按显存检测）"),
    ("highvram", "highvram"),
    ("normalvram", "normalvram"),
    ("lowvram", "lowvram"),
    ("novram", "novram"),
    ("gpu-only", "gpu-only"),
]

CROSS_MODES = [
    ("auto", "自动（PyTorch SDP）"),
    ("sage", "SageAttention"),
    ("split", "旧版 Split"),
    ("subquad", "Sub-Quadratic"),
    ("disabled", "关闭 Cross-Attention"),
]

PREC_MODES = [
    ("auto", "自动（跟随 ComfyUI 默认）"),
    ("fp32", "FP32"),
    ("fp16", "FP16"),
    ("bf16", "BF16"),
    ("fp8", "FP8"),
]

# 采样预览方式：auto 不传参（跟随 ComfyUI 默认）
PREVIEW_MODES = [
    ("auto", "自动（推荐）"),
    ("none", "关闭"),
    ("taesd", "快速（TAESD）"),
]

_PREVIEW_FLAGS = {
    "auto": [],
    "none": ["--preview-method", "none"],
    "taesd": ["--preview-method", "taesd"],
}

_VRAM_FLAG_LABEL = {
    "": "normalvram（默认）",
    "--highvram": "highvram",
    "--lowvram": "lowvram",
    "--novram": "novram",
    "--gpu-only": "gpu-only",
}


def _run(cmd: list[str], timeout: int = 10, env: dict | None = None):
    try:
        p = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            creationflags=CREATE_NO_WINDOW, env=env,
            encoding="utf-8", errors="replace",
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def detect_gpus() -> list[dict]:
    """返回 [{'index': 0, 'name': 'RTX ...', 'vram_mb': 16376}]；失败返回空列表。"""
    rc, out = _run(
        ["nvidia-smi", "--query-gpu=index,name,memory.total", "--format=csv,noheader,nounits"],
        timeout=5,
    )
    gpus: list[dict] = []
    if rc == 0:
        for line in out.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 3 and parts[0].isdigit():
                try:
                    gpus.append({"index": int(parts[0]), "name": parts[1], "vram_mb": int(float(parts[2]))})
                except ValueError:
                    continue
    if gpus:
        return gpus
    # 兜底：只认显卡名（无显存数据）
    rc, out = _run(
        ["powershell", "-NoProfile", "-Command",
         "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
        timeout=8,
    )
    if rc == 0:
        for i, line in enumerate(ln for ln in (x.strip() for x in out.splitlines()) if ln):
            gpus.append({"index": i, "name": line, "vram_mb": None})
    return gpus


def detect_gpu_vendor() -> str:
    """探测本机显卡厂商：nvidia / amd / intel / cpu（按显卡名判断）。"""
    gpus = detect_gpus()
    for g in gpus:
        name = str(g.get("name") or "").upper()
        if any(k in name for k in ("NVIDIA", "GEFORCE", "RTX", "GTX", "QUADRO", "TESLA", "TITAN")):
            return "nvidia"
    for g in gpus:
        name = str(g.get("name") or "").upper()
        if any(k in name for k in ("AMD", "RADEON", "ATI")):
            return "amd"
    for g in gpus:
        name = str(g.get("name") or "").upper()
        if any(k in name for k in ("INTEL", "ARC", "IRIS", "UHD")):
            return "intel"
    return "cpu"


def vram_flag_for(vram_mb: int | None) -> str:
    """显存档位自动映射：>=12G 默认 normalvram（不传参）；6-11G lowvram；<6G novram。"""
    if not vram_mb:
        return ""
    gb = vram_mb / 1024.0
    if gb >= 12:
        return ""
    if gb >= 6:
        return "--lowvram"
    return "--novram"


def vram_flag_label(flag: str) -> str:
    return _VRAM_FLAG_LABEL.get(flag, flag)


def resolve_vram(cfg: dict, gpu: dict | None) -> str:
    mode = str(cfg.get("defaults", {}).get("vram_mode", "auto")).lower()
    if mode == "auto":
        return vram_flag_for((gpu or {}).get("vram_mb"))
    return {
        "highvram": "--highvram", "normalvram": "", "lowvram": "--lowvram",
        "novram": "--novram", "gpu-only": "--gpu-only",
    }.get(mode, "")


def resolve_cross(cfg: dict) -> str:
    mode = str(cfg.get("defaults", {}).get("cross_attn", "auto")).lower()
    # SageAttention 仅 NVIDIA CUDA 可用；AMD/Intel 环境自动退回默认注意力
    env = str((cfg.get("defaults", {}) or {}).get("env", "") or "").lower()
    if mode == "sage" and env in ("amd", "intel"):
        return ""
    return {
        "auto": "", "sage": "--use-sage-attention", "split": "--use-split-cross-attention",
        "subquad": "--use-quad-cross-attention", "disabled": "--disable-cross-attention",
    }.get(mode, "")


def resolve_prec(cfg: dict) -> str:
    mode = str(cfg.get("defaults", {}).get("prec_mode", "auto")).lower()
    return {
        "auto": "", "fp32": "--force-fp32", "fp16": "--force-fp16",
        "bf16": "--bf16-unet", "fp8": "--fp8_e4m3fn-unet",
    }.get(mode, "")


def resolve_preview(cfg: dict) -> list[str]:
    """采样预览参数：auto 不传参；none -> --preview-method none；taesd -> --preview-method taesd。"""
    mode = str(cfg.get("defaults", {}).get("preview_method", "auto") or "auto").strip().lower()
    return list(_PREVIEW_FLAGS.get(mode, []))


def resolve_gpu_args(cfg: dict) -> list[str]:
    """GPU 选择：仅 cpu 追加 --cpu；auto / 显卡索引只记录，不改多卡环境变量。"""
    dev = str(cfg.get("defaults", {}).get("gpu_device", "auto") or "auto").strip().lower()
    if dev == "cpu":
        return ["--cpu"]
    return []


def split_extra(extra: str) -> list[str]:
    extra = (extra or "").strip()
    if not extra:
        return []
    try:
        return shlex.split(extra)
    except ValueError:
        return extra.split()


def build_args(cfg: dict, gpu: dict | None = None) -> list[str]:
    d = cfg.get("defaults", {})
    port = int(d.get("port", 8188))
    listen = d.get("listen", "127.0.0.1")
    args = ["-s", "ComfyUI/main.py", "--port", str(port)]
    if listen:
        args += ["--listen", listen]
    args += resolve_gpu_args(cfg)
    for flag in (resolve_vram(cfg, gpu), resolve_cross(cfg), resolve_prec(cfg)):
        if flag:
            args.append(flag)
    args += split_extra(d.get("extra_args", ""))
    args += resolve_preview(cfg)
    from core import accel  # 函数内延迟导入，避免与 core.runtime 循环依赖
    args += accel.enabled_args(cfg)
    return args


def comfy_python(cfg: dict) -> Path:
    d = cfg.get("defaults", {})
    root = Path(d.get("comfyui_root", ""))
    py = Path(d.get("python_exe", "python\\python.exe"))
    return py if py.is_absolute() else root / py


def resolve_bundle_root(path: str, python_exe: str = "") -> str:
    """在当前目录与上一层中自动定位整合包根目录（ComfyUI/main.py + Python）。"""
    original = os.path.normpath(str(path or ""))
    if not original:
        return ""
    try:
        base = Path(original).resolve()
    except OSError:
        return original
    py_rel = Path(str(python_exe or "python\\python.exe"))
    py_names = (
        "python/python.exe", "python_embeded/python.exe", "python_embedded/python.exe",
        "ComfyUI/venv/Scripts/python.exe", "ComfyUI/.venv/Scripts/python.exe", "venv/Scripts/python.exe",
    )
    fallback = ""
    for cand in (base, base.parent):
        if not cand.is_dir():
            continue
        if not any((cand / n / "main.py").is_file() for n in ("ComfyUI", "comfyui")):
            continue
        has_py = any((cand / rel).is_file() for rel in py_names) or (py_rel.is_absolute() and py_rel.is_file())
        if has_py:
            return os.path.normpath(str(cand))
        if not fallback:
            fallback = os.path.normpath(str(cand))
    return fallback or original


_TORCH_LOCK = threading.Lock()
_TORCH_COND = threading.Condition(_TORCH_LOCK)
_TORCH_CACHE: dict[str, tuple[float, dict]] = {}
_TORCH_RUNNING: set[str] = set()
_TORCH_TTL = 5.0

_TORCH_META_CODE = r'''
import importlib.metadata as m, importlib.util as u, json, re
from pathlib import Path
d = {"torch": "", "cuda": "", "xformers": "", "avail": False}
try:
    v = m.version("torch")
    d["torch"] = v
    cuda = ""
    mm = re.search(r"\+cu(\d+)(\d)", v)
    if mm:
        cuda = mm.group(1) + "." + mm.group(2)
    if not cuda:
        try:
            spec = u.find_spec("torch")
            loc = list(spec.submodule_search_locations or [])[0] if spec else ""
            if loc:
                txt = Path(loc, "version.py").read_text(encoding="utf-8")
                mc = re.search(r"(?m)^cuda\s*(?::[^=\n]+)?=\s*['\"]([^'\"]+)", txt)
                if mc:
                    cuda = mc.group(1)
        except Exception:
            pass
    d["cuda"] = cuda
    d["avail"] = bool(cuda)
except Exception:
    pass
try:
    d["xformers"] = m.version("xformers")
except Exception:
    pass
print("TORCHMETA|" + json.dumps(d))
'''


def detect_torch(cfg: dict) -> dict:
    """检测 torch / CUDA / xformers 版本：只读元数据，不 import torch，避免启动时 CPU/内存尖峰。"""
    py = comfy_python(cfg)
    if not py.exists():
        return {"error": "找不到 python", "xformers": ""}
    key = str(py)
    with _TORCH_COND:
        hit = _TORCH_CACHE.get(key)
        if hit and time.time() - hit[0] < _TORCH_TTL:
            return dict(hit[1])
        while key in _TORCH_RUNNING:
            _TORCH_COND.wait(timeout=3.0)
            hit = _TORCH_CACHE.get(key)
            if hit:
                return dict(hit[1])
        _TORCH_RUNNING.add(key)
    result: dict = {"version": "", "cuda": "", "available": False, "xformers": ""}
    try:
        _rc, out = _run([str(py), "-c", _TORCH_META_CODE], timeout=30)
        data: dict = {}
        for line in out.splitlines():
            s = line.strip()
            if s.startswith("TORCHMETA|"):
                try:
                    data = json.loads(s[len("TORCHMETA|"):])
                except Exception:  # noqa: BLE001
                    data = {}
                break
        version = str(data.get("torch") or "")
        if version:
            result = {
                "version": version,
                "cuda": str(data.get("cuda") or ""),
                "available": bool(data.get("avail")),
                "xformers": str(data.get("xformers") or ""),
            }
        else:
            result = {"error": "检测失败", "xformers": str(data.get("xformers") or "")}
    except Exception:  # noqa: BLE001
        result = {"error": "检测失败", "xformers": ""}
    finally:
        with _TORCH_COND:
            _TORCH_CACHE[key] = (time.time(), dict(result))
            _TORCH_RUNNING.discard(key)
            _TORCH_COND.notify_all()
    return dict(result)


def check_dependencies(cfg: dict) -> list[tuple[str, bool, str]]:
    """启动前依赖检测：python / main.py / git / ffmpeg。"""
    root = Path(cfg.get("defaults", {}).get("comfyui_root", ""))
    py = comfy_python(cfg)
    main_py = root / "ComfyUI" / "main.py"

    git_candidates = [root / "git" / "cmd" / "git.exe", root / "git" / "bin" / "git.exe"]
    git_which = shutil.which("git")
    ff_which = shutil.which("ffmpeg")
    git_path = next((p for p in git_candidates if p.exists()), None) or (
        Path(git_which) if git_which else None
    )
    ff_candidates = [root / "ffmpeg" / "bin" / "ffmpeg.exe", root / "ffmpeg" / "ffmpeg.exe"]
    ff_path = next((p for p in ff_candidates if p.exists()), None) or (
        Path(ff_which) if ff_which else None
    )
    return [
        ("Python", py.exists(), str(py)),
        ("ComfyUI main.py", main_py.exists(), str(main_py)),
        ("Git", bool(git_path), str(git_path) if git_path else "未找到"),
        ("FFmpeg", bool(ff_path), str(ff_path) if ff_path else "未找到（视频工作流需要）"),
    ]


# ---------------- 实时资源占用采样（首页动态展示） ----------------

_CPU_LOCK = threading.Lock()
_CPU_PREV: list[int] | None = None
_CPU_PDH: dict | None = None
_CPU_PDH_TRIED = False

_PDH_FMT_DOUBLE = 0x00000200
_PDH_COUNTER_UTILITY = r"\Processor Information(_Total)\% Processor Utility"


class _PdhFmtCounterValue(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [
            ("doubleValue", ctypes.c_double),
            ("longValue", ctypes.c_long),
            ("largeValue", ctypes.c_longlong),
            ("WideStringValue", ctypes.c_wchar_p),
        ]

    _anonymous_ = ("u",)
    _fields_ = [("CStatus", ctypes.c_uint32), ("u", _U)]


def _init_cpu_pdh() -> dict | None:
    """打开与任务管理器同源的 % Processor Utility 计数器；不可用时返回 None。"""
    if os.name != "nt":
        return None
    try:
        pdh = ctypes.WinDLL("pdh")
        pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        pdh.PdhOpenQueryW.restype = ctypes.c_long
        pdh.PdhAddEnglishCounterW.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhAddEnglishCounterW.restype = ctypes.c_long
        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhCollectQueryData.restype = ctypes.c_long
        pdh.PdhGetFormattedCounterValue.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(_PdhFmtCounterValue),
        ]
        pdh.PdhGetFormattedCounterValue.restype = ctypes.c_long
        hq = ctypes.c_void_p()
        if pdh.PdhOpenQueryW(None, None, ctypes.byref(hq)) != 0:
            return None
        hc = ctypes.c_void_p()
        if pdh.PdhAddEnglishCounterW(hq, _PDH_COUNTER_UTILITY, None, ctypes.byref(hc)) != 0:
            return None
        pdh.PdhCollectQueryData(hq)  # 先采一次基线，下一次读取才有可用的区间值
        return {"pdh": pdh, "hq": hq, "hc": hc, "last_ts": time.monotonic(), "last_val": None}
    except Exception:  # noqa: BLE001
        return None


def _pdh_cpu_percent() -> float | None:
    global _CPU_PDH, _CPU_PDH_TRIED
    with _CPU_LOCK:
        if not _CPU_PDH_TRIED:
            _CPU_PDH_TRIED = True
            _CPU_PDH = _init_cpu_pdh()
        st = _CPU_PDH
        if st is None:
            return None
        now = time.monotonic()
        if st["last_val"] is None and now - st["last_ts"] < 0.2:
            return None
        try:
            if st["pdh"].PdhCollectQueryData(st["hq"]) != 0:
                return None
            val = _PdhFmtCounterValue()
            rc = st["pdh"].PdhGetFormattedCounterValue(
                st["hc"], _PDH_FMT_DOUBLE, None, ctypes.byref(val)
            )
            if rc != 0 or val.CStatus != 0:
                return None
            v = max(0.0, min(100.0, float(val.doubleValue)))
            st["last_ts"] = now
            st["last_val"] = v
            return v
        except Exception:  # noqa: BLE001
            return None


def _win_mem() -> tuple[int, int]:
    """返回 (已用字节, 总字节)；非 Windows 或失败返回 (0, 0)。"""
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return 0, 0
    return int(m.ullTotalPhys - m.ullAvailPhys), int(m.ullTotalPhys)


def _win_cpu_percent() -> float:
    """CPU 占用百分比：优先读取与任务管理器同源的 % Processor Utility，失败回退 GetSystemTimes。"""
    pdh_val = _pdh_cpu_percent()
    if pdh_val is not None:
        return pdh_val
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
    if not ctypes.windll.kernel32.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
    ):
        return 0.0
    cur = [x.dwHighDateTime * 2**32 + x.dwLowDateTime for x in (idle, kernel, user)]
    with _CPU_LOCK:
        global _CPU_PREV
        prev = _CPU_PREV
        _CPU_PREV = cur
    if prev is None:
        return 0.0
    di, dk, du = (cur[i] - prev[i] for i in range(3))
    total = dk + du
    if total <= 0:
        return 0.0
    return max(0.0, min(100.0, (total - di) / total * 100.0))


def sample_resources() -> dict:
    """采样显存 / 内存 / CPU 占用与 GPU 温度，供首页动态展示；永不抛异常。

    返回 {gpu_used_mb, gpu_total_mb, gpu_util, gpu_temp, mem_used_mb, mem_total_mb, cpu_percent}；
    无 NVIDIA 显卡时显存字段为 None。
    """
    res: dict[str, int | float | None] = {
        "gpu_used_mb": None, "gpu_total_mb": None, "gpu_util": None,
        "gpu_temp": None,
        "mem_used_mb": None, "mem_total_mb": None, "cpu_percent": None,
    }
    try:
        if os.name == "nt":
            used, total = _win_mem()
            if total:
                res["mem_used_mb"] = round(used / 1048576)
                res["mem_total_mb"] = round(total / 1048576)
            res["cpu_percent"] = round(_win_cpu_percent(), 1)
    except Exception:  # noqa: BLE001
        pass
    try:
        rc, out = _run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"],
            timeout=3,
        )
        if rc == 0:
            line = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
            parts = [float(x.strip()) for x in line.split(",")]
            if len(parts) >= 3:
                res["gpu_used_mb"] = round(parts[0])
                res["gpu_total_mb"] = round(parts[1])
                res["gpu_util"] = round(parts[2])
            if len(parts) >= 4:
                res["gpu_temp"] = round(parts[3])
    except Exception:  # noqa: BLE001
        pass
    return res
