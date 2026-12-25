"""C1/C2 基础：ComfyUI 工作流 JSON 解析、缺失节点与模型检测、高清节点图自绘。

对外接口：
    analyze(cfg, path_or_text) -> dict
    render_graph(workflow, width=1600, height=1000, pal=None) -> GraphPixmap（含 export_png）
    normalize(data) / local_models(cfg) / installed_nodes(cfg) / node_repos(cfg)
    category_for_name(name) / category_for_field(field) / models_dir(cfg) / custom_nodes_dir(cfg)

所有函数都不抛异常；联网只做短超时尝试，失败时优雅降级到本机缓存与启发式扫描。
"""
from __future__ import annotations

import ast
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap

from core import branding, gitops

_UA = "ComfyUILauncher/3.0 (+workflow)"
_NODE_MAP_URL = "https://raw.githubusercontent.com/ltdrdata/ComfyUI-Manager/main/extension-node-map.json"
_NET_TIMEOUT = 4
_REPO_CACHE: dict = {"ts": 0.0, "map": {}}

# 常见模型引用字段 -> models 下的分类目录
MODEL_FIELDS = {
    "ckpt_name": "checkpoints", "checkpoint": "checkpoints", "model_name": "checkpoints",
    "lora_name": "loras", "lora": "loras",
    "vae_name": "vae", "vae": "vae",
    "control_net_name": "controlnet", "controlnet": "controlnet",
    "unet_name": "diffusion_models", "unet": "diffusion_models",
    "clip": "clip", "clip_name": "clip", "clip1": "clip", "clip2": "clip",
    "clip_vision_name": "clip_vision", "clip_vision": "clip_vision",
    "embedding_name": "embeddings", "upscale_model_name": "upscale_models",
    "style_model_name": "style_models", "gligen_name": "gligen",
    "text_encoder_name": "text_encoders", "diffusion_model": "diffusion_models",
}
MODEL_EXT = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".onnx", ".sft", ".vae", ".safetensors.index.json")
CATEGORIES = (
    "checkpoints", "loras", "vae", "controlnet", "diffusion_models", "unet", "clip", "clip_vision",
    "embeddings", "upscale_models", "style_models", "configs", "hypernetworks", "text_encoders",
    "gligen", "photomaker", "animatediff_models",
)
_URL_KEYS = ("url", "download_url", "direct_url", "hf_url", "link", "download")

# ComfyUI 内置节点（无需插件）
BUILTIN_NODES = frozenset({
    "KSampler", "KSamplerAdvanced", "CheckpointLoader", "CheckpointLoaderSimple", "CheckpointSave",
    "CLIPTextEncode", "CLIPTextEncodeSDXL", "CLIPSetLastLayer", "CLIPVisionEncode", "CLIPLoader",
    "VAELoader", "VAEEncode", "VAEDecode", "VAEEncodeTiled", "VAEDecodeTiled", "EmptyLatentImage",
    "LatentUpscale", "LatentUpscaleBy", "LatentComposite", "LatentCrop", "LatentRotate", "LatentFlip",
    "LoraLoader", "LoraLoaderModelOnly", "SaveImage", "PreviewImage", "LoadImage", "LoadImageMask",
    "ImageScale", "ImageScaleBy", "ImageInvert", "ImageComposite", "ImageCrop", "ImageRotate",
    "ControlNetLoader", "ControlNetApply", "ControlNetApplyAdvanced", "DiffControlNetLoader",
    "UNETLoader", "DualCLIPLoader", "TripleCLIPLoader", "CLIPVisionLoader", "StyleModelLoader",
    "StyleModelApply", "UpscaleModelLoader", "ImageUpscaleWithModel", "ConditioningCombine",
    "ConditioningAverage", "ConditioningConcat", "ConditioningSetArea", "ConditioningSetMask",
    "ConditioningZeroOut", "ConditioningSetAreaPercentage", "SamplerCustom", "BasicScheduler",
    "BasicGuider", "SplitSigmas", "FluxGuidance", "CFGGuider", "RandomNoise", "DisableNoise",
    "ModelSamplingDiscrete", "ModelSamplingFlux", "ModelSamplingSD3", "VAEDecodeAudio",
    "EmptySD3LatentImage", "Note", "PrimitiveNode", "Reroute", "MarkdownNote", "SetNode", "GetNode",
    "OutputString", "PreviewAny", "LoadAudio", "SaveAudio", "EmptyLatentAudio", "CLIPTextEncodeFlux",
})


