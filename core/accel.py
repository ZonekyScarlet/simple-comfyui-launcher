"""加速组件：预编译轮子仓库自动匹配、安装检测与一键启用参数（不依赖 Qt）。

清单里的模板占位符：
    {py}        Python 数字标签，如 312
    {cp}        Python ABI 标签，如 cp312
    {torch}     Torch 次版本，如 2.7
    {cuda}      CUDA 次版本，如 12.8
    {cu}        CUDA 数字标签，如 128
    {cu_tag}    CUDA 标签，如 cu128
    {ver}       清单建议版本
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from core import runtime

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_MANIFEST_TTL = 300.0
_VERSION_TTL = 120.0

# 内置高频加速包清单；远程清单（defaults.accel.wheel_manifest）可按 name 覆盖或新增。
# py / torch / cuda 为「支持的次版本」白名单，空列表表示不限。
WHEELS: list[dict] = [
    {
        "name": "triton-windows",
        "desc": "Windows 版 Triton，SageAttention 与 torch.compile 的编译后端",
        "py": ["3.10", "3.11", "3.12", "3.13"],
        "torch": [],
        "cuda": [],
        "version": "",
        "wheel": "triton_windows-{ver}-cp{py}-cp{py}-win_amd64.whl",
        "url": "",
        "sha256": "",
        "spec": "triton-windows",
        "args": [],
    },
    {
        "name": "sageattention",
        "desc": "低精度注意力加速，装完可一键启用 --use-sage-attention",
        "py": ["3.10", "3.11", "3.12", "3.13"],
        "torch": ["2.5", "2.6", "2.7", "2.8", "2.9"],
        "cuda": ["12.1", "12.4", "12.6", "12.8", "13.0"],
        "version": "",
        "wheel": "sageattention-{ver}+{cu_tag}torch{torch}-cp{py}-cp{py}-win_amd64.whl",
        "url": "",
        "sha256": "",
        "spec": "sageattention",
        "args": ["--use-sage-attention"],
    },
    {
        "name": "flash-attn",
        "desc": "FlashAttention 预编译轮子，装完可一键启用 --use-flash-attention",
        "py": ["3.10", "3.11", "3.12"],
        "torch": ["2.5", "2.6", "2.7", "2.8", "2.9"],
        "cuda": ["12.1", "12.4", "12.6", "12.8", "13.0"],
        "version": "",
        "wheel": "flash_attn-{ver}+{cu_tag}torch{torch}-cp{py}-cp{py}-win_amd64.whl",
        "url": "",
        "sha256": "",
        "spec": "flash-attn",
        "args": ["--use-flash-attention"],
    },
    {
        "name": "insightface",
        "desc": "人脸相关节点常用依赖，Windows 需预编译轮子才装得上",
        "py": ["3.10", "3.11", "3.12"],
        "torch": [],
        "cuda": [],
        "version": "",
        "wheel": "insightface-{ver}-cp{py}-cp{py}-win_amd64.whl",
        "url": "",
        "sha256": "",
        "spec": "insightface",
        "args": [],
    },
    {
        "name": "xformers",
        "desc": "与 Torch/CUDA 版本严格配套的注意力优化库，装完自动生效",
        "py": ["3.10", "3.11", "3.12"],
        "torch": ["2.5", "2.6", "2.7", "2.8", "2.9"],
        "cuda": ["12.1", "12.4", "12.6", "12.8", "13.0"],
        "version": "",
        "wheel": "xformers-{ver}+{cu_tag}-cp{py}-cp{py}-win_amd64.whl",
        "url": "",
        "sha256": "",
        "spec": "xformers",
        "args": [],
    },
    {
        "name": "onnxruntime-gpu",
        "desc": "部分放大/人脸节点的 GPU 推理后端，需与 CUDA 版本配套",
        "py": ["3.10", "3.11", "3.12", "3.13"],
        "torch": [],
        "cuda": ["12.1", "12.4", "12.6", "12.8", "13.0"],
        "version": "",
        "wheel": "onnxruntime_gpu-{ver}-cp{py}-cp{py}-win_amd64.whl",
        "url": "",
        "sha256": "",
        "spec": "onnxruntime-gpu",
        "args": [],
    },
    {
        "name": "nunchaku",
        "desc": "SVDQuant 量化推理加速，需与 Torch/CUDA 版本匹配",
        "py": ["3.10", "3.11", "3.12", "3.13"],
        "torch": ["2.5", "2.6", "2.7", "2.8", "2.9"],
        "cuda": ["12.1", "12.4", "12.6", "12.8", "13.0"],
        "version": "",
        "wheel": "nunchaku-{ver}+torch{torch}-{cu_tag}-cp{py}-cp{py}-win_amd64.whl",
        "url": "",
        "sha256": "",
        "spec": "nunchaku",
        "args": [],
    },
]

_manifest_cache: tuple[float, str, list[dict]] | None = None
_version_cache: tuple[float, str, dict[str, str]] | None = None


def invalidate_cache() -> None:
    """安装结束后清缓存，使启用参数与「已安装」状态立即刷新。"""
    global _version_cache
    _version_cache = None


def _minor(ver: str) -> str:
    m = re.match(r"^(\d+)\.(\d+)", str(ver or "").strip())
    return f"{m.group(1)}.{m.group(2)}" if m else ""


def _run(cmd: list[str], timeout: int = 10) -> tuple[int, str]:
    try:
        p = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            creationflags=_CREATE_NO_WINDOW, encoding="utf-8", errors="replace",
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def _python_minor(cfg: dict) -> str:
    """优先查询整合包 Python 的次版本，失败回退启动器自身解释器。"""
    py = runtime.comfy_python(cfg)
    if py.exists():
        rc, out = _run([str(py), "-c", "import sys;print('%d.%d' % sys.version_info[:2])"], timeout=8)
        if rc == 0:
            v = _minor(out.strip().splitlines()[-1] if out.strip() else "")
            if v:
                return v
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def _manifest_url(cfg: dict) -> str:
    ac = (cfg.get("defaults", {}) or {}).get("accel", {}) or {}
    return str(ac.get("wheel_manifest", "") or "").strip()


def _load_manifest(cfg: dict, remote: bool = True) -> list[dict]:
    """内置清单 + 远程清单（短超时、失败静默回退）。remote=False 只读缓存不联网。"""
    global _manifest_cache
    url = _manifest_url(cfg)
    base: dict[str, dict] = {str(w["name"]): dict(w) for w in WHEELS}
    cached = _manifest_cache
    if cached and cached[1] == url:
        return [dict(w) for w in cached[2]]
    if not remote or not url:
        return [dict(w) for w in base.values()]
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:
            data = json.loads(resp.read(1024 * 512).decode("utf-8", "replace"))
        rows = data.get("wheels", []) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError("清单格式不正确")
        for row in rows:
            if isinstance(row, dict) and row.get("name"):
                key = str(row["name"])
                base[key] = {**base.get(key, {}), **row}
        out = list(base.values())
        _manifest_cache = (time.time(), url, out)
        return [dict(w) for w in out]
    except Exception:  # noqa: BLE001
        return [dict(w) for w in base.values()]


class _Fmt(dict):
    """模板占位符缺失时保留原文本，避免 format_map 抛 KeyError。"""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _fmt(item: dict, env: dict) -> dict:
    return _Fmt({
        "py": str(env.get("py", "")).replace(".", ""),
        "cp": "cp" + str(env.get("py", "")).replace(".", ""),
        "torch": env.get("torch", ""),
        "torch_full": env.get("torch_full", ""),
        "cuda": env.get("cuda", ""),
        "cu": str(env.get("cuda", "")).replace(".", ""),
        "cu_tag": "cu" + str(env.get("cuda", "")).replace(".", ""),
        "ver": str(item.get("version", "") or "*"),
    })


def _template(text: str, fm: dict) -> str:
    if not text:
        return ""
    try:
        return str(text).format_map(_Fmt(fm))
    except Exception:  # noqa: BLE001
        return str(text)


def environment(cfg: dict) -> dict:
    """汇总 Python / Torch / CUDA 环境信息（含 detect_torch，建议放后台线程）。"""
    torch_info = runtime.detect_torch(cfg)
    py = _python_minor(cfg)
    torch_full = str(torch_info.get("version") or "")
    cuda = _minor(str(torch_info.get("cuda") or ""))
    return {
        "py": py,
        "torch": _minor(torch_full),
        "torch_full": torch_full,
        "cuda": cuda,
        "cu_tag": "cu" + cuda.replace(".", "") if cuda else "",
        "available": bool(torch_info.get("available")),
        "error": str(torch_info.get("error") or ""),
    }


def match_wheels(cfg: dict) -> list[dict]:
    """按当前环境为清单每条轮子标注 match/mismatch 与理由。"""
    env = environment(cfg)
    out: list[dict] = []
    for raw in _load_manifest(cfg):
        item = dict(raw)
        fm = _fmt(item, env)
        reasons: list[str] = []
        allow_py = [str(x) for x in (item.get("py") or [])]
        allow_torch = [str(x) for x in (item.get("torch") or [])]
        allow_cuda = [str(x) for x in (item.get("cuda") or [])]
        if allow_py and env["py"] not in allow_py:
            reasons.append(f"Python {env['py']} 不在支持范围（{'/'.join(allow_py)}）")
        if allow_torch:
            if not env["torch"]:
                reasons.append("未能检测 Torch 版本" + (f"：{env['error']}" if env["error"] else ""))
            elif env["torch"] not in allow_torch:
                reasons.append(f"Torch {env['torch']} 不在支持范围（{'/'.join(allow_torch)}）")
        if allow_cuda:
            if not env["cuda"]:
                reasons.append("未能检测 CUDA 版本")
            elif env["cuda"] not in allow_cuda:
                reasons.append(f"CUDA {env['cuda']} 不在支持范围（{'/'.join(allow_cuda)}）")
        # Torch/CUDA 检测不到时模板无法求值，留空避免展示误导性的轮子名
        if (allow_torch and not env["torch"]) or (allow_cuda and not env["cuda"]):
            item["wheel"] = ""
            item["url"] = ""
        else:
            item["wheel"] = _template(str(item.get("wheel", "") or ""), fm)
            item["url"] = _template(str(item.get("url", "") or ""), fm)
        item["match"] = not reasons
        item["status"] = "match" if not reasons else "mismatch"
        item["reason"] = "；".join(reasons) if reasons else "与当前 Python / Torch / CUDA 环境匹配"
        item["env"] = dict(env)
        out.append(item)
    return out


def _query_versions(cfg: dict, names: list[str], timeout: int = 12) -> dict[str, str]:
    """在整合包 Python 内用 importlib.metadata 批量查版本；失败不抛。"""
    py = runtime.comfy_python(cfg)
    if not py.exists() or not names:
        return {}
    code = (
        "import importlib.metadata as m, json\n"
        "names = " + json.dumps(names) + "\n"
        "out = {}\n"
        "for n in names:\n"
        "    try:\n"
        "        out[n] = m.version(n)\n"
        "    except Exception:\n"
        "        pass\n"
        "print('ACC|' + json.dumps(out))\n"
    )
    rc, text = _run([str(py), "-c", code], timeout=timeout)
    if rc == 0:
        for line in text.splitlines():
            if line.startswith("ACC|"):
                try:
                    data = json.loads(line[4:].strip())
                    if isinstance(data, dict):
                        return {str(k): str(v) for k, v in data.items()}
                except Exception:  # noqa: BLE001
                    break
    # 兜底：用启动器自身解释器的元数据（打包环境下通常查不到整合包组件）
    try:
        import importlib.metadata as md

        return {n: md.version(n) for n in names if _has_metadata(md, n)}
    except Exception:  # noqa: BLE001
        return {}


def _has_metadata(md, name: str) -> bool:
    try:
        md.version(name)
        return True
    except Exception:  # noqa: BLE001
        return False


def _versions_cached(cfg: dict, names: list[str], timeout: int) -> dict[str, str]:
    global _version_cache
    key = str(runtime.comfy_python(cfg)) + "|" + ",".join(names)
    now = time.time()
    cached = _version_cache
    if cached and now - cached[0] < _VERSION_TTL and cached[1] == key:
        return dict(cached[2])
    vers = _query_versions(cfg, names, timeout=timeout)
    _version_cache = (now, key, dict(vers))
    return vers


def names(cfg: dict | None = None) -> list[str]:
    """清单中的组件名列表（供 UI 与检测复用）。"""
    rows = _load_manifest(cfg or {}, remote=False)
    cached = _manifest_cache
    if cfg is not None and cached and cached[1] == _manifest_url(cfg):
        rows = cached[2]
    return [str(w.get("name", "")) for w in rows if w.get("name")]


def detect_installed(cfg: dict) -> dict:
    """返回 {组件名: {installed: bool, version: str}}，短超时且失败不抛。"""
    ns = names(cfg)
    vers = _query_versions(cfg, ns, timeout=15)
    return {n: {"installed": n in vers, "version": vers.get(n, "")} for n in ns}


def enabled_args(cfg: dict) -> list[str]:
    """只输出「已安装且开关打开」的组件对应启动参数，任何失败都返回空列表。"""
    try:
        ac = (cfg.get("defaults", {}) or {}).get("accel", {}) or {}
        enabled = ac.get("enabled", {}) or {}
        if not any(enabled.values()):
            return []
        rows = WHEELS
        cached = _manifest_cache
        if cached and cached[1] == _manifest_url(cfg):
            rows = cached[2]
        ns = [str(w.get("name", "")) for w in rows if w.get("name")]
        vers = _versions_cached(cfg, ns, timeout=6)
        if not vers:
            return []
        out: list[str] = []
        for w in rows:
            name = str(w.get("name", ""))
            if not name or not enabled.get(name) or name not in vers:
                continue
            for flag in w.get("args") or []:
                if flag and flag not in out:
                    out.append(str(flag))
        return out
    except Exception:  # noqa: BLE001
        return []


def _stream(cmd: list[str], emit, holder: dict | None) -> int:
    """流式运行 pip，逐行回报输出；holder['proc'] 供 UI 强行终止。"""
    try:
        p = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=_CREATE_NO_WINDOW,
        )
    except Exception as e:  # noqa: BLE001
        emit(str(e))
        return 1
    if holder is not None:
        holder["proc"] = p
    try:
        if p.stdout is not None:
            for line in p.stdout:
                emit(line.strip())
        return p.wait()
    except Exception:  # noqa: BLE001
        return 1
    finally:
        if holder is not None:
            holder["proc"] = None


def abort_install(holder: dict | None) -> None:
    """终止正在进行的安装（Windows 连带子进程树）。"""
    if not holder:
        return
    holder["killed"] = True
    p = holder.get("proc")
    if p is None:
        return
    try:
        if p.poll() is None:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(p.pid)],
                    capture_output=True, creationflags=_CREATE_NO_WINDOW, timeout=10,
                )
            else:  # pragma: no cover
                p.kill()
    except Exception:  # noqa: BLE001
        pass


def _download(url: str, dest: Path, sha256: str, emit) -> bool:
    """下载直链 wheel 并按需做 sha256 校验。"""
    try:
        emit(f"正在下载 {url}")
        h = hashlib.sha256()
        with urllib.request.urlopen(url, timeout=60) as resp, open(dest, "wb") as f:
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
        digest = h.hexdigest()
        if sha256 and digest.lower() != str(sha256).lower():
            emit(f"校验失败：期望 {sha256}，实际 {digest}")
            return False
        emit(f"下载完成，已校验 sha256 {digest[:16]}…")
        return True
    except Exception as e:  # noqa: BLE001
        emit(f"下载失败：{e}")
        return False


def uninstall_wheel(cfg: dict, item: dict, progress=None) -> dict:
    """卸载单个组件：流式 pip uninstall，支持 holder 强行终止，返回 {ok, message, log}。"""
    lines: list[str] = []

    def emit(text) -> None:
        s = str(text or "").strip()
        if not s:
            return
        lines.append(s)
        if len(lines) > 600:
            del lines[:300]
        if progress is not None:
            try:
                progress(s)
            except Exception:  # noqa: BLE001
                pass

    name = str(item.get("name", "") or "")
    holder = item.get("holder") if isinstance(item.get("holder"), dict) else None
    py = runtime.comfy_python(cfg)
    if not py.exists():
        return {"ok": False, "message": "找不到整合包 Python，无法卸载加速组件", "log": ""}
    if holder is not None:
        holder["killed"] = False

    pkg_name = str(item.get("spec") or item.get("name") or "")
    cmd = [str(py), "-m", "pip", "uninstall", "-y", "--disable-pip-version-check", "--no-input", pkg_name]
    emit(">> " + " ".join(cmd))
    rc = _stream(cmd, emit, holder)
    killed = bool(holder and holder.get("killed"))
    if rc == 0:
        invalidate_cache()
        return {"ok": True, "message": f"{name} 卸载完成", "log": "\n".join(lines[-120:])}
    return {
        "ok": False,
        "message": f"{name} 已终止" if killed else f"{name} 卸载失败（退出码 {rc}），请查看日志",
        "log": "\n".join(lines[-120:]),
    }


def install_wheel(cfg: dict, item: dict, progress=None, force: bool = False) -> dict:
    """安装/修复单个组件：主备 PyPI 源流式 pip install；直链 wheel 先下载校验。

    item 可带 holder 字典（{'proc': Popen|None, 'killed': bool}）以支持强行终止。
    返回 {ok, message, log}。
    """
    lines: list[str] = []

    def emit(text) -> None:
        s = str(text or "").strip()
        if not s:
            return
        lines.append(s)
        if len(lines) > 600:
            del lines[:300]
        if progress is not None:
            try:
                progress(s)
            except Exception:  # noqa: BLE001
                pass

    name = str(item.get("name", "") or "")
    holder = item.get("holder") if isinstance(item.get("holder"), dict) else None
    py = runtime.comfy_python(cfg)
    if not py.exists():
        return {"ok": False, "message": "找不到整合包 Python，无法安装加速组件", "log": ""}
    if holder is not None:
        holder["killed"] = False

    mirrors = (cfg.get("defaults", {}) or {}).get("mirrors", {}) or {}
    sources: list[str] = []
    for key in ("pypi", "pypi_fallback"):
        m = str(mirrors.get(key, "") or "").strip()
        if m and m not in sources:
            sources.append(m)
    sources.append("")  # 最后退回 pip 默认源

    base = [str(py), "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
    if force:
        base.append("--force-reinstall")

    url = str(item.get("url", "") or "")
    target = str(item.get("spec") or name)
    tmp: tempfile.TemporaryDirectory | None = None
    try:
        if url.startswith(("http://", "https://")):
            wheel_name = str(item.get("wheel", "") or "").split("/")[-1] or (name + ".whl")
            tmp = tempfile.TemporaryDirectory(prefix="accel_wheel_")
            dest = Path(tmp.name) / wheel_name
            if not _download(url, dest, str(item.get("sha256", "") or ""), emit):
                return {"ok": False, "message": f"{name} 轮子下载或校验失败", "log": "\n".join(lines[-120:])}
            target = str(dest)

        for src in sources:
            if holder is not None and holder.get("killed"):
                break
            cmd = base + (["-i", src] if src else []) + [target]
            emit(">> " + " ".join(cmd))
            rc = _stream(cmd, emit, holder)
            if rc == 0:
                invalidate_cache()
                return {"ok": True, "message": f"{name} 安装完成", "log": "\n".join(lines[-120:])}
            emit(f"源 {src or 'pip 默认源'} 安装失败（退出码 {rc}），尝试下一个源")
        killed = bool(holder and holder.get("killed"))
        return {
            "ok": False,
            "message": f"{name} 已终止" if killed else f"{name} 安装失败，请查看日志或检查网络/镜像设置",
            "log": "\n".join(lines[-120:]),
        }
    finally:
        if tmp is not None:
            try:
                tmp.cleanup()
            except Exception:  # noqa: BLE001
                pass
