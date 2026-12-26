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
AUDIO_EXT = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".wma"}
_BATCH = 200
_MAX_META = 4000
_META_VERSION = 2  # 升级元数据解析规则时递增，触发一次全量重新解析

_COLUMNS = ("path", "name", "mtime", "size", "kind", "prompt", "negative_prompt", "model", "loras", "meta", "source")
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


def input_dir(cfg: dict) -> Path:
    """ComfyUI 输入目录：<comfyui_root>/ComfyUI/input。"""
    root = Path(str((cfg.get("defaults", {}) or {}).get("comfyui_root", "") or ""))
    return root / "ComfyUI" / "input"


def custom_dirs(cfg: dict) -> list[str]:
    g = (cfg.get("defaults", {}) or {}).get("gallery", {}) or {}
    raw = g.get("custom_dirs", [])
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for p in raw:
        text = str(p or "").strip()
        if text:
            norm = os.path.normpath(text)
            if norm not in out:
                out.append(norm)
    return out


def add_custom_dir(cfg: dict, path: str) -> bool:
    p = os.path.normpath(str(path or "").strip())
    if not p or not Path(p).is_dir():
        return False
    cur = custom_dirs(cfg)
    if any(os.path.normcase(x) == os.path.normcase(p) for x in cur):
        return False
    cur.append(p)
    d = cfg.setdefault("defaults", {})
    d.setdefault("gallery", {})["custom_dirs"] = cur
    return True


def remove_custom_dir(cfg: dict, path: str) -> bool:
    p = os.path.normcase(os.path.normpath(str(path or "")))
    cur = custom_dirs(cfg)
    kept = [x for x in cur if os.path.normcase(x) != p]
    if len(kept) == len(cur):
        return False
    d = cfg.setdefault("defaults", {})
    d.setdefault("gallery", {})["custom_dirs"] = kept
    return True