# ---------------- 路径与分类 ----------------
def comfy_root(cfg) -> Path:
    try:
        root = str((cfg or {}).get("defaults", {}).get("comfyui_root", "") or "")
    except Exception:  # noqa: BLE001
        root = ""
    return Path(root) / "ComfyUI" if root else Path()


def models_dir(cfg) -> Path:
    return comfy_root(cfg) / "models"


def custom_nodes_dir(cfg) -> Path:
    return comfy_root(cfg) / "custom_nodes"


def category_for_field(field: str) -> str:
    key = str(field or "").strip().lower()
    if key in MODEL_FIELDS:
        return MODEL_FIELDS[key]
    for token, cat in (("lora", "loras"), ("vae", "vae"), ("control", "controlnet"),
                       ("clip_vision", "clip_vision"), ("clip", "clip"), ("unet", "diffusion_models"),
                       ("upscale", "upscale_models"), ("embedding", "embeddings")):
        if token in key:
            return cat
    return "checkpoints"


def category_for_name(name: str) -> str:
    s = str(name or "").lower()
    ext = s.rsplit(".", 1)[-1] if "." in s else ""
    if "lora" in s:
        return "loras"
    if "control" in s or "canny" in s or "depth" in s and "controlnet" in s:
        return "controlnet"
    if "clip_vision" in s or "clip-vision" in s:
        return "clip_vision"
    if "vae" in s:
        return "vae"
    if "upscale" in s or "esrgan" in s:
        return "upscale_models"
    if "embedding" in s or "textual_inversion" in s:
        return "embeddings"
    if "unet" in s or "diffusion" in s or ext == "gguf":
        return "diffusion_models"
    if "clip" in s or "text_encoder" in s or "t5" in s:
        return "clip"
    return "checkpoints"


def _is_model_name(s: str) -> bool:
    v = str(s or "").strip()
    if not v or len(v) > 300 or "\n" in v:
        return False
    low = v.lower()
    return low.endswith(MODEL_EXT)


# ---------------- JSON 解析 ----------------
def _load_text(path_or_text) -> tuple[str, str]:
    """把路径或 JSON 文本统一成文本；返回 (text, 警告)。"""
    raw = str(path_or_text or "")
    if len(raw) < 4096 and ("\n" not in raw and "\r" not in raw) and (raw.lower().endswith(".json") or os.path.sep in raw):
        try:
            p = Path(raw)
            if p.is_file():
                return p.read_text(encoding="utf-8", errors="replace"), ""
        except OSError as e:
            return "", f"读取文件失败：{e}"
    return raw, ""


