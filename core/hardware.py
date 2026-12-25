"""第 2 期硬件能力：PyTorch 预设匹配、系统体检、旧整合包识别。

纯标准库实现，不依赖 Qt，所有函数都可能较慢（磁盘遍历、网络探测、子进程调用），
调用方必须放在 core.bg.Bg 的后台线程里执行。所有磁盘操作均为只读。
"""
from __future__ import annotations

import ast
import importlib
import os
import re
import shutil
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core import config as config_mod
from core import runtime

_GB = 1024 ** 3
_MIRROR_TIMEOUT = 3
_SCAN_MAX_DEPTH = 3
_SCAN_MAX_DIRS = 1200

# 与 modules/mod_versions.py 顶部 _TORCH_ROWS 一致的兜底副本；运行时优先读取真实定义。
_FALLBACK_ROWS: list[tuple[str, str, str]] = [
    ("2.9.1", "13.0", ""),
    ("2.9.1", "12.8", ""),
    ("2.7.0", "12.8", "0.0.30"),
    ("2.7.0", "12.6", "0.0.30"),
    ("2.6.0", "12.6", "0.0.29.post3"),
    ("2.6.0", "12.4", "0.0.29.post3"),
    ("2.5.1", "12.4", "0.0.28.post3"),
]

_VCPP_DLLS = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "concrt140.dll")
_PY_DIRS = frozenset({"python", "python_embeded", "python_embedded", "python3", "python310", "python311", "python312"})
_SKIP_DIRS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", "site-packages", "lib", "libs",
    "temp", "tmp", "backup", "backups", "_launcher", "logs", "dist", "build", "output", "input",
    "cache", ".cache", "system32", "syswow64",
})
_MODEL_CATEGORIES = frozenset({
    "checkpoints", "loras", "vae", "controlnet", "clip", "clip_vision", "embeddings",
    "upscale_models", "diffusion_models", "unet", "configs", "style_models", "model_patches",
    "text_encoders", "vae_approx", "hypernetworks", "photomaker", "animatediff_models",
})


# ---------------- 预设定义（只读参考 modules/mod_versions.py） ----------------

def _preset_rows() -> list[tuple[str, str, str]]:
    """优先导入模块取 _TORCH_ROWS，其次只读解析源码，最后用同值兜底。"""
    try:
        mod = importlib.import_module("modules.mod_versions")
        rows = getattr(mod, "_TORCH_ROWS", None)
        out = _normalize_rows(rows)
        if out:
            return out
    except Exception:  # noqa: BLE001
        pass
    try:
        src = config_mod.resource_path("modules/mod_versions.py").read_text(encoding="utf-8", errors="ignore")
        for node in ast.parse(src).body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_TORCH_ROWS" for t in node.targets
            ):
                out = _normalize_rows(ast.literal_eval(node.value))
                if out:
                    return out
    except Exception:  # noqa: BLE001
        pass
    return list(_FALLBACK_ROWS)


def _normalize_rows(rows: object) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    if not isinstance(rows, (list, tuple)):
        return out
    for row in rows:
        if isinstance(row, (list, tuple)) and len(row) >= 3:
            out.append((str(row[0]), str(row[1]), str(row[2])))
    return out


def _ver_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:3]) or (0,)


def _cuda_order(gen: int) -> list[str]:
    """按显卡架构给出 CUDA 版本优先顺序（与预设表里的版本保持一致）。"""
    if gen < 0:
        return ["12.6", "12.4", "12.8", "13.0"]
    if gen >= 50:
        return ["13.0", "12.8", "12.6", "12.4"]
    if gen >= 40:
        return ["12.8", "13.0", "12.6", "12.4"]
    if gen >= 30:
        return ["12.8", "12.6", "12.4", "13.0"]
    if gen > 0:
        return ["12.6", "12.4", "12.8", "13.0"]
    return ["12.8", "12.6", "12.4", "13.0"]


