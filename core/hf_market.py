"""F2 HuggingFace 镜像源市场：搜索、列文件、生成直链。

所有网络访问使用标准库 urllib 且带短超时；失败时返回可读错误项而非抛异常：
    search / list_files 出错时返回 [{"error": "可读的中文错误"}]；
    last_error() 返回最近一次错误文本（无错误时为 ""）。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

_UA = "ComfyUILauncher/3.0 (+hf-market)"
_DEFAULT_MIRROR = "https://hf-mirror.com"
_TIMEOUT = 8
_SHORT_TIMEOUT = 5
_LAST_ERROR = ""


def _err(msg: str) -> list[dict]:
    global _LAST_ERROR
    _LAST_ERROR = msg
    return [{"error": msg}]


def last_error() -> str:
    """最近一次网络错误的可读文本；成功调用后清空。"""
    return _LAST_ERROR


def mirror(cfg) -> str:
    """从 defaults.mirrors.huggingface 读取镜像源，缺省 hf-mirror。"""
    try:
        m = (cfg or {}).get("defaults", {}).get("mirrors", {}).get("huggingface", "")
    except Exception:  # noqa: BLE001
        m = ""
    return str(m or _DEFAULT_MIRROR).strip().rstrip("/") or _DEFAULT_MIRROR


def _get_json(url: str, timeout: int = _TIMEOUT):
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(4 * 1024 * 1024)
    return json.loads(raw.decode("utf-8", "replace"))


def _fail(exc: Exception, what: str) -> list[dict]:
    if isinstance(exc, urllib.error.HTTPError):
        return _err(f"{what}失败：服务器返回 {exc.code}，可稍后重试或切换镜像源")
    if isinstance(exc, urllib.error.URLError):
        return _err(f"{what}失败：网络不可用或超时（{exc.reason}），请检查网络后重试")
    if isinstance(exc, (TimeoutError, OSError)):
        return _err(f"{what}失败：连接超时，请稍后重试")
    return _err(f"{what}失败：{exc}")


def search(cfg, keyword: str, limit: int = 30) -> list[dict]:
    """按关键词搜索模型仓库，返回 [{id, label, downloads, likes, pipeline_tag, url}]。"""
    global _LAST_ERROR
    kw = str(keyword or "").strip()
    if not kw:
        return []
    try:
        n = max(1, min(100, int(limit or 30)))
    except (TypeError, ValueError):
        n = 30
    base = mirror(cfg)
    qs = urllib.parse.urlencode({"search": kw, "limit": n, "full": "false"})
    try:
        data = _get_json(f"{base}/api/models?{qs}")
    except Exception as e:  # noqa: BLE001
        return _fail(e, "模型市场搜索")
    if not isinstance(data, list):
        return _err("模型市场返回的数据格式异常，请稍后重试")
    _LAST_ERROR = ""
    out: list[dict] = []
    for item in data[:n]:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("id") or item.get("modelId") or "").strip()
        if not rid:
            continue
        out.append({
            "id": rid,
            "label": rid,
            "downloads": item.get("downloads", 0),
            "likes": item.get("likes", 0),
            "pipeline_tag": item.get("pipeline_tag") or "",
            "url": f"{base}/{rid}",
        })
    return out


def resolve_url(cfg, repo_id: str, filename: str) -> str:
    """生成 {mirror}/{repo_id}/resolve/main/{filename} 直链。"""
    base = mirror(cfg)
    rid = "/".join(urllib.parse.quote(s, safe="") for s in str(repo_id or "").strip().strip("/").split("/") if s)
    fn = "/".join(urllib.parse.quote(s, safe="") for s in str(filename or "").strip().lstrip("/").split("/") if s)
    return f"{base}/{rid}/resolve/main/{fn}"


def _tree_files(cfg, repo_id: str) -> list[dict] | None:
    base = mirror(cfg)
    rid = urllib.parse.quote(str(repo_id or "").strip(), safe="/")
    url = f"{base}/api/models/{rid}/tree/main?recursive=true&expand=false"
    data = _get_json(url, _SHORT_TIMEOUT)
    if not isinstance(data, list):
        return None
    rows: list[dict] = []
    for it in data:
        if not isinstance(it, dict) or it.get("type") == "directory":
            continue
        name = str(it.get("path") or it.get("name") or "").strip()
        if not name:
            continue
        size = it.get("size") or 0
        lfs = it.get("lfs") or {}
        if isinstance(lfs, dict) and lfs.get("size"):
            size = lfs["size"]
        rows.append({"filename": name, "size": size})
    return rows


def _sibling_files(cfg, repo_id: str) -> list[dict] | None:
    base = mirror(cfg)
    rid = urllib.parse.quote(str(repo_id or "").strip(), safe="/")
    data = _get_json(f"{base}/api/models/{rid}", _SHORT_TIMEOUT)
    if not isinstance(data, dict):
        return None
    sib = data.get("siblings") or []
    if not isinstance(sib, list):
        return None
    return [{"filename": str(it.get("rfilename") or "").strip(), "size": 0}
            for it in sib if isinstance(it, dict) and it.get("rfilename")]


def list_files(cfg, repo_id: str) -> list[dict]:
    """列出仓库文件，返回 [{filename, name, size, type, category, url}]。"""
    global _LAST_ERROR
    rid = str(repo_id or "").strip()
    if not rid:
        return []
    rows: list[dict] | None = None
    err: Exception | None = None
    for fetch in (_tree_files, _sibling_files):
        try:
            rows = fetch(cfg, rid)
        except Exception as e:  # noqa: BLE001
            err = e
            rows = None
        if rows is not None:
            break
    if rows is None:
        return _fail(err or RuntimeError("未获取到仓库文件"), "读取仓库文件")
    _LAST_ERROR = ""
    from core.workflow import category_for_name  # 延迟导入，避免模块初始化时循环依赖

    out: list[dict] = []
    for r in rows:
        name = r["filename"]
        out.append({
            "filename": name,
            "name": name.rsplit("/", 1)[-1],
            "size": r.get("size") or 0,
            "type": name.rsplit(".", 1)[-1].lower() if "." in name else "",
            "category": category_for_name(name),
            "url": resolve_url(cfg, rid, name),
        })
    out.sort(key=lambda x: (x["type"] not in ("safetensors", "ckpt", "gguf", "pt", "pth", "bin"), x["filename"].lower()))
    return out
