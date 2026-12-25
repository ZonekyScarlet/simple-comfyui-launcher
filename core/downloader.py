"""F3 多连接断点续传下载器（纯标准库 + threading，不接触任何 Qt 控件）。

用法：
    dm = DownloadManager()
    tid = dm.enqueue(url, dest_path, sha256=None, connections=4)
    dm.observe()   # 主线程轮询，返回 [{id, status, progress, speed, error, ...}]
    dm.cancel(tid)  # 取消并清理 .part 分片
    dm.retry(tid)   # 失败后重试（保留已下载分片继续续传）

实现要点：
- HTTP Range 分块，分片文件为 <dest>.part0 / .part1 ...，重跑时按已有长度续传；
- 服务端不支持 Range（返回 200）或无法得知总长度时自动退化为单连接；
- 完成后合并分片、按 sha256 校验（若提供），失败最多自动重试 3 次；
- 进度/速度通过线程安全快照或可选回调返回，UI 侧请用 QTimer/Bg 取回。
"""
from __future__ import annotations

import hashlib
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

_UA = "ComfyUILauncher/3.0 (+download-manager)"
_CHUNK = 256 * 1024
_TIMEOUT = 20
_MAX_RETRY = 3
_MIN_SPLIT = 2 * 1024 * 1024
_MAX_CONNECTIONS = 8


def _readable_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"服务器返回 {exc.code}，无法下载"
    if isinstance(exc, urllib.error.URLError):
        return f"网络连接失败：{exc.reason}"
    if isinstance(exc, TimeoutError):
        return "网络连接超时，请稍后重试"
    if isinstance(exc, OSError):
        return f"文件读写失败：{exc}"
    return f"下载出错：{exc}"


class _Task:
    """单个下载任务的线程安全状态。"""

    def __init__(self, task_id: str, url: str, dest: Path, sha256: str | None, connections: int):
        self.id = task_id
        self.url = url
        self.dest = dest
        self.sha256 = (sha256 or "").strip().lower() or None
        self.connections = max(1, min(_MAX_CONNECTIONS, int(connections or 1)))
        self.cancel_flag = threading.Event()
        self.status = "queued"
        self.progress = 0.0
        self.downloaded = 0
        self.total = 0
        self.speed = 0.0
        self.error = ""
        self.verified: bool | None = None
        self.attempts = 0
        self.active_connections = 1
        self._lock = threading.Lock()
        self._sample_bytes = 0
        self._sample_time = time.monotonic()

    def set(self, **kw) -> None:
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def reset_progress(self, done: int) -> None:
        with self._lock:
            self.downloaded = done
            self.progress = min(99.9, done / self.total * 100) if self.total > 0 else 0.0
            self.speed = 0.0
            self._sample_bytes = done
            self._sample_time = time.monotonic()

    def add_bytes(self, n: int) -> None:
        with self._lock:
            self.downloaded += n
            now = time.monotonic()
            dt = now - self._sample_time
            if dt >= 0.5:
                inst = (self.downloaded - self._sample_bytes) / dt
                self.speed = inst if self.speed <= 0 else self.speed * 0.6 + inst * 0.4
                self._sample_bytes = self.downloaded
                self._sample_time = now
            if self.total > 0:
                self.progress = min(99.9, self.downloaded / self.total * 100)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "id": self.id,
                "url": self.url,
                "filename": self.dest.name,
                "dest": str(self.dest),
                "status": self.status,
                "progress": round(self.progress, 1),
                "downloaded": self.downloaded,
                "total": self.total,
                "speed": round(self.speed, 1),
                "sha256": self.sha256 or "",
                "verified": self.verified,
                "error": self.error,
                "attempts": self.attempts,
                "connections": self.active_connections,
            }