def _gpu_generation(name: str) -> int:
    """从显卡名推断世代：50(Blackwell)/40/30/20/16/10/9，未知为 0。"""
    s = str(name or "").upper()
    if re.search(r"\bB(?:100|200|300)\b|\bRTX\s*PRO\s*[56]000\b|\bBLACKWELL\b", s):
        return 50
    m = re.search(r"\b(?:RTX|GTX|GT|QUADRO|TITAN|GEFORCE)\s*(\d{3,4})\b", s)
    if not m:
        m = re.search(r"\b(\d{4})\b", s)
    if not m:
        if re.search(r"\b(?:A100|A800|A40|A30|H100|H800|L40|L4)\b", s):
            return 30
        return 0
    num = int(m.group(1))
    if 5000 <= num < 6000:
        return 50
    if 4000 <= num < 5000:
        return 40
    if 3000 <= num < 4000:
        return 30
    if 2000 <= num < 3000:
        return 20
    if 1600 <= num < 2000:
        return 16
    if 1000 <= num < 1600:
        return 10
    if 900 <= num < 1000:
        return 9
    return 0


def _is_nvidia(name: str) -> bool:
    s = str(name or "").upper()
    return bool(re.search(r"NVIDIA|GEFORCE|\bRTX\b|\bGTX\b|QUADRO|TESLA|TITAN", s))


def _pick_row(rows: list[tuple[str, str, str]], cuda_order: list[str], want_xformers: bool):
    def score(row: tuple[str, str, str]):
        try:
            rank = cuda_order.index(row[1])
        except ValueError:
            rank = len(cuda_order) + 1
        ver = _ver_tuple(row[0])
        # 版本降序：用负数不方便比较元组，改用补数
        ver_desc = tuple(-x for x in ver)
        # 小显存时优先带 xformers 的组合，其次再比 Torch 版本新旧
        return (rank, 0 if (not want_xformers or bool(row[2])) else 1, ver_desc, row[2] or "")

    return min(rows, key=score)


def match_preset(cfg: dict, gpus: list[dict] | None = None) -> dict:
    """按显卡型号与显存，从 mod_versions 的 7 组 PyTorch 预设里挑一组推荐。

    返回 key/name/preset/torch/cuda/xformers/reason，以及当前环境匹配判断字段
    matched、need_reinstall、no_reinstall、current_torch、current_cuda。
    """
    try:
        gpus = list(gpus) if gpus is not None else list(runtime.detect_gpus() or [])
    except Exception:  # noqa: BLE001
        gpus = []
    gpu = next((g for g in gpus if _is_nvidia(g.get("name", "")) and g.get("vram_mb")), None)
    if gpu is None:
        gpu = next((g for g in gpus if _is_nvidia(g.get("name", ""))), gpus[0] if gpus else None) or {}
    name = str(gpu.get("name") or "")
    try:
        vram_mb = float(gpu.get("vram_mb") or 0)
    except (TypeError, ValueError):
        vram_mb = 0.0
    gen = _gpu_generation(name)
    nvidia = _is_nvidia(name)
    rows = _preset_rows()
    row = _pick_row(rows, _cuda_order(gen if nvidia else -1), vram_mb > 0 and vram_mb < 8192)
    torch_ver, cuda, xformers = row

    if gen >= 50:
        why = "50 系 Blackwell 架构需要 CUDA 13.0 的新版 Torch 才能完整支持"
    elif gen >= 40:
        why = "40 系 Ada 架构优先使用 CUDA 12.8 的新版 Torch"
    elif gen >= 30:
        why = "30 系 Ampere 架构推荐 CUDA 12.8，并搭配 xformers 提升效率"
    elif gen > 0:
        why = "20 系及更老架构退回 CUDA 12.6/12.4 的成熟组合，兼容性优先"
    elif nvidia:
        why = "无法识别具体架构，采用通吃性最好的中间档组合"
    else:
        why = "未检测到 NVIDIA 显卡，仅给出通用预设；纯 CPU 模式无需安装 CUDA 版 Torch"
    if vram_mb and vram_mb < 8192:
        why += f"；显存约 {vram_mb / 1024:.1f}G 偏小，优先选带 xformers 的组合以省显存"
    if xformers:
        why += f"（配套 xformers {xformers}）"

    cur: dict = {}
    try:
        info = runtime.detect_torch(cfg)
        if isinstance(info, dict):
            cur = info
    except Exception:  # noqa: BLE001
        cur = {}
    cur_torch = str(cur.get("version") or "").split("+")[0]
    cur_cuda = str(cur.get("cuda") or "")
    matched = bool(cur_torch) and cur_torch == torch_ver and (not cur_cuda or cur_cuda == cuda)
    if matched:
        why += f"；当前环境已是 Torch {cur_torch} / CUDA {cur_cuda or '未知'}，无需重装"
    elif cur_torch:
        why += f"；当前为 Torch {cur_torch} / CUDA {cur_cuda or '未知'}，与推荐组合不同"
    else:
        why += "；当前未检测到可用 Torch 环境"

    key = f"torch-{torch_ver}-cu{cuda.replace('.', '')}"
    return {
        "key": key,
        "preset": key,
        "name": f"Torch {torch_ver} / CUDA {cuda}",
        "torch": torch_ver,
        "cuda": cuda,
        "xformers": xformers,
        "reason": why,
        "gpu": name,
        "gpu_generation": gen,
        "vram_mb": int(vram_mb) or None,
        "current_torch": cur_torch,
        "current_cuda": cur_cuda,
        "matched": matched,
        "no_reinstall": matched,
        "need_reinstall": not matched,
    }


