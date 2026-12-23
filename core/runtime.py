"""运行时能力：硬件检测与自动启动参数（不依赖 Qt，便于测试）。"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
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
        for i, line in enumerate(l for l in (x.strip() for x in out.splitlines()) if l):
            gpus.append({"index": i, "name": line, "vram_mb": None})
    return gpus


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
    return args


def comfy_python(cfg: dict) -> Path:
    d = cfg.get("defaults", {})
    root = Path(d.get("comfyui_root", ""))
    py = Path(d.get("python_exe", "python\\python.exe"))
    return py if py.is_absolute() else root / py


def detect_torch(cfg: dict) -> dict:
    """通过整合包自带 Python 检测 torch 信息（较慢，建议放后台线程）。"""
    py = comfy_python(cfg)
    if not py.exists():
        return {"error": "找不到 python"}
    code = (
        "import torch\n"
        "print('TORCH|' + torch.__version__)\n"
        "print('CUDA|' + (torch.version.cuda or ''))\n"
        "print('AVAIL|' + str(int(torch.cuda.is_available())))\n"
    )
    rc, out = _run([str(py), "-c", code], timeout=30)
    info = {"version": "", "cuda": "", "available": False}
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("TORCH|"):
            info["version"] = line[6:].strip()
        elif line.startswith("CUDA|"):
            info["cuda"] = line[5:].strip()
        elif line.startswith("AVAIL|"):
            info["available"] = line[6:].strip() == "1"
    if not info["version"]:
        return {"error": "检测失败"}
    return info


def check_dependencies(cfg: dict) -> list[tuple[str, bool, str]]:
    """启动前依赖检测：python / main.py / git / ffmpeg。"""
    root = Path(cfg.get("defaults", {}).get("comfyui_root", ""))
    py = comfy_python(cfg)
    main_py = root / "ComfyUI" / "main.py"

    git_candidates = [root / "git" / "cmd" / "git.exe", root / "git" / "bin" / "git.exe"]
    git_path = next((p for p in git_candidates if p.exists()), None) or (
        Path(shutil.which("git")) if shutil.which("git") else None
    )
    ff_candidates = [root / "ffmpeg" / "bin" / "ffmpeg.exe", root / "ffmpeg" / "ffmpeg.exe"]
    ff_path = next((p for p in ff_candidates if p.exists()), None) or (
        Path(shutil.which("ffmpeg")) if shutil.which("ffmpeg") else None
    )
    return [
        ("Python", py.exists(), str(py)),
        ("ComfyUI main.py", main_py.exists(), str(main_py)),
        ("Git", bool(git_path), str(git_path) if git_path else "未找到"),
        ("FFmpeg", bool(ff_path), str(ff_path) if ff_path else "未找到（视频工作流需要）"),
    ]