class DownloadManager:
    """多任务下载队列；所有网络与文件写入都在后台守护线程内完成。"""

    def __init__(self, on_change=None, default_connections: int = 4):
        self._on_change = on_change
        self.default_connections = max(1, int(default_connections or 4))
        self._tasks: dict[str, _Task] = {}
        self._lock = threading.Lock()
        self._seq = 0

    # ---------------- 对外接口 ----------------
    def enqueue(self, url: str, dest_path, sha256: str | None = None, connections: int = 4) -> str:
        dest = Path(dest_path)
        with self._lock:
            self._seq += 1
            task_id = f"dl-{self._seq}"
            task = _Task(task_id, str(url or ""), dest, sha256, connections or self.default_connections)
            self._tasks[task_id] = task
        self._start(task)
        return task_id

    def cancel(self, task_id: str) -> None:
        task = self._tasks.get(task_id)
        if task is None:
            return
        task.cancel_flag.set()
        task.set(status="canceled", error="已取消", speed=0.0)
        self._cleanup(task)
        self._notify(task_id)

    def retry(self, task_id: str) -> bool:
        """失败/取消后重跑，已存在的分片会被复用实现断点续传。"""
        task = self._tasks.get(task_id)
        if task is None or task.status in ("queued", "running", "merging", "verifying", "done", "retrying"):
            return False
        task.cancel_flag = threading.Event()
        task.set(status="queued", error="", speed=0.0, verified=None, attempts=0)
        task.reset_progress(0)
        self._start(task)
        return True

    def observe(self) -> list[dict]:
        """主线程调用：返回全部任务状态快照（新的在前）。"""
        with self._lock:
            tasks = list(self._tasks.values())
        return [t.snapshot() for t in reversed(tasks)]

    # ---------------- 内部实现 ----------------
    def _start(self, task: _Task) -> None:
        threading.Thread(target=self._run, args=(task,), daemon=True).start()

    def _notify(self, task_id: str) -> None:
        cb = self._on_change
        if cb is not None:
            try:
                cb(task_id)
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _part_path(task: _Task, index: int) -> Path:
        return Path(f"{task.dest}.part{index}")

    def _cleanup(self, task: _Task) -> None:
        for i in range(_MAX_CONNECTIONS + 1):
            try:
                self._part_path(task, i).unlink(missing_ok=True)
            except OSError:
                pass

    def _run(self, task: _Task) -> None:
        if not task.url:
            task.set(status="error", error="下载地址为空")
            self._notify(task.id)
            return
        for attempt in range(1, _MAX_RETRY + 1):
            if task.cancel_flag.is_set():
                self._cleanup(task)
                return
            task.set(status="running", error="", attempts=attempt)
            self._notify(task.id)
            try:
                ok, msg = self._attempt(task)
            except Exception as e:  # noqa: BLE001
                ok, msg = False, _readable_error(e)
            if ok:
                task.set(status="done", progress=100.0, error="", speed=0.0)
                self._notify(task.id)
                return
            if task.cancel_flag.is_set():
                self._cleanup(task)
                return
            task.set(error=msg, status="retrying" if attempt < _MAX_RETRY else "error", speed=0.0)
            self._notify(task.id)
            if attempt < _MAX_RETRY:
                time.sleep(1.0)

    def _attempt(self, task: _Task) -> tuple[bool, str]:
        dest = task.dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        total, range_ok = self._probe(task.url)
        task.set(total=total)

        parts = 1
        if range_ok and total >= _MIN_SPLIT:
            parts = min(task.connections, _MAX_CONNECTIONS, max(1, total // (512 * 1024)))
        task.set(active_connections=parts)

        if parts == 1 and total > 0 and range_ok:
            ranges: list[tuple[int, int | None]] = [(0, total - 1)]
        elif parts == 1:
            ranges = [(0, None)]
        else:
            step = total // parts
            ranges = [(i * step, (total - 1) if i == parts - 1 else (i + 1) * step - 1) for i in range(parts)]

        existing = 0
        for i, (start, end) in enumerate(ranges):
            p = self._part_path(task, i)
            try:
                size = p.stat().st_size if p.is_file() else 0
            except OSError:
                size = 0
            expected = (end - start + 1) if end is not None else None
            if expected is not None and size > expected:
                try:
                    with p.open("r+b") as f:
                        f.truncate(expected)
                    size = expected
                except OSError:
                    p.unlink(missing_ok=True)
                    size = 0
            existing += size
        task.reset_progress(existing)

        errors: list[str] = []
        err_lock = threading.Lock()

        def worker(index: int, start: int, end: int | None) -> None:
            try:
                self._worker(task, index, start, end, parts)
            except Exception as e:  # noqa: BLE001
                with err_lock:
                    errors.append(_readable_error(e))
                # Range 被忽略时降级为单连接重试
                if parts > 1:
                    task.connections = 1

        threads = [threading.Thread(target=worker, args=(i, s, e), daemon=True) for i, (s, e) in enumerate(ranges)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if task.cancel_flag.is_set():
            return False, "已取消"
        if errors:
            return False, errors[0]

        for i, (start, end) in enumerate(ranges):
            expected = (end - start + 1) if end is not None else None
            try:
                size = self._part_path(task, i).stat().st_size
            except OSError:
                size = 0
            if expected is not None and size != expected:
                return False, "分片不完整，将自动续传重试"

        task.set(status="merging")
        self._notify(task.id)
        try:
            with dest.open("wb") as out:
                for i in range(parts):
                    with self._part_path(task, i).open("rb") as src:
                        while True:
                            buf = src.read(_CHUNK)
                            if not buf:
                                break
                            out.write(buf)
        except OSError as e:
            return False, _readable_error(e)

        if task.sha256:
            task.set(status="verifying")
            self._notify(task.id)
            digest = self._sha256(dest)
            if digest != task.sha256:
                task.set(verified=False)
                dest.unlink(missing_ok=True)
                return False, "SHA256 校验不一致，已删除文件并重试"
            task.set(verified=True)

        self._cleanup(task)
        return True, ""

    @staticmethod
    def _sha256(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as f:
            while True:
                buf = f.read(_CHUNK)
                if not buf:
                    break
                h.update(buf)
        return h.hexdigest()

    @staticmethod
    def _probe(url: str) -> tuple[int, bool]:
        """用 Range: bytes=0-0 探测总长度与 Range 支持情况；失败时退化为单连接。"""
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _UA, "Range": "bytes=0-0"})
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                status = getattr(resp, "status", 200) or 200
                cr = resp.headers.get("Content-Range") or ""
                if status == 206 and "/" in cr:
                    try:
                        return int(cr.rsplit("/", 1)[1].strip()), True
                    except ValueError:
                        return 0, True
                cl = resp.headers.get("Content-Length") or ""
                try:
                    return int(cl), status == 206
                except ValueError:
                    return 0, status == 206
        except Exception:  # noqa: BLE001
            return 0, False

    @staticmethod
    def _worker(task: _Task, index: int, start: int, end: int | None, parts: int) -> None:
        part = DownloadManager._part_path(task, index)
        try:
            have = part.stat().st_size if part.is_file() else 0
        except OSError:
            have = 0
        if end is not None and have >= end - start + 1:
            return
        cur = start + have
        if end is not None and cur > end:
            return

        headers = {"User-Agent": _UA}
        if cur > 0 or end is not None or start > 0:
            headers["Range"] = f"bytes={cur}-{'' if end is None else end}"
        req = urllib.request.Request(task.url, headers=headers)
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            status = getattr(resp, "status", 200) or 200
            if status not in (200, 206):
                raise RuntimeError(f"服务器返回 {status}")
            if status == 200 and (parts > 1 or have > 0):
                raise RuntimeError("服务器不支持分块下载，已自动切换为单连接")
            with part.open("ab" if have else "wb") as f:
                while True:
                    if task.cancel_flag.is_set():
                        return
                    buf = resp.read(_CHUNK)
                    if not buf:
                        break
                    f.write(buf)
                    task.add_bytes(len(buf))