# ---------------- 系统体检 ----------------

def _item(key: str, ok: bool, level: str, message: str, detail: str) -> dict:
    return {"key": key, "ok": bool(ok), "level": level, "message": message, "detail": detail}


def _probe_mirror(url: str) -> tuple[bool, str]:
    """只做一次轻量 GET（带 Range），3 秒超时；任何失败都只标记不抛。"""
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0"}, method="GET",
        )
        with urllib.request.urlopen(req, timeout=_MIRROR_TIMEOUT) as resp:
            return True, f"HTTP {getattr(resp, 'status', 200)}"
    except urllib.error.HTTPError as e:
        # 有 HTTP 响应即说明链路可达（部分镜像不允许 Range/GET 首页）
        return True, f"HTTP {e.code}（服务器有响应）"
    except Exception as e:  # noqa: BLE001
        return False, str(e).strip() or "连接失败"


def _vcpp_check() -> dict:
    sysroot = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    dirs = [Path(sysroot) / "System32", Path(sysroot) / "SysWOW64"]
    found: list[str] = []
    missing: list[str] = []
    for dll in _VCPP_DLLS:
        if any((d / dll).is_file() for d in dirs):
            found.append(dll)
        else:
            missing.append(dll)
    ok = "vcruntime140.dll" in found and "msvcp140.dll" in found
    detail = "已找到：" + "、".join(found) if found else "系统目录：" + "、".join(str(d) for d in dirs)
    if missing:
        detail += "；缺少：" + "、".join(missing)
    return _item(
        "vcpp", ok, "ok" if ok else ("warn" if found else "error"),
        "VC++ 运行库已就绪" if ok else ("VC++ 运行库可能不完整" if found else "未检测到 VC++ 运行库"),
        detail + "（仅检查系统 DLL 是否存在，不会安装任何东西）",
    )


def _disk_check(root: Path) -> dict:
    target = root if root.is_dir() else (Path(root.anchor) if root.anchor and Path(root.anchor).is_dir() else Path.cwd())
    try:
        free = shutil.disk_usage(target).free
        free_gb = free / _GB
        ok = free_gb >= 30
        level = "ok" if free_gb >= 30 else ("warn" if free_gb >= 10 else "error")
        return _item(
            "disk_free", ok, level,
            f"可用空间 {free_gb:.1f}G" + ("（充足）" if ok else "（偏少，模型和依赖可能放不下）"),
            f"检查位置：{target}；建议至少预留 30G 可用空间",
        )
    except Exception as e:  # noqa: BLE001
        return _item("disk_free", False, "warn", "磁盘剩余空间读取失败", f"{target}：{e}")