def normalize(data) -> dict:
    """把界面格式（nodes/links）与 API/prompt 格式统一成带坐标的节点图。"""
    empty = {"nodes": [], "links": [], "normalized": True, "format": "unknown"}
    if not isinstance(data, dict):
        return empty
    if data.get("normalized"):
        return data

    # 界面格式
    if isinstance(data.get("nodes"), list):
        nodes = []
        for n in data["nodes"]:
            if not isinstance(n, dict):
                continue
            pos = n.get("pos") or [0, 0]
            try:
                xy = [float(pos[0]), float(pos[1])]
            except (TypeError, ValueError, IndexError):
                xy = [0.0, 0.0]
            raw_inputs = n.get("inputs")
            inputs: dict = dict(raw_inputs) if isinstance(raw_inputs, dict) else {}
            widgets = n.get("widgets_values")
            if isinstance(widgets, list):
                inputs = dict(inputs)
                inputs["widgets_values"] = widgets
            nodes.append({
                "id": str(n.get("id", "")),
                "type": str(n.get("type") or n.get("class_type") or "").strip(),
                "title": str(n.get("title") or n.get("type") or "").strip(),
                "pos": xy,
                "inputs": inputs,
            })
        links = []
        for lk in data.get("links") or []:
            if isinstance(lk, (list, tuple)) and len(lk) >= 5:
                links.append({"from": str(lk[1]), "to": str(lk[3]), "label": str(lk[5]) if len(lk) > 5 else ""})
            elif isinstance(lk, dict):
                links.append({"from": str(lk.get("origin_id") or lk.get("from") or ""),
                             "to": str(lk.get("target_id") or lk.get("to") or ""),
                             "label": str(lk.get("type") or "")})
        return {"nodes": nodes, "links": links, "normalized": True, "format": "ui"}

    # API / prompt 格式：节点 id -> {class_type, inputs}
    prompt = data.get("prompt") if isinstance(data.get("prompt"), dict) else data
    if not isinstance(prompt, dict):
        return empty
    entries = [(str(k), v) for k, v in prompt.items() if isinstance(v, dict) and ("class_type" in v or "inputs" in v)]
    if not entries:
        return empty
    ids = [k for k, _ in entries]
    depth = dict.fromkeys(ids, 0)
    inputs_map = {k: (v.get("inputs") if isinstance(v.get("inputs"), dict) else {}) for k, v in entries}
    for _ in range(min(64, len(ids) + 1)):
        changed = False
        for k in ids:
            for val in inputs_map[k].values():
                if isinstance(val, list) and len(val) == 2 and str(val[0]) in depth:
                    want = depth[str(val[0])] + 1
                    if want > depth[k]:
                        depth[k] = want
                        changed = True
        if not changed:
            break
    groups: dict[int, list[str]] = {}
    for k in ids:
        groups.setdefault(depth[k], []).append(k)
    nodes, links = [], []
    for layer, keys in sorted(groups.items()):
        for row, k in enumerate(sorted(keys)):
            v = dict(prompt[k])
            nodes.append({
                "id": k,
                "type": str(v.get("class_type") or "").strip(),
                "title": str(v.get("title") or v.get("class_type") or "").strip(),
                "pos": [float(layer * 340), float(row * 150)],
                "inputs": inputs_map[k],
            })
            for slot, val in inputs_map[k].items():
                if isinstance(val, list) and len(val) == 2 and str(val[0]) in depth:
                    links.append({"from": str(val[0]), "to": k, "label": str(slot)})
    return {"nodes": nodes, "links": links, "normalized": True, "format": "api"}


def _scan_value(field: str, val, node_type: str, models: list[dict], links: dict[str, str], depth: int = 0) -> None:
    if depth > 4 or val is None:
        return
    if isinstance(val, dict):
        # {"url": ..., "name": ...} 形式的模型描述
        fname = ""
        url = ""
        for k, v in val.items():
            lk = str(k).lower()
            if isinstance(v, str) and _is_model_name(v) and lk not in _URL_KEYS:
                fname = v
            if isinstance(v, str) and lk in _URL_KEYS and v.lower().startswith(("http://", "https://")):
                url = v
        if fname:
            _add_model(fname, field, node_type, models, links, url)
        for k, v in val.items():
            _scan_value(str(k), v, node_type, models, links, depth + 1)
        return
    if isinstance(val, (list, tuple)):
        # API 格式连线引用 [node_id, slot]，不作为模型名
        if len(val) == 2 and isinstance(val[1], (int, float)) and str(val[0]).replace(".", "", 1).isdigit():
            return
        for item in val[:200]:
            _scan_value(field, item, node_type, models, links, depth + 1)
        return
    if not isinstance(val, str):
        return
    s = val.strip()
    if not s or len(s) > 500:
        return
    low = s.lower()
    if low.startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(s)
        name = urllib.parse.unquote(Path(parsed.path).name)
        if _is_model_name(name):
            links[name] = s
            links[urllib.parse.unquote(parsed.path.lstrip("/"))] = s
            _add_model(name, field, node_type, models, links, s)
        return
    if _is_model_name(s) or (str(field).lower() in MODEL_FIELDS and s and not s.startswith("[") and len(s) < 200):
        _add_model(s, field, node_type, models, links, "")