def remove_source(cfg: dict, source: str) -> None:
    """移除某个来源目录的索引（只删数据库记录，不删除磁盘文件）。"""
    src = os.path.normpath(str(source or ""))
    if not src:
        return
    conn = _connect(cfg)
    if conn is None:
        return
    try:
        rows = [r[0] for r in conn.execute("SELECT path FROM items WHERE LOWER(source) = LOWER(?)", (src,))]
        for p in rows:
            for table in ("items", "user_meta", "file_tags"):
                conn.execute(f"DELETE FROM {table} WHERE path = ?", (p,))
        conn.execute("DELETE FROM tags WHERE id NOT IN (SELECT tag_id FROM file_tags)")
        conn.commit()
    except Exception:  # noqa: BLE001
        pass
    finally:
        conn.close()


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
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(items)")}
    if "source" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN source TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_items_source ON items(source)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS user_meta ("
        "path TEXT PRIMARY KEY, favorite INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '')"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS tags (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS file_tags ("
        "path TEXT NOT NULL, tag_id INTEGER NOT NULL, PRIMARY KEY (path, tag_id))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_file_tags_tag ON file_tags(tag_id)")
    conn.commit()


def init_db(cfg: dict) -> bool:
    """确保用户元数据表存在（只读查询走 mode=ro，不会自动建表）。"""
    conn = _connect(cfg)
    if conn is None:
        return False
    conn.close()
    return True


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
        parsed_prompt = None
        raw = texts.get("prompt", "")
        if raw:
            try:
                parsed_prompt = json.loads(raw)
                info = _api_meta(parsed_prompt)
            except Exception:  # noqa: BLE001
                info = dict(empty)
        wf_raw = str(texts.get("workflow", "") or "")
        if not info_has_text(info) and wf_raw:
            try:
                info = _api_meta(json.loads(wf_raw))
            except Exception:  # noqa: BLE001
                pass
        params = texts.get("parameters", "")
        if not info_has_text(info) and params:
            head, _, neg = params.partition("Negative prompt:")
            info = {**empty, "prompt": head.strip()[:_MAX_META], "negative_prompt": neg.split("\nSteps:")[0].strip()[:_MAX_META]}
        # 图片信息中存在 workflow 块，或 prompt 本身是含 nodes 节点的界面工作流，即归入「含工作流」
        try:
            meta = json.loads(info.get("meta") or "{}")
            if not isinstance(meta, dict):
                meta = {}
        except Exception:  # noqa: BLE001
            meta = {}
        nodes_wf = isinstance(parsed_prompt, dict) and isinstance(parsed_prompt.get("nodes"), list)
        meta["workflow"] = bool(wf_raw.strip() or nodes_wf or meta.get("workflow"))
        info["meta"] = json.dumps(meta, ensure_ascii=False)[:_MAX_META]
        return info
    except Exception:  # noqa: BLE001
        return empty


def info_has_text(info: dict) -> bool:
    return any(info.get(k) for k in ("prompt", "negative_prompt", "model", "loras"))


# ---------------- 扫描 ----------------

def scan(cfg: dict, force: bool = False, progress=None) -> dict:
    """增量扫描输出/输入/自定义目录（后台线程调用），返回新增/更新/删除数量。"""
    res = {"ok": False, "added": 0, "updated": 0, "removed": 0, "total": 0, "dir": "", "error": ""}

    def emit(text) -> None:
        if progress is not None:
            try:
                progress(str(text))
            except Exception:  # noqa: BLE001
                pass

    out = output_dir(cfg)
    res["dir"] = str(out)
    roots: list[tuple[str, Path]] = []
    for root_path in (out, input_dir(cfg), *(Path(d) for d in custom_dirs(cfg))):
        if root_path.is_dir():
            src = os.path.normpath(str(root_path))
            if not any(os.path.normcase(src) == os.path.normcase(x[0]) for x in roots):
                roots.append((src, root_path))
    if not roots:
        res["error"] = "输出/输入目录不存在"
        return res
    conn = _connect(cfg)
    if conn is None:
        res["error"] = "图库数据库无法打开"
        return res
    try:
        try:
            ver = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
        except Exception:  # noqa: BLE001
            ver = 0
        outdated = ver < _META_VERSION
        existing = {r[0]: (r[1], r[2], r[3] or "") for r in conn.execute("SELECT path, mtime, size, source FROM items")}
        found: dict[str, tuple[str, float, int, str]] = {}
        for src, root_path in roots:
            emit(f"正在遍历 {root_path}…")
            for dirpath, dirnames, filenames in os.walk(root_path):
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                for fn in filenames:
                    ext = Path(fn).suffix.lower()
                    if ext in IMAGE_EXT:
                        kind = "image"
                    elif ext in VIDEO_EXT:
                        kind = "video"
                    elif ext in AUDIO_EXT:
                        kind = "audio"
                    else:
                        continue
                    p = Path(dirpath) / fn
                    path = str(p)
                    if path in found:
                        continue
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    found[path] = (src, st.st_mtime, st.st_size, kind)
        todo: list[tuple] = []
        for path, (source, mtime, size, kind) in found.items():
            old = existing.get(path)
            if (not force and not outdated and old and abs(old[0] - mtime) < 0.001
                    and old[1] == size and os.path.normcase(old[2]) == os.path.normcase(source)):
                continue
            meta = _parse_metadata(Path(path), Path(path).suffix.lower()) if kind == "image" else {
                "prompt": "", "negative_prompt": "", "model": "", "loras": "", "meta": "",
            }
            todo.append((path, Path(path).name, mtime, size, kind,
                         meta["prompt"], meta["negative_prompt"], meta["model"], meta["loras"], meta["meta"], source))
            if old:
                res["updated"] += 1
            else:
                res["added"] += 1
        sql = (
            "INSERT INTO items (path,name,mtime,size,kind,prompt,negative_prompt,model,loras,meta,source) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
            "name=excluded.name, mtime=excluded.mtime, size=excluded.size, kind=excluded.kind,"
            "prompt=excluded.prompt, negative_prompt=excluded.negative_prompt,"
            "model=excluded.model, loras=excluded.loras, meta=excluded.meta, source=excluded.source"
        )
        for i in range(0, len(todo), _BATCH):
            conn.executemany(sql, todo[i:i + _BATCH])
            conn.commit()
            emit(f"正在写入索引 {min(i + _BATCH, len(todo))}/{len(todo)}…")
        # 移到扫描目录之外但文件仍在的条目保留在图库中，只清理真正已删除的索引
        gone = [p for p in existing if p not in found and not Path(p).exists()]
        for i in range(0, len(gone), _BATCH):
            conn.executemany("DELETE FROM items WHERE path = ?", [(p,) for p in gone[i:i + _BATCH]])
            conn.commit()
        res["removed"] = len(gone)
        res["total"] = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        if outdated:
            conn.execute(f"PRAGMA user_version = {_META_VERSION}")
            conn.commit()
        res["ok"] = True
        emit(f"扫描完成：新增 {res['added']}，更新 {res['updated']}，清理 {res['removed']}，共 {res['total']} 项")
    except Exception as e:  # noqa: BLE001
        res["error"] = str(e)
    finally:
        conn.close()
    return res


# ---------------- 搜索 ----------------

_FROM = " FROM items i LEFT JOIN user_meta m ON m.path = i.path"
_SELECT = ", ".join(f"i.{c}" for c in _COLUMNS) + ", COALESCE(m.favorite, 0), COALESCE(m.note, '')"
_KEYS = _COLUMNS + ("favorite", "note")


def _where(keyword: str, field: str, view: str = "all", kind: str = "all", tag: str = "",
           source: str = "") -> tuple[str, list]:
    parts: list[str] = []
    params: list = []
    cols = _FIELD_MAP.get(field, _FIELD_MAP["all"])
    for term in [t.lower() for t in re.split(r"\s+", str(keyword or "").strip()) if t]:
        parts.append("(" + " OR ".join(f"LOWER(i.{c}) LIKE ?" for c in cols) + ")")
        params.extend([f"%{term}%"] * len(cols))
    if view == "favorite":
        parts.append("COALESCE(m.favorite, 0) = 1")
    elif view == "workflow":
        parts.append('(i.meta LIKE \'%"workflow": true%\' OR i.meta LIKE \'%"workflow":true%\')')
    if kind in ("image", "video", "audio"):
        parts.append("i.kind = ?")
        params.append(kind)
    if tag:
        parts.append("EXISTS (SELECT 1 FROM file_tags ft JOIN tags t ON t.id = ft.tag_id"
                     " WHERE ft.path = i.path AND t.name = ?)")
        params.append(tag)
    if source:
        parts.append("LOWER(i.source) = LOWER(?)")
        params.append(os.path.normpath(str(source)))
    return (" WHERE " + " AND ".join(parts) if parts else ""), params


def _row_dict(row: tuple) -> dict:
    d = dict(zip(_KEYS, row, strict=False))
    d["favorite"] = bool(d["favorite"])
    return d


def search(cfg: dict, keyword: str = "", field: str = "all", limit: int = 200, offset: int = 0,
           view: str = "all", kind: str = "all", tag: str = "", source: str = "") -> list[dict]:
    """多维即时搜索 + 视图/来源目录/类型/标签筛选（LIKE 不区分大小写，多关键词 AND）。"""
    conn = _connect(cfg, readonly=True)
    if conn is None:
        return []
    try:
        where, params = _where(keyword, field, view, kind, tag, source)
        sql = f"SELECT {_SELECT}{_FROM}{where} ORDER BY i.mtime DESC LIMIT ? OFFSET ?"
        return [_row_dict(r) for r in conn.execute(sql, [*params, int(limit), int(offset)])]
    except Exception:  # noqa: BLE001
        return []
    finally:
        conn.close()


def count(cfg: dict, keyword: str = "", field: str = "all",
          view: str = "all", kind: str = "all", tag: str = "", source: str = "") -> int:
    conn = _connect(cfg, readonly=True)
    if conn is None:
        return 0
    try:
        where, params = _where(keyword, field, view, kind, tag, source)
        return int(conn.execute(f"SELECT COUNT(*){_FROM}{where}", params).fetchone()[0])
    except Exception:  # noqa: BLE001
        return 0
    finally:
        conn.close()


def get_item(cfg: dict, path: str) -> dict | None:
    conn = _connect(cfg, readonly=True)
    if conn is None:
        return None
    try:
        row = conn.execute(f"SELECT {_SELECT}{_FROM} WHERE i.path = ?", (path,)).fetchone()
        return _row_dict(row) if row else None
    except Exception:  # noqa: BLE001
        return None
    finally:
        conn.close()


def facets(cfg: dict) -> dict:
    """左侧栏计数与标签列表：{all, favorite, workflow, sources, tags}。"""
    res = {"all": count(cfg), "favorite": count(cfg, view="favorite"),
           "workflow": count(cfg, view="workflow"), "tags": [], "sources": {}}
    conn = _connect(cfg, readonly=True)
    if conn is None:
        return res
    try:
        res["tags"] = [(str(r[0]), int(r[1])) for r in conn.execute(
            "SELECT t.name, COUNT(ft.path) FROM tags t"
            " JOIN file_tags ft ON ft.tag_id = t.id"
            " JOIN items i ON i.path = ft.path"
            " GROUP BY t.id ORDER BY t.name"
        )]
        res["sources"] = {
            os.path.normcase(os.path.normpath(str(r[0]))): int(r[1])
            for r in conn.execute("SELECT source, COUNT(*) FROM items WHERE source != '' GROUP BY source")
        }
    except Exception:  # noqa: BLE001
        pass
    finally:
        conn.close()
    return res


def _write_meta(cfg: dict, path: str, favorite: bool | None = None, note: str | None = None) -> bool:
    conn = _connect(cfg)
    if conn is None:
        return False
    try:
        cur = conn.execute("SELECT favorite, note FROM user_meta WHERE path = ?", (path,)).fetchone()
        fav = int(bool(favorite)) if favorite is not None else (int(cur[0]) if cur else 0)
        nt = str(note) if note is not None else (str(cur[1]) if cur else "")
        conn.execute(
            "INSERT INTO user_meta (path, favorite, note) VALUES (?,?,?)"
            " ON CONFLICT(path) DO UPDATE SET favorite=excluded.favorite, note=excluded.note",
            (path, fav, nt),
        )
        conn.commit()
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        conn.close()


def set_favorite(cfg: dict, path: str, favorite: bool) -> bool:
    return _write_meta(cfg, path, favorite=bool(favorite))


def set_note(cfg: dict, path: str, note: str) -> bool:
    return _write_meta(cfg, path, note=str(note))


def tags_for(cfg: dict, path: str) -> list[str]:
    conn = _connect(cfg, readonly=True)
    if conn is None:
        return []
    try:
        return [str(r[0]) for r in conn.execute(
            "SELECT t.name FROM tags t JOIN file_tags ft ON ft.tag_id = t.id"
            " WHERE ft.path = ? ORDER BY t.name", (path,)
        )]
    except Exception:  # noqa: BLE001
        return []
    finally:
        conn.close()


def set_tags(cfg: dict, path: str, names: list[str]) -> bool:
    clean = list(dict.fromkeys(str(n).strip() for n in names if str(n).strip()))
    conn = _connect(cfg)
    if conn is None:
        return False
    try:
        conn.execute("DELETE FROM file_tags WHERE path = ?", (path,))
        for name in clean:
            conn.execute("INSERT INTO tags(name) VALUES (?) ON CONFLICT(name) DO NOTHING", (name,))
            tid = conn.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()[0]
            conn.execute("INSERT OR IGNORE INTO file_tags(path, tag_id) VALUES (?,?)", (path, tid))
        conn.execute("DELETE FROM tags WHERE id NOT IN (SELECT tag_id FROM file_tags)")
        conn.commit()
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        conn.close()


def update_path(cfg: dict, old: str, new: str) -> bool:
    """移动/重命名后同步索引、收藏备注与标签关联。"""
    conn = _connect(cfg)
    if conn is None:
        return False
    try:
        try:
            st = Path(new).stat()
            mtime, size = st.st_mtime, st.st_size
        except OSError:
            mtime, size = 0, 0
        for table in ("items", "user_meta", "file_tags"):
            conn.execute(f"DELETE FROM {table} WHERE path = ?", (new,))
        conn.execute("UPDATE items SET path=?, name=?, mtime=?, size=? WHERE path=?",
                     (new, Path(new).name, mtime, size, old))
        conn.execute("UPDATE user_meta SET path=? WHERE path=?", (new, old))
        conn.execute("UPDATE file_tags SET path=? WHERE path=?", (new, old))
        conn.commit()
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        conn.close()


def remove_paths(cfg: dict, paths: list[str]) -> None:
    if not paths:
        return
    conn = _connect(cfg)
    if conn is None:
        return
    try:
        for p in paths:
            for table in ("items", "user_meta", "file_tags"):
                conn.execute(f"DELETE FROM {table} WHERE path = ?", (p,))
        conn.execute("DELETE FROM tags WHERE id NOT IN (SELECT tag_id FROM file_tags)")
        conn.commit()
    except Exception:  # noqa: BLE001
        pass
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