def system_check(cfg: dict) -> list[dict]:
    """体检项列表：显卡显存 / 系统内存 / VC++ / 安装目录与磁盘 / 镜像 / Python 解释器。

    每项 {key, ok, level, message, detail}；level 为 ok / warn / error。
    镜像探测并发执行，单次 3 秒超时，失败仅标记不抛异常。
    """
    d = (cfg.get("defaults") or {}) if isinstance(cfg, dict) else {}
    items: list[dict] = []

    # 1. 显卡与显存
    try:
        gpus = list(runtime.detect_gpus() or [])
    except Exception:  # noqa: BLE001
        gpus = []
    gpu = next((g for g in gpus if _is_nvidia(g.get("name", "")) and g.get("vram_mb")), None)
    if gpu is None:
        gpu = next((g for g in gpus if _is_nvidia(g.get("name", ""))), None)
    if gpu:
        try:
            mb = float(gpu.get("vram_mb") or 0)
        except (TypeError, ValueError):
            mb = 0.0
        label = str(gpu.get("name") or "显卡")
        level = "ok" if mb >= 8192 else ("warn" if mb >= 4096 else "error")
        items.append(_item(
            "gpu_vram", mb >= 8192, level,
            f"{label} · 显存 {mb / 1024:.1f}G" if mb else f"{label} · 未读到显存容量",
            "8G 及以上可流畅运行主流工作流；4G 以下建议使用低显存模式并关闭预览",
        ))
    else:
        items.append(_item(
            "gpu_vram", False, "warn", "未检测到 NVIDIA 显卡",
            "检测到：" + ("、".join(str(g.get("name") or "?") for g in gpus) if gpus else "无") + "；可继续以 CPU 模式使用",
        ))

    # 2. 系统内存
    try:
        res = runtime.sample_resources() or {}
        total_mb = float(res.get("mem_total_mb") or 0)
    except Exception:  # noqa: BLE001
        total_mb = 0.0
    if total_mb:
        level = "ok" if total_mb >= 16384 else ("warn" if total_mb >= 8192 else "error")
        items.append(_item(
            "memory", total_mb >= 16384, level,
            f"系统内存 {total_mb / 1024:.1f}G" + ("（充足）" if total_mb >= 16384 else "（偏小）"),
            "建议 16G 及以上；内存不足时可降低分辨率或减少同时打开的软件",
        ))
    else:
        items.append(_item("memory", False, "warn", "系统内存容量读取失败", "不影响启动，可忽略本项"))

    # 3. VC++ 运行库
    items.append(_vcpp_check())

    # 4. 安装目录与磁盘剩余空间
    root = Path(str(d.get("comfyui_root", "") or ""))
    main_py = root / "ComfyUI" / "main.py"
    if root.is_dir() and main_py.is_file():
        items.append(_item("install_dir", True, "ok", "整合包目录已就绪", f"{root}；已找到 ComfyUI/main.py"))
    elif root.is_dir():
        items.append(_item("install_dir", False, "warn", "整合包目录存在但未找到 ComfyUI/main.py", f"{root}；可用「导入旧整合包」重新指定"))
    else:
        items.append(_item(
            "install_dir", False, "error", "整合包目录不存在",
            f"{root}；请在高级设置里指定正确路径，或用「导入旧整合包」接管",
        ))
    items.append(_disk_check(root))

    # 5. 各镜像连通性
    mirrors = d.get("mirrors") or {}
    if isinstance(mirrors, dict) and mirrors:
        pairs = [(str(k), str(v)) for k, v in mirrors.items() if str(v).strip()]
        with ThreadPoolExecutor(max_workers=min(5, len(pairs))) as pool:
            results = list(pool.map(lambda kv: _probe_mirror(kv[1]), pairs))
        for (mk, url), (ok, detail) in zip(pairs, results, strict=False):
            items.append(_item(
                f"mirror_{mk}", ok, "ok" if ok else "warn",
                f"镜像 {mk}：" + ("连通" if ok else "暂不可达"),
                f"{url}；{detail}" + ("" if ok else "；失败不影响已装环境，仅影响后续下载"),
            ))
    else:
        items.append(_item("mirrors", False, "warn", "未配置镜像源", "defaults.mirrors 为空，下载依赖可能较慢"))

    # 6. Python 解释器
    try:
        py = runtime.comfy_python(cfg)
        py_ok = py.is_file()
        py_path = str(py)
    except Exception as e:  # noqa: BLE001
        py_ok, py_path = False, str(e)
    items.append(_item(
        "python", py_ok, "ok" if py_ok else "error",
        "整合包 Python 已就绪" if py_ok else "找不到整合包 Python 解释器",
        f"{py_path}；启动器自身解释器：{os.environ.get('PYTHONHOME', '') or '随程序打包'}",
    ))
    return items