def _add_model(name: str, field: str, node_type: str, models: list[dict], links: dict[str, str], url: str) -> None:
    clean = str(name or "").replace("\\", "/").strip()
    if not clean:
        return
    fname = clean.rsplit("/", 1)[-1]
    known_field = str(field).lower() in MODEL_FIELDS
    cat = category_for_field(field) if known_field else category_for_name(fname)
    if url:
        links[fname] = url
        links[clean] = url
    for m in models:
        if m["name"].lower() == fname.lower():
            if known_field and m.get("category") != cat:
                m["category"] = cat
            if url and not m.get("url"):
                m["url"] = url
            return
    models.append({"name": fname, "field": str(field), "category": cat, "node": node_type, "url": url or links.get(fname, "")})


def _collect(graph: dict, raw: dict) -> tuple[list[str], list[dict], dict[str, str]]:
    types: list[str] = []
    models: list[dict] = []
    direct: dict[str, str] = {}
    for n in graph.get("nodes") or []:
        t = str(n.get("type") or "").strip()
        if t and t not in types:
            types.append(t)
        for k, v in (n.get("inputs") or {}).items():
            _scan_value(str(k), v, t, models, direct)
    # 部分工作流额外带 models 元数据（含下载地址）
    extra = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(extra, list):
        meta = raw.get("metadata") if isinstance(raw, dict) else None
        extra = meta.get("models") if isinstance(meta, dict) else None
    if isinstance(extra, list):
        for item in extra[:200]:
            _scan_value("models", item, "", models, direct)
    for m in models:
        if not m.get("url"):
            m["url"] = direct.get(m["name"], "")
    return types, models, direct


# ---------------- 本地环境扫描 ----------------
def local_models(cfg) -> set[str]:
    """扫描 models 下各分类目录，返回小写文件名集合（含相对路径）。"""
    base = models_dir(cfg)
    found: set[str] = set()
    if not base.is_dir():
        return found
    count = 0
    for cur, dirs, files in os.walk(base):
        rel = os.path.relpath(cur, base)
        depth = 0 if rel == "." else rel.count(os.path.sep) + 1
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
        if depth >= 3:
            dirs[:] = []
        for f in files:
            found.add(f.lower())
            if rel != ".":
                found.add(os.path.join(rel, f).lower().replace("\\", "/"))
            count += 1
            if count > 30000:
                return found
    return found


def installed_nodes(cfg) -> dict[str, str]:
    """启发式扫描已装插件 Python 文件里的 NODE_CLASS_MAPPINGS，返回 {节点类名: 插件目录名}。"""
    base = custom_nodes_dir(cfg)
    out: dict[str, str] = {}
    if not base.is_dir():
        return out
    scanned = 0
    for cur, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("__pycache__", "node_modules")]
        rel = os.path.relpath(cur, base)
        if rel.count(os.path.sep) >= 3:
            dirs[:] = []
            continue
        plugin = "" if rel == "." else rel.split(os.path.sep)[0]
        for fn in files:
            if not fn.endswith(".py") or scanned >= 600:
                continue
            scanned += 1
            try:
                tree = ast.parse((Path(cur) / fn).read_text(encoding="utf-8", errors="replace"))
            except (OSError, SyntaxError, ValueError):
                continue
            for node in ast.walk(tree):
                target = None
                value = None
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    if node.targets[0].id == "NODE_CLASS_MAPPINGS":
                        target, value = node.targets[0].id, node.value
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in ("update",) and isinstance(node.func.value, ast.Name):
                        if node.func.value.id == "NODE_CLASS_MAPPINGS" and node.args:
                            target, value = node.func.value.id, node.args[0]
                if target is None or not isinstance(value, ast.Dict):
                    continue
                for key in value.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.strip():
                        out.setdefault(key.value.strip(), plugin)
    return out


