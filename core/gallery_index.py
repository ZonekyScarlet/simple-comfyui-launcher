"""输出图库：ComfyUI 成图自动汇总 + 提示词/模型/LoRA/排除词多维秒搜。

只用标准库 sqlite3（打包排除 PySide6.QtSql）；PNG 元数据用 struct/zlib 解析
tEXt / iTXt / zTXt 文本块，解析失败只记空值。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import struct
import time
import zlib
from pathlib import Path

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
VIDEO_EXT = {".mp4", ".webm", ".mkv", ".mov", ".avi", ".m4v"}
_BATCH = 200
_MAX_META = 4000

_COLUMNS = ("path", "name", "mtime", "size", "kind", "prompt", "negative_prompt", "model", "loras", "meta")
_FIELD_MAP = {
    "all": ["prompt", "negative_prompt", "model", "loras", "name"],
    "prompt": ["prompt"],
    "提示词": ["prompt"],
    "model": ["model"],
    "模型": ["model"],
    "lora": ["loras"],
    "loras": ["loras"],
    "LoRA": ["loras"],
    "negative": ["negative_prompt"],
    "negative_prompt": ["negative_prompt"],
    "排除词": ["negative_prompt"],
}


def db_path(cfg: dict) -> Path:
    """数据库路径：绝对直用；相对路径基于 comfyui_root/_launcher。"""
    d = cfg.get("defaults", {}) or {}
    g = d.get("gallery", {}) or {}
    raw = Path(str(g.get("db", "_launcher/gallery.sqlite3") or "_launcher/gallery.sqlite3"))
    if raw.is_absolute():
        return raw
    root = Path(str(d.get("comfyui_root", "") or ""))
    parts = raw.parts
    if parts and parts[0].lower() == "_launcher":
        return root / raw
    return root / "_launcher" / raw.name


def output_dir(cfg: dict) -> Path:
    """与 modules/mod_launch.py 一致：<comfyui_root>/ComfyUI/output。"""
    root = Path(str((cfg.get("defaults", {}) or {}).get("comfyui_root", "") or ""))
    return root / "ComfyUI" / "output"


def _ensure(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS items ("
        "path TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', mtime REAL NOT NULL DEFAULT 0,"
        "size INTEGER NOT NULL DEFAULT 0, kind TEXT NOT NULL DEFAULT 'image',"
        "prompt TEXT NOT NULL DEFAULT '', negative_prompt TEXT NOT NULL DEFAULT '',"
        "model TEXT NOT NULL DEFAULT '', loras TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '')"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_items_mtime ON items(mtime DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_items_kind ON items(kind)")
    conn.commit()


def _connect(cfg: dict, readonly: bool = False) -> sqlite3.Connection | None:
    p = db_path(cfg)
    if readonly:
        if not p.exists():
            return None
        try:
            return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=5)
        except Exception:  # noqa: BLE001
            return None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), timeout=15)
        _ensure(conn)
        return conn
    except Exception:  # noqa: BLE001
        return None


# ---------------- PNG 元数据 ----------------

def _png_texts(path: Path) -> dict[str, str]:
    """读取 PNG tEXt/iTXt/zTXt 块，返回 {keyword: text}；只读文本块，跳过 IDAT 数据。"""
    texts: dict[str, str] = {}
    try:
        with open(path, "rb") as f:
            if f.read(8) != b"\x89PNG\r\n\x1a\n":
                return texts
            while True:
                head = f.read(8)
                if len(head) < 8:
                    break
                length = struct.unpack(">I", head[:4])[0]
                ctype = head[4:8]
                if length > 32 * 1024 * 1024:
                    break
                if ctype == b"IDAT":
                    f.seek(length + 4, 1)
                    continue
                data = f.read(length)
                f.read(4)  # CRC
                if ctype in (b"tEXt", b"iTXt", b"zTXt") and data:
                    key, _, rest = data.partition(b"\0")
                    word = key.decode("latin-1", "replace").strip().lower()
                    body = ""
                    try:
                        if ctype == b"tEXt":
                            body = rest.decode("utf-8", "replace")
                        elif ctype == b"zTXt" and len(rest) >= 2:
                            body = zlib.decompress(rest[1:]).decode("utf-8", "replace")
                        elif ctype == b"iTXt" and len(rest) >= 3:
                            compressed = rest[0] == 1
                            tail = rest[2:]
                            _, _, tail = tail.partition(b"\0")  # 语言标签
                            _, _, tail = tail.partition(b"\0")  # 翻译关键字
                            raw = zlib.decompress(tail) if compressed else tail
                            body = raw.decode("utf-8", "replace")
                    except Exception:  # noqa: BLE001
                        body = ""
                    if word and body:
                        texts[word] = body
                if ctype == b"IEND":
                    break
    except Exception:  # noqa: BLE001
        return texts
    return texts


def _node_ref(value) -> str:
    if isinstance(value, (list, tuple)) and value:
        return str(value[0])
    if isinstance(value, (str, int)):
        return str(value)
    return ""


def _api_meta(obj: dict) -> dict:
    """从 ComfyUI API 格式（或 UI workflow）节点解析提示词/模型/LoRA/排除词。"""
    info = {"prompt": "", "negative_prompt": "", "model": "", "loras": "", "meta": ""}
    if not isinstance(obj, dict):
        return info
    nodes = obj.get("nodes") if isinstance(obj.get("nodes"), list) else None
    if nodes is None:
        by_id = {str(k): v for k, v in obj.items() if isinstance(v, dict)}
    else:
        by_id = {str(n.get("id", i)): n for i, n in enumerate(nodes) if isinstance(n, dict)}
    pos_ref, neg_ref = "", ""
    for v in by_id.values():
        ct = str(v.get("class_type", "") or v.get("type", "") or "")
        if ct in ("KSampler", "KSamplerAdvanced"):
            inp = v.get("inputs") or {}
            if isinstance(inp, dict):
                pos_ref = _node_ref(inp.get("positive"))
                neg_ref = _node_ref(inp.get("negative"))
            if pos_ref or neg_ref:
                break
    positives: list[str] = []
    negatives: list[str] = []
    models: list[str] = []
    loras: list[str] = []
    for nid, v in by_id.items():
        ct = str(v.get("class_type", "") or v.get("type", "") or "")
        inp = v.get("inputs") or (v.get("widgets_values") if nodes is not None else None)
        if not isinstance(inp, dict):
            inp = {}
        text = str(inp.get("text", "") or "").strip()
        if "CLIPTextEncode" in ct or ct in ("Positive", "Negative"):
            if nid == pos_ref:
                positives.insert(0, text)
            elif nid == neg_ref:
                negatives.insert(0, text)
            elif "negative" in str(v.get("title", "") or "").lower() or ct == "Negative":
                negatives.append(text)
            else:
                positives.append(text)
        ckpt = str(inp.get("ckpt_name", "") or inp.get("unet_name", "") or "")
        if ckpt and ckpt not in models:
            models.append(ckpt)
        lora = str(inp.get("lora_name", "") or "")
        if lora and lora not in loras:
            loras.append(lora)
    if not pos_ref and not neg_ref and len(positives) >= 2:
        # 无 KSampler 引用时的启发式：首个文本为正向，第二个常为排除词
        negatives.append(positives.pop(1))
    info["prompt"] = " | ".join(x for x in positives if x)[:_MAX_META]
    info["negative_prompt"] = " | ".join(x for x in negatives if x)[:_MAX_META]
    info["model"] = ", ".join(models)[:_MAX_META]
    info["loras"] = ", ".join(loras)[:_MAX_META]
    try:
        info["meta"] = json.dumps(
            {"nodes": len(by_id), "workflow": nodes is not None, "keys": sorted(by_id)[:20]},
            ensure_ascii=False,
        )[:_MAX_META]
    except Exception:  # noqa: BLE001
        info["meta"] = ""
    return info


def _parse_metadata(path: Path, ext: str) -> dict:
    empty = {"prompt": "", "negative_prompt": "", "model": "", "loras": "", "meta": ""}
    if ext != ".png":
        return empty
    try:
        texts = _png_texts(path)
        info = dict(empty)
        raw = texts.get("prompt", "")
        if raw:
            info = _api_meta(json.loads(raw))
            if any(info[k] for k in ("prompt", "negative_prompt", "model", "loras")):
                return info
        if not info_has_text(info) and texts.get("workflow"):
            wf = _api_meta(json.loads(texts["workflow"]))
            if any(wf[k] for k in ("prompt", "negative_prompt", "model", "loras")):
                return wf
        params = texts.get("parameters", "")
        if params:
            head, _, neg = params.partition("Negative prompt:")
            return {**empty, "prompt": head.strip()[:_MAX_META], "negative_prompt": neg.split("\nSteps:")[0].strip()[:_MAX_META]}
        return info
    except Exception:  # noqa: BLE001
        return empty


def info_has_text(info: dict) -> bool:
    return any(info.get(k) for k in ("prompt", "negative_prompt", "model", "loras"))


# ---------------- 扫描 ----------------

def scan(cfg: dict, force: bool = False, progress=None) -> dict:
    """增量扫描输出目录（后台线程调用），返回新增/更新/删除数量。"""
    res = {"ok": False, "added": 0, "updated": 0, "removed": 0, "total": 0, "dir": "", "error": ""}

    def emit(text) -> None:
        if progress is not None:
            try:
                progress(str(text))
            except Exception:  # noqa: BLE001
                pass

    out = output_dir(cfg)
    res["dir"] = str(out)
    if not out.exists():
        res["error"] = "输出目录不存在"
        return res
    conn = _connect(cfg)
    if conn is None:
        res["error"] = "图库数据库无法打开"
        return res
    try:
        existing = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT path, mtime, size FROM items")}
        found: dict[str, tuple[float, int, str]] = {}
        emit("正在遍历输出目录…")
        for dirpath, dirnames, filenames in os.walk(out):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for fn in filenames:
                ext = Path(fn).suffix.lower()
                if ext in IMAGE_EXT:
                    kind = "image"
                elif ext in VIDEO_EXT:
                    kind = "video"
                else:
                    continue
                p = Path(dirpath) / fn
                try:
                    st = p.stat()
                except OSError:
                    continue
                found[str(p)] = (st.st_mtime, st.st_size, kind)
        todo: list[tuple] = []
        for path, (mtime, size, kind) in found.items():
            old = existing.get(path)
            if not force and old and abs(old[0] - mtime) < 0.001 and old[1] == size:
                continue
            meta = _parse_metadata(Path(path), Path(path).suffix.lower()) if kind == "image" else {
                "prompt": "", "negative_prompt": "", "model": "", "loras": "", "meta": "",
            }
            todo.append((path, Path(path).name, mtime, size, kind,
                         meta["prompt"], meta["negative_prompt"], meta["model"], meta["loras"], meta["meta"]))
            if old:
                res["updated"] += 1
            else:
                res["added"] += 1
        sql = (
            "INSERT INTO items (path,name,mtime,size,kind,prompt,negative_prompt,model,loras,meta) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
            "name=excluded.name, mtime=excluded.mtime, size=excluded.size, kind=excluded.kind,"
            "prompt=excluded.prompt, negative_prompt=excluded.negative_prompt,"
            "model=excluded.model, loras=excluded.loras, meta=excluded.meta"
        )
        for i in range(0, len(todo), _BATCH):
            conn.executemany(sql, todo[i:i + _BATCH])
            conn.commit()
            emit(f"正在写入索引 {min(i + _BATCH, len(todo))}/{len(todo)}…")
        gone = [p for p in existing if p not in found]
        for i in range(0, len(gone), _BATCH):
            conn.executemany("DELETE FROM items WHERE path = ?", [(p,) for p in gone[i:i + _BATCH]])
            conn.commit()
        res["removed"] = len(gone)
        res["total"] = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        res["ok"] = True
        emit(f"扫描完成：新增 {res['added']}，更新 {res['updated']}，清理 {res['removed']}，共 {res['total']} 项")
    except Exception as e:  # noqa: BLE001
        res["error"] = str(e)
    finally:
        conn.close()
    return res


# ---------------- 搜索 ----------------

def _where(keyword: str, field: str) -> tuple[str, list[str]]:
    cols = _FIELD_MAP.get(field, _FIELD_MAP["all"])
    terms = [t.lower() for t in re.split(r"\s+", str(keyword or "").strip()) if t]
    if not terms:
        return "", []
    parts: list[str] = []
    params: list[str] = []
    for term in terms:
        parts.append("(" + " OR ".join(f"LOWER({c}) LIKE ?" for c in cols) + ")")
        params.extend([f"%{term}%"] * len(cols))
    return " WHERE " + " AND ".join(parts), params


def search(cfg: dict, keyword: str = "", field: str = "all", limit: int = 200, offset: int = 0) -> list[dict]:
    """多维即时搜索（LIKE，大小写不敏感，多关键词 AND），分批返回。"""
    conn = _connect(cfg, readonly=True)
    if conn is None:
        return []
    try:
        where, params = _where(keyword, field)
        sql = f"SELECT {','.join(_COLUMNS)} FROM items{where} ORDER BY mtime DESC LIMIT ? OFFSET ?"
        return [dict(zip(_COLUMNS, row, strict=False)) for row in conn.execute(sql, [*params, int(limit), int(offset)])]
    except Exception:  # noqa: BLE001
        return []
    finally:
        conn.close()


def count(cfg: dict, keyword: str = "", field: str = "all") -> int:
    conn = _connect(cfg, readonly=True)
    if conn is None:
        return 0
    try:
        where, params = _where(keyword, field)
        return int(conn.execute(f"SELECT COUNT(*) FROM items{where}", params).fetchone()[0])
    except Exception:  # noqa: BLE001
        return 0
    finally:
        conn.close()


def last_scan_stamp(cfg: dict) -> float:
    """数据库文件修改时间，供 UI 显示最近索引时间；不存在返回 0。"""
    try:
        return db_path(cfg).stat().st_mtime
    except OSError:
        return 0.0


def format_stamp(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "尚未建立索引"