# ---------------- 旧整合包识别（B7，只读） ----------------

def scan_bundle(root) -> dict:
    """识别旧秋叶整合包：python.exe / ComfyUI/main.py / models 及分类子目录。

    只读遍历，绝不改动原目录任何文件；限制深度与目录数，避免整盘扫描。
    """
    base = Path(str(root or ""))
    notes: list[str] = []
    if not base.is_dir():
        return {
            "ok": False, "python_exe": "", "comfyui_root": "", "model_paths": {},
            "notes": [f"目录不存在：{base}"], "main_py": "", "models_root": "",
        }

    py_exe = ""
    comfyui_root = ""
    main_py = ""
    models_root = ""
    model_paths: dict[str, str] = {}
    visited = 0

    for cand in (base / "python" / "python.exe", base / "python_embeded" / "python.exe",
                 base / "python_embedded" / "python.exe"):
        if cand.is_file():
            py_exe = str(cand.resolve())
            break
    for cand in (base / "ComfyUI" / "main.py", base / "comfyui" / "main.py"):
        if cand.is_file():
            main_py = str(cand.resolve())
            comfyui_root = str(cand.parent.resolve())
            break
    for cand in (base / "ComfyUI" / "models", base / "models"):
        if cand.is_dir():
            models_root = str(cand.resolve())
            break

    stack: deque[tuple[Path, int]] = deque([(base, 0)])
    while stack and visited < _SCAN_MAX_DIRS:
        cur, depth = stack.pop()
        visited += 1
        try:
            entries = list(os.scandir(cur))
        except OSError:
            continue
        for e in entries:
            low = e.name.lower()
            if low.startswith(".") or low in _SKIP_DIRS:
                continue
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if not comfyui_root and low == "comfyui" and depth + 1 <= _SCAN_MAX_DEPTH:
                    m = Path(e.path) / "main.py"
                    if m.is_file():
                        main_py, comfyui_root = str(m.resolve()), str(m.parent.resolve())
                if not models_root and low == "models" and depth + 1 <= _SCAN_MAX_DEPTH:
                    models_root = str(Path(e.path).resolve())
                if depth < _SCAN_MAX_DEPTH:
                    stack.append((Path(e.path), depth + 1))
                continue
            if not py_exe and low == "python.exe" and cur.name.lower() in _PY_DIRS:
                py_exe = str(Path(e.path).resolve())
            if not main_py and low == "main.py" and cur.name.lower() == "comfyui":
                main_py = str(Path(e.path).resolve())
                comfyui_root = str(cur.resolve())

    if models_root:
        mp = Path(models_root)
        model_paths["models"] = models_root
        try:
            for sub in sorted(mp.iterdir()):
                if sub.is_dir() and (sub.name.lower() in _MODEL_CATEGORIES or len(model_paths) < 40):
                    model_paths[sub.name.lower()] = str(sub.resolve())
        except OSError:
            pass
        notes.append(f"模型目录：{models_root}（识别到 {len(model_paths) - 1} 个分类子目录）")
    else:
        notes.append("未找到 models 目录，旧模型不会被移动，可稍后手动指定")
    if py_exe:
        notes.append(f"Python：{py_exe}")
    else:
        notes.append("未找到 python/python_embeded 下的 python.exe")
    if comfyui_root:
        notes.append(f"ComfyUI 目录：{comfyui_root}")
    else:
        notes.append("未找到 ComfyUI/main.py")
    notes.append(f"只读扫描 {visited} 个目录，未修改原整合包任何文件")

    return {
        "ok": bool(py_exe and comfyui_root),
        "python_exe": py_exe,
        "comfyui_root": comfyui_root,
        "model_paths": model_paths,
        "notes": notes,
        "main_py": main_py,
        "models_root": models_root,
    }