def _parse_node_map(data) -> dict[str, str]:
    """解析 ComfyUI-Manager 的 extension-node-map：{仓库地址: [[节点类名...], 元数据]}。"""
    out: dict[str, str] = {}
    if not isinstance(data, dict):
        return out
    for repo, val in data.items():
        url = str(repo or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        names: list[str] = []
        if isinstance(val, (list, tuple)):
            for part in val:
                if isinstance(part, (list, tuple)):
                    names += [str(x) for x in part if isinstance(x, str)]
                elif isinstance(part, str):
                    names.append(part)
        elif isinstance(val, dict):
            raw = val.get("nodes") or val.get("node_types") or []
            if isinstance(raw, (list, tuple)):
                names = [str(x) for x in raw if isinstance(x, str)]
        for n in names:
            if n.strip():
                out.setdefault(n.strip(), url)
    return out


def _local_node_map(cfg) -> dict[str, str]:
    base = custom_nodes_dir(cfg)
    if not base.is_dir():
        return {}
    candidates = [
        base / "ComfyUI-Manager" / "extension-node-map.json",
        base / "ComfyUI-Manager" / "node_db" / "extension-node-map.json",
        base / "ComfyUI-Manager" / "custom-node-list.json",
    ]
    try:
        candidates += list(base.glob("*/extension-node-map.json"))[:10]
    except OSError:
        pass
    out: dict[str, str] = {}
    for p in candidates:
        try:
            if not p.is_file() or p.stat().st_size > 12 * 1024 * 1024:
                continue
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if p.name == "custom-node-list.json" and isinstance(data, dict):
            items = data.get("custom_nodes") or []
            if isinstance(items, list):
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    repo = ""
                    for f in it.get("files") or []:
                        if isinstance(f, str) and f.startswith(("http://", "https://")):
                            repo = f.rsplit("/", 1)[0] if f.endswith(".git") else f
                            break
                    if repo:
                        for key in (it.get("nodename") or "", it.get("title") or ""):
                            if key:
                                out.setdefault(str(key), repo)
            continue
        out.update({k: v for k, v in _parse_node_map(data).items() if k not in out})
    return out


def _remote_node_map(cfg) -> dict[str, str]:
    now = time.monotonic()
    if now - float(_REPO_CACHE.get("ts") or 0) < 600 and isinstance(_REPO_CACHE.get("map"), dict):
        return dict(_REPO_CACHE["map"])
    urls = [_NODE_MAP_URL]
    try:
        proxy = str((cfg or {}).get("defaults", {}).get("mirrors", {}).get("github_proxy", "") or "").rstrip("/")
        if proxy:
            urls.append(f"{proxy}{_NODE_MAP_URL}")
    except Exception:  # noqa: BLE001
        pass
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=_NET_TIMEOUT) as resp:
                raw = resp.read(8 * 1024 * 1024)
            parsed = _parse_node_map(json.loads(raw.decode("utf-8", "replace")))
            if parsed:
                _REPO_CACHE["ts"] = now
                _REPO_CACHE["map"] = dict(parsed)
                return parsed
        except Exception:  # noqa: BLE001
            continue
    _REPO_CACHE["ts"] = now
    _REPO_CACHE["map"] = {}
    return {}


def node_repos(cfg, installed: dict[str, str] | None = None) -> tuple[dict[str, dict], list[str]]:
    """节点 -> 插件仓库信息；本地 Manager 缓存优先，GitHub raw 次之，最后靠已装插件启发式。"""
    warnings: list[str] = []
    local_map = _local_node_map(cfg)
    result: dict[str, dict] = {k: {"repo": v, "plugin": "", "source": "manager-cache"} for k, v in local_map.items()}
    if not local_map:
        remote = _remote_node_map(cfg)
        if remote:
            result = {k: {"repo": v, "plugin": "", "source": "github"} for k, v in remote.items()}
        else:
            warnings.append("未能读取 ComfyUI-Manager 节点映射（本机缓存与在线拉取均不可用），将按已装插件推断")
    installed = installed_nodes(cfg) if installed is None else installed
    for cls, plugin in installed.items():
        info = result.get(cls)
        if info:
            info["plugin"] = plugin
        else:
            result[cls] = {"repo": "", "plugin": plugin, "source": "local"}
    return result, warnings


