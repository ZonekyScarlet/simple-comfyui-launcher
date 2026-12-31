"""联网更新接口：版本比较、更新清单获取、文件下载与自替换。

只依赖 Python 标准库；import 时不会访问网络，也不会 import PySide6。
调用方（GUI / CLI）负责捕获异常并展示中文友好提示。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:  # 版本号与主程序共用 version.py；取不到时降级
    from version import __version__ as _APP_VERSION
except Exception:  # pragma: no cover
    _APP_VERSION = "0.0.0"

USER_AGENT = f"SimpleComfyUILauncher/{_APP_VERSION}"
_CHUNK_SIZE = 64 * 1024
_MAX_MANIFEST_BYTES = 1024 * 1024
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class DownloadCancelled(Exception):
    """用户主动取消下载时抛出。"""


# ---------------------------------------------------------------------------
# 版本比较
# ---------------------------------------------------------------------------

def _version_parts(v: str) -> list[str]:
    s = str(v if v is not None else "").strip()
    if s[:1] in ("v", "V"):
        s = s[1:]
    # 去掉语义化版本的构建元数据（+build）
    s = s.split("+", 1)[0].strip()
    if not s:
        return []
    return [p.strip() for p in s.split(".")]


def _is_num(seg: str) -> bool:
    return bool(re.fullmatch(r"\d+", seg or ""))


def compare_versions(a: str, b: str) -> int:
    """比较两个版本号：a>b 返回 1，相等返回 0，a<b 返回 -1。

    规则：去掉前导 v，按 "." 分段；两段都是数字时按整数比较，
    非数字段降级为不区分大小写的字符串比较；数字段视为正式版、大于
    同位的非数字段（如 1.0.0 > 1.0.0-beta）；缺失段按 "0" 补齐。
    """
    pa = _version_parts(a)
    pb = _version_parts(b)
    n = max(len(pa), len(pb))
    for i in range(n):
        sa = pa[i] if i < len(pa) else "0"
        sb = pb[i] if i < len(pb) else "0"
        sa = sa or "0"
        sb = sb or "0"
        na, nb = _is_num(sa), _is_num(sb)
        if na and nb:
            ia, ib = int(sa), int(sb)
            if ia != ib:
                return 1 if ia > ib else -1
        elif na != nb:
            # 数字段（正式版）大于非数字段（预发布/后缀）
            return 1 if na else -1
        else:
            la, lb = sa.casefold(), sb.casefold()
            if la != lb:
                return 1 if la > lb else -1
    return 0


def is_newer(latest: str, current: str) -> bool:
    """latest 是否比 current 新。"""
    return compare_versions(latest, current) > 0


# ---------------------------------------------------------------------------
# 更新清单
# ---------------------------------------------------------------------------

def _validate_manifest(data) -> bool:
    if not isinstance(data, dict):
        return False
    ver = data.get("version")
    url = data.get("url")
    if not isinstance(ver, str) or not ver.strip():
        if isinstance(ver, (int, float)) and not isinstance(ver, bool):
            data["version"] = str(ver)
        else:
            return False
    if not isinstance(url, str) or not url.strip():
        return False
    return True


def _http_get_bytes(url: str, timeout: int, max_bytes: int | None = None) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, application/octet-stream, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if max_bytes is None:
            return resp.read()
        return resp.read(max_bytes + 1)


def _friendly_fetch_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        code = getattr(exc, "code", 0)
        if code == 404:
            return "更新清单不存在（HTTP 404），可能还没有发布新版本"
        return f"更新服务器返回错误（HTTP {code}）"
    if isinstance(exc, urllib.error.URLError):
        return "无法连接更新服务器，请检查网络"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "连接更新服务器超时，请检查网络"
    if isinstance(exc, ValueError):
        return "更新清单格式不正确"
    return "更新检查失败，请稍后重试"


def fetch_manifest(feed_url: str, fallback_url: str = "", timeout: int = 15) -> tuple[dict | None, str]:
    """获取更新清单。先主源、失败再试备用源。

    返回 (manifest, error)：成功时 error 为空串；全部失败时 manifest 为 None，
    error 为面向用户的中文提示。不抛异常。
    """
    urls: list[str] = []
    for u in (feed_url, fallback_url):
        u = (u or "").strip()
        if u and u not in urls:
            urls.append(u)
    if not urls:
        return None, "未配置更新地址"

    last_err = ""
    for u in urls:
        try:
            raw = _http_get_bytes(u, timeout=timeout, max_bytes=_MAX_MANIFEST_BYTES)
            if len(raw) > _MAX_MANIFEST_BYTES:
                last_err = "更新清单文件过大，已忽略"
                continue
            data = json.loads(raw.decode("utf-8-sig", errors="replace"))
            if not _validate_manifest(data):
                last_err = "更新清单格式不正确"
                continue
            return data, ""
        except Exception as exc:  # noqa: BLE001 - 全部转为友好错误
            last_err = _friendly_fetch_error(exc)
    return None, last_err or "更新检查失败，请稍后重试"


def check_update(cfg: dict, current_version: str) -> dict:
    """检查是否有新版本，永不抛异常；error 非空表示检查失败。"""
    result = {
        "available": False,
        "latest": "",
        "notes": "",
        "url": "",
        "sha256": "",
        "force": False,
        "source": "",
        "mirrors": [],
        "error": "",
    }
    try:
        up = (cfg or {}).get("update", {}) or {}
        if not isinstance(up, dict):
            up = {}
        candidates: list[tuple[str, str]] = []
        for key, label in (
            ("feed_url", "primary"),
            ("feed_url_fallback", "fallback"),
            ("feed_url_fallback2", "fallback"),
        ):
            u = str(up.get(key, "") or "").strip()
            if u and all(u != c[0] for c in candidates):
                candidates.append((u, label))
        if not candidates:
            result["error"] = "未配置更新地址"
            return result

        manifest: dict | None = None
        err = ""
        source = ""
        for u, label in candidates:
            manifest, err = fetch_manifest(u)
            if manifest is not None:
                source = label
                break
        if manifest is None:
            result["error"] = err or "更新检查失败，请稍后重试"
            return result

        latest = str(manifest.get("version", "") or "").strip()
        result["latest"] = latest
        result["notes"] = str(manifest.get("notes", "") or manifest.get("changelog", "") or "")
        result["url"] = str(manifest.get("url", "") or "").strip()
        result["sha256"] = str(manifest.get("sha256", "") or "").strip().lower()
        result["force"] = bool(manifest.get("force", False))
        result["source"] = source
        mirrors_raw = manifest.get("mirrors", [])
        mirrors: list[str] = []
        if isinstance(mirrors_raw, list):
            for m in mirrors_raw:
                ms = str(m or "").strip()
                if ms and ms not in mirrors:
                    mirrors.append(ms)
        result["mirrors"] = mirrors
        result["available"] = bool(latest) and compare_versions(latest, str(current_version or "0")) > 0
        return result
    except Exception:  # noqa: BLE001
        result["available"] = False
        result["error"] = "更新检查失败，请稍后重试"
        return result


# ---------------------------------------------------------------------------
# 文件下载
# ---------------------------------------------------------------------------

def _safe_filename(name: str) -> str:
    """只保留最后一段文件名，去掉 Windows 非法字符。"""
    s = urllib.parse.unquote(str(name or "")).strip()
    if not s:
        return ""
    s = s.replace("\\", "/").split("/")[-1]
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")
    if s in ("", ".", ".."):
        return ""
    return s


def default_filename_from_url(url: str, fallback: str = "download.bin") -> str:
    """从 URL 取最后一段作为安全文件名（自动去掉 query/fragment）。"""
    try:
        path = urllib.parse.urlsplit(str(url or "").strip()).path
    except Exception:  # noqa: BLE001
        path = ""
    seg = path.rstrip("/").split("/")[-1] if path else ""
    return _safe_filename(seg) or fallback


def _parse_int(v) -> int:
    try:
        return int(str(v).strip())
    except Exception:  # noqa: BLE001
        return 0


def _total_from_headers(resp, resume_from: int) -> int:
    rng = ""
    try:
        rng = resp.headers.get("Content-Range", "") or ""
    except Exception:  # noqa: BLE001
        rng = ""
    m = re.search(r"/(\d+)\s*$", rng)
    if m:
        return int(m.group(1))
    cl = _parse_int(resp.headers.get("Content-Length", ""))
    if cl > 0:
        return cl + resume_from
    return 0


def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            blk = f.read(1024 * 1024)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def _download_one(
    url: str,
    part: Path,
    progress,
    cancel_event,
    timeout: int,
    resume_from: int = 0,
) -> tuple[int, int]:
    """单地址下载到 part 文件；返回 (done, total)。异常向上抛。"""
    done, total = 0, 0
    for retry in (0, 1):
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "identity"}
        if resume_from > 0:
            headers["Range"] = f"bytes={resume_from}-"
        req = urllib.request.Request(url, headers=headers)
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and resume_from > 0 and retry == 0:
                # 续传位置无效（.part 损坏或已完整）：清掉后从头再试一次
                try:
                    part.unlink()
                except OSError:
                    pass
                resume_from = 0
                continue
            raise
        try:
            with resp:
                status = getattr(resp, "status", None) or resp.getcode() or 200
                if resume_from > 0 and status == 206:
                    mode = "ab"
                    done = resume_from
                    total = _total_from_headers(resp, resume_from)
                else:
                    mode = "wb"
                    done = 0
                    total = _parse_int(resp.headers.get("Content-Length", ""))
                with open(part, mode) as f:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise DownloadCancelled("已取消下载")
                        chunk = resp.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if total > 0:
                            pct = min(100.0, done * 100.0 / total)
                        else:
                            pct = 0.0
                        if progress is not None:
                            try:
                                progress(pct, int(done), int(total))
                            except Exception:  # noqa: BLE001
                                pass
                return done, total
        except DownloadCancelled:
            raise
        return done, total
    return done, total


def _download_via_manager(
    urls: list[str],
    final: Path,
    emit,
    cancel_event,
    expect_sha: str,
    connections: int,
) -> tuple[str, str]:
    """用 DownloadManager 多线程分片下载，依次尝试候选地址。

    返回 (path, error)：成功时 path 为最终文件绝对路径、error 为空；
    全部失败时 path 为空、error 为可读错误信息。
    """
    from core.downloader import DownloadManager

    last_err = ""
    for u in urls:
        dm = DownloadManager(default_connections=connections)
        tid = dm.enqueue(u, final, sha256=expect_sha or None, connections=connections)
        status = "error"
        detail = ""
        while True:
            if cancel_event is not None and cancel_event.is_set():
                dm.cancel(tid)
                raise DownloadCancelled("已取消下载")
            snap = None
            for s in dm.observe():
                if s.get("id") == tid:
                    snap = s
                    break
            if snap is None:
                detail = "下载任务丢失"
                break
            emit(
                float(snap.get("progress") or 0.0),
                int(snap.get("downloaded") or 0),
                int(snap.get("total") or 0),
            )
            status = str(snap.get("status") or "")
            if status == "done":
                break
            if status == "error":
                detail = str(snap.get("error") or "下载失败")
                break
            time.sleep(0.08)
        if status == "done":
            if final.is_file():
                if expect_sha:
                    actual = _sha256_of(final).lower()
                    if actual != expect_sha:
                        try:
                            final.unlink()
                        except OSError:
                            pass
                        last_err = "sha256 mismatch"
                        continue
                size = _safe_size(final)
                emit(100.0, size, size)
                return str(final.resolve()), ""
            detail = "下载完成但文件不存在"
        try:
            dm.cancel(tid)
        except Exception:  # noqa: BLE001 - 清理失败不影响后续尝试
            pass
        try:
            if final.exists():
                final.unlink()
        except OSError:
            pass
        last_err = detail or "下载失败"
    return "", last_err


def download_file(
    url: str,
    dest_dir: str,
    filename: str = "",
    sha256: str = "",
    progress=None,
    cancel_event=None,
    timeout: int = 30,
    fallback_url: str = "",
    fallback_urls=None,
    connections: int = 6,
) -> str:
    """下载文件到 dest_dir，返回最终文件绝对路径。

    - 先写入 "<文件名>.part"，完成后重命名；存在 .part 时尝试 HTTP Range 续传，
      服务器不支持（返回 200）则从头下载。
    - progress(percent, done_bytes, total_bytes)：percent 为 0~100，total 未知时为 0。
    - cancel_event（threading.Event）被置位时抛 DownloadCancelled 并清理 .part。
    - 给了 sha256 时下载后校验，不匹配则删除文件并抛 ValueError("sha256 mismatch")。
    - 主地址整次失败（超时/断连）时若给 fallback_url 则换备用地址重试一次，
      .part 进度可跨地址续传（两路下载的是同一文件）。
    - 其它网络/IO 异常原样向上抛，调用方捕获后展示友好提示。
    """
    url = str(url or "").strip()
    if not url:
        raise ValueError("empty url")
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    safe = _safe_filename(filename)
    if not safe:
        safe = default_filename_from_url(url)
    final = dest / safe
    part = dest / (safe + ".part")
    expect_sha = str(sha256 or "").strip().lower()

    def _emit(pct: float, done: int, total: int) -> None:
        if progress is None:
            return
        try:
            progress(pct, int(done), int(total))
        except Exception:  # noqa: BLE001 - 回调异常不影响下载
            pass

    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("已取消下载")

    def _cleanup_part() -> None:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass

    urls = [url]
    extra_urls: list[str] = [fallback_url]
    if fallback_urls:
        extra_urls.extend(list(fallback_urls))
    for extra in extra_urls:
        e = str(extra or "").strip()
        if e and e not in urls:
            urls.append(e)

    try:
        conn = int(connections)
    except (TypeError, ValueError):
        conn = 1
    if conn > 1:
        try:
            path, multi_err = _download_via_manager(urls, final, _emit, cancel_event, expect_sha, conn)
        except DownloadCancelled:
            raise
        except ImportError:  # pragma: no cover - 缺少 downloader 时退回单连接
            path, multi_err = "", ""
        if path:
            return path
        if multi_err:
            raise RuntimeError(f"下载失败：{multi_err}")

    done = 0
    total = 0
    last_err: Exception | None = None
    for u in urls:
        try:
            done, total = _download_one(
                u, part, progress, cancel_event, timeout,
                resume_from=part.stat().st_size if part.exists() else 0,
            )
            last_err = None
            break
        except DownloadCancelled:
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last_err = exc
            # 换备用地址前保留 .part，下次可跨地址续传
            continue
    if last_err is not None:
        raise last_err

    if expect_sha:
        actual = _sha256_of(part).lower()
        if actual != expect_sha:
            _cleanup_part()
            raise ValueError("sha256 mismatch")

    try:
        if part.exists():
            os.replace(part, final)
        elif not final.exists():
            # 极端情况：服务端返回 206 且 0 字节写入异常，确保文件存在
            open(final, "ab").close()
    except OSError:
        _cleanup_part()
        raise

    final_size = done if done > 0 else _safe_size(final)
    _emit(100.0, final_size, total if total > 0 else final_size)
    return str(final.resolve())


def _safe_size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


# ---------------------------------------------------------------------------
# 自替换（仅 PyInstaller 冻结运行时）
# ---------------------------------------------------------------------------

def _clean_subprocess_env() -> dict[str, str]:
    """构造启动新进程用的干净环境：去掉 PyInstaller 注入的变量和 PATH 中的 _MEIPASS 项。"""
    env = os.environ.copy()
    for k in list(env):
        ku = k.upper()
        if ku.startswith("_PYI_") or ku.startswith("_MEIPASS") or ku in (
            "TCL_LIBRARY", "TK_LIBRARY", "PYTHONHOME", "PYTHONPATH",
        ):
            env.pop(k, None)
    meipass = getattr(sys, "_MEIPASS", None)
    path_key = next((k for k in env if k.upper() == "PATH"), None)
    if meipass and path_key:
        root = os.path.normcase(os.path.normpath(str(meipass)))
        kept = []
        for entry in env[path_key].split(os.pathsep):
            norm = os.path.normcase(os.path.normpath(entry))
            if norm == root or norm.startswith(root + os.sep):
                continue
            kept.append(entry)
        env[path_key] = os.pathsep.join(kept)
    return env


def _write_swap_batch(exe: Path, new_file: Path, pid: int | None = None) -> Path:
    pid_val = 0
    try:
        pid_val = int(pid) if pid is not None else 0
    except (TypeError, ValueError):
        pid_val = 0
    if pid_val <= 0:
        pid_val = 0
    tmp_dir = Path(tempfile.gettempdir())
    bat = tmp_dir / f"ComfyUILauncher_swap_{pid_val or os.getpid()}.bat"
    old_s = str(exe)
    new_s = str(new_file)
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal",
        f'set "OLD={old_s}"',
        f'set "NEW={new_s}"',
        'set "NEWTMP=%OLD%.new"',
        'set "OLDBAK=%OLD%.bak"',
    ]
    if pid_val:
        lines += [
            f'set "OLD_PID={pid_val}"',
            "rem 等待旧启动器进程退出（最多约 60 秒，每秒检查一次）",
            "set /a __wait=0",
            ":waitproc",
            'tasklist /FI "PID eq %OLD_PID%" 2>nul | find "%OLD_PID%" >nul',
            "if errorlevel 1 goto launch",
            "set /a __wait+=1",
            "if %__wait% GEQ 60 goto launch",
            "ping -n 2 127.0.0.1 >nul",
            "goto waitproc",
        ]
    lines += [
        ":launch",
        "rem 先复制到同盘符临时文件，避免跨盘符 move 锁失败",
        'copy /Y "%NEW%" "%NEWTMP%" >nul 2>&1',
        "if errorlevel 1 goto fail_copy",
        "set /a __tries=0",
        ":retry_move",
        'move /Y "%OLD%" "%OLDBAK%" >nul 2>&1',
        "if not errorlevel 1 goto swap",
        "set /a __tries+=1",
        "if %__tries% GEQ 25 goto fail_move",
        "ping -n 2 127.0.0.1 >nul",
        "goto retry_move",
        ":swap",
        'move /Y "%NEWTMP%" "%OLD%" >nul 2>&1',
        "if errorlevel 1 goto rollback",
        'del /F /Q "%NEW%" >nul 2>&1',
        "set _PYI_APPLICATION_HOME_DIR=",
        "set _PYI_ARCHIVE_FILE=",
        "set _PYI_PARENT_PROCESS_LEVEL=",
        "set _PYI_SPLASH_IPC=",
        "set _MEIPASS=",
        "set _MEIPASS2=",
        "set TCL_LIBRARY=",
        "set TK_LIBRARY=",
        "set PYTHONHOME=",
        "set PYTHONPATH=",
        'start "" "%OLD%"',
        "rem 等新进程起来后再删备份，删不掉就多试几次（杀软可能短暂锁定）",
        "set /a __del=0",
        ":delbak",
        "set /a __del+=1",
        'del /F /Q "%OLDBAK%" >nul 2>&1',
        'if not exist "%OLDBAK%" goto cleanup',
        "if %__del% GEQ 5 goto cleanup",
        "ping -n 2 127.0.0.1 >nul",
        "goto delbak",
        ":rollback",
        'move /Y "%OLDBAK%" "%OLD%" >nul 2>&1',
        'del /F /Q "%NEWTMP%" >nul 2>&1',
        "goto cleanup",
        ":fail_copy",
        'del /F /Q "%NEWTMP%" >nul 2>&1',
        "goto cleanup",
        ":fail_move",
        'del /F /Q "%NEWTMP%" >nul 2>&1',
        "goto cleanup",
        ":cleanup",
        '(goto) 2>nul & del /F /Q "%~f0"',
        "",
    ]
    text = "\r\n".join(lines)
    bat.write_bytes(text.encode("utf-8"))
    return bat


def apply_update(new_file: str, current_exe: str | None = None, pid: int | None = None) -> str | None:
    """应用更新：源码运行返回 None；打包运行时生成替换批处理并最小化启动。

    批处理逻辑：等待当前进程退出 → 同盘符原子替换（失败可回滚）→
    启动新 exe → 删除备份与批处理自身。返回批处理路径（源码运行时 None）。
    """
    if not getattr(sys, "frozen", False):
        return None
    exe = Path(current_exe or sys.executable).resolve()
    new = Path(new_file).resolve()
    if not new.is_file():
        raise FileNotFoundError(f"new file not found: {new}")
    if new == exe:
        raise ValueError("new file is the running executable")
    if pid is None:
        pid = os.getpid()
    bat = _write_swap_batch(exe, new, pid)
    comspec = os.environ.get("COMSPEC", "cmd.exe")
    subprocess.Popen(
        [comspec, "/c", str(bat)],
        cwd=str(exe.parent),
        creationflags=_CREATE_NO_WINDOW,
        close_fds=True,
        env=_clean_subprocess_env(),
    )
    return str(bat)


def make_manifest_example() -> dict:
    """更新清单示例（供发布脚本 / 文档参考）。"""
    return {
        "version": "0.2.1",
        "notes": "修复若干问题，优化启动速度。",
        "url": "https://github.com/<owner>/<repo>/releases/download/v0.2.1/ComfyUILauncher.exe",
        "sha256": "0" * 64,
        "force": False,
    }