# ---------------- 主分析入口 ----------------
def analyze(cfg, path_or_text) -> dict:
    """解析工作流并产出 {nodes, models, missing_nodes, missing_models, direct_links, warnings, graph}。"""
    warnings: list[str] = []
    text, warn = _load_text(path_or_text)
    if warn:
        warnings.append(warn)
    raw: dict = {}
    try:
        parsed = json.loads(text) if text.strip() else {}
        if isinstance(parsed, dict):
            raw = parsed
        else:
            warnings.append("工作流 JSON 顶层不是对象，已跳过解析")
    except ValueError as e:
        warnings.append(f"JSON 解析失败：{e}")
    graph = normalize(raw)
    if not graph["nodes"]:
        warnings.append("未识别到工作流节点，请确认是 ComfyUI 导出的 JSON（界面格式或 API 格式）")

    types, models, direct = _collect(graph, raw)
    have = local_models(cfg)
    installed = installed_nodes(cfg)
    repos, rwarn = node_repos(cfg, installed)
    warnings.extend(rwarn)
    customs = custom_nodes_dir(cfg)
    git_exe = gitops.find_git(cfg)

    missing_nodes: list[dict] = []
    repo_probe: dict[str, str] = {}
    for t in types:
        if t in BUILTIN_NODES or t in installed:
            continue
        info = repos.get(t) or {}
        repo = str(info.get("repo") or "")
        plugin = str(info.get("plugin") or "")
        if not repo and plugin:
            if plugin not in repo_probe:
                try:
                    repo_probe[plugin] = gitops.remote_url(customs / plugin, git_exe=git_exe) or ""
                except Exception:  # noqa: BLE001
                    repo_probe[plugin] = ""
            repo = repo_probe[plugin]
        missing_nodes.append({"name": t, "repo": repo, "plugin": plugin, "source": str(info.get("source") or "unknown")})

    if not customs.is_dir():
        warnings.append(f"未找到插件目录：{customs}，节点检测结果可能不完整")
    if not models_dir(cfg).is_dir():
        warnings.append(f"未找到模型目录：{models_dir(cfg)}，模型检测结果可能不完整")

    missing_models: list[dict] = []
    for m in models:
        name = m["name"]
        if name.lower() in have or name.lower().replace("\\", "/") in have:
            continue
        item = dict(m)
        item["url"] = m.get("url") or direct.get(name, "")
        item["dest_dir"] = str(models_dir(cfg) / item["category"])
        missing_models.append(item)
    direct_links = {k: v for k, v in direct.items() if v}
    if not missing_nodes and not missing_models and not warnings:
        warnings.append("未发现缺失项，可直接使用该工作流")
    return {
        "nodes": types,
        "models": models,
        "missing_nodes": missing_nodes,
        "missing_models": missing_models,
        "direct_links": direct_links,
        "warnings": warnings,
        "graph": graph,
        "format": graph.get("format", "unknown"),
    }


# ---------------- 高清节点图 ----------------
class GraphPixmap:
    """可绘制对象：持有一张高清 QPixmap，并支持导出 PNG。"""

    def __init__(self, pixmap: QPixmap):
        self.pixmap = pixmap

    def export_png(self, path) -> bool:
        try:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            return bool(self.pixmap.save(str(p), "PNG"))
        except (OSError, RuntimeError):
            return False


def render_graph(workflow, width: int = 1600, height: int = 1000, pal: dict | None = None) -> GraphPixmap:
    """自绘高清节点图（矩形节点、标题、连线）；颜色全部来自 core.branding 主题调色板。"""
    colors = pal if isinstance(pal, dict) else branding.palette_for("dark")
    graph = normalize(workflow) if isinstance(workflow, dict) else {"nodes": [], "links": []}
    nodes = graph.get("nodes") or []
    links = graph.get("links") or []
    w, h = max(320, int(width or 1600)), max(240, int(height or 1000))
    pm = QPixmap(w, h)
    pm.fill(QColor(colors["bg"]))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)

    if not nodes:
        f = QFont()
        f.setPointSize(16)
        p.setFont(f)
        p.setPen(QPen(QColor(colors["muted"])))
        p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "拖入 ComfyUI 工作流 JSON 查看节点图")
        p.end()
        return GraphPixmap(pm)

    xs = [float(n.get("pos", [0, 0])[0]) for n in nodes]
    ys = [float(n.get("pos", [0, 0])[1]) for n in nodes]
    min_x, min_y = min(xs), min(ys)
    nw, nh = 250.0, 96.0
    span_x = max(1.0, max(xs) - min_x + nw)
    span_y = max(1.0, max(ys) - min_y + nh)
    pad = 60.0
    scale = min((w - 2 * pad) / span_x, (h - 2 * pad) / span_y, 1.4)
    font = QFont()
    font.setFamily("Microsoft YaHei")
    font.setPointSizeF(max(8.0, 12.0 * scale))
    small = QFont(font)
    small.setPointSizeF(max(7.0, 9.0 * scale))
    p.setFont(font)

    rects: dict[str, tuple[float, float, float, float]] = {}
    for n in nodes:
        x = pad + (float(n.get("pos", [0, 0])[0]) - min_x) * scale
        y = pad + (float(n.get("pos", [0, 0])[1]) - min_y) * scale
        rects[str(n.get("id", ""))] = (x, y, nw * scale, nh * scale)

    # 连线（贝塞尔曲线）
    link_pen = QPen(QColor(colors["accent"]))
    link_pen.setWidthF(max(1.0, 1.6 * scale))
    for lk in links:
        a = rects.get(str(lk.get("from", "")))
        b = rects.get(str(lk.get("to", "")))
        if a is None or b is None:
            continue
        x1, y1 = a[0] + a[2], a[1] + a[3] * 0.5
        x2, y2 = b[0], b[1] + b[3] * 0.5
        path = QPainterPath(QPointF(x1, y1))
        dx = max(30.0 * scale, abs(x2 - x1) * 0.45)
        path.cubicTo(QPointF(x1 + dx, y1), QPointF(x2 - dx, y2), QPointF(x2, y2))
        p.setPen(link_pen)
        p.drawPath(path)

    # 节点矩形 + 标题条 + 文字
    border = QPen(QColor(colors["card_border"]))
    border.setWidthF(max(1.0, 1.2 * scale))
    for n in nodes:
        x, y, rw, rh = rects[str(n.get("id", ""))]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(colors["card_bg"]))
        p.drawRoundedRect(QRectF(x, y, rw, rh), 8 * scale, 8 * scale)
        p.setPen(border)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(x, y, rw, rh), 8 * scale, 8 * scale)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(colors["primary"]))
        p.drawRoundedRect(QRectF(x, y, rw, 22 * scale), 6 * scale, 6 * scale)
        title = str(n.get("title") or n.get("type") or "节点")
        p.setFont(font)
        p.setPen(QPen(QColor(colors["primary_text"])))
        p.drawText(int(x + 8 * scale), int(y), int(rw - 14 * scale), int(22 * scale),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, title[:40])
        p.setFont(small)
        p.setPen(QPen(QColor(colors["text"])))
        p.drawText(int(x + 8 * scale), int(y + 26 * scale), int(rw - 14 * scale), int(24 * scale),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, str(n.get("type") or "")[:40])
        p.setPen(QPen(QColor(colors["muted"])))
        p.drawText(int(x + 8 * scale), int(y + 50 * scale), int(rw - 14 * scale), int(rh - 54 * scale),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, f"#{n.get('id', '')}"[:40])
    p.end()
    return GraphPixmap(pm)


_URL_RE = re.compile(r"https?://[^\s\"']+")


def extract_urls(text: str) -> list[str]:
    return _URL_RE.findall(str(text or ""))
