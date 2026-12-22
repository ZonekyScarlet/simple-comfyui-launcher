"""ComfyUI 进程管理：启动/停止、Job Object 防孤儿、日志采集。"""
from __future__ import annotations

import collections
import ctypes
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

from core import runtime

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class _JobObject:
    """Windows Job Object：启动器退出时自动结束子进程树。"""

    def __init__(self):
        self.handle = None
        self._k32 = None
        if os.name != "nt":
            return
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = ctypes.c_void_p
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            h = k32.CreateJobObjectW(None, None)
            if not h:
                return
            info = _JobExtendedLimitInfo()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            k32.SetInformationJobObject.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
            ]
            ok = k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info))
            if ok:
                self.handle = h
                self._k32 = k32
            else:
                k32.CloseHandle(ctypes.c_void_p(h))
        except Exception:
            self.handle = None

    def assign(self, proc: subprocess.Popen) -> None:
        if not self.handle or os.name != "nt":
            return
        try:
            hproc = ctypes.c_void_p(int(proc._handle))  # noqa: SLF001
            self._k32.AssignProcessToJobObject(ctypes.c_void_p(self.handle), hproc)
        except Exception:
            pass

    def close(self) -> None:
        if self.handle and os.name == "nt":
            try:
                self._k32.CloseHandle(ctypes.c_void_p(self.handle))
            except Exception:
                pass
        self.handle = None


class _JobBasicLimitInfo(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JobExtendedLimitInfo(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimitInfo),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class ComfyProcess:
    """管理一个 ComfyUI 实例，状态：stopped / starting / running / stopping / error。"""

    def __init__(self, cfg: dict, gpu: dict | None = None):
        self.cfg = cfg
        self.gpu = gpu
        self.state = "stopped"
        self.pid: int | None = None
        self.port = int(cfg.get("defaults", {}).get("port", 8188))
        self.log_path: Path | None = None
        self.error_hint = ""
        self.last_exit_code: int | None = None
        self.tail: collections.deque[str] = collections.deque(maxlen=200)
        self._proc: subprocess.Popen | None = None
        self._job: _JobObject | None = None
        self._stopping = False
        self._lock = threading.Lock()

    # ---------- 启动 ----------
    def start(self) -> bool:
        with self._lock:
            if self.state in ("starting", "running", "stopping"):
                return False
            d = self.cfg.get("defaults", {})
            root = Path(d.get("comfyui_root", ""))
            py = runtime.comfy_python(self.cfg)
            main_py = root / "ComfyUI" / "main.py"
            if not py.exists() or not main_py.exists():
                self.state = "error"
                self.error_hint = f"找不到 Python 或 ComfyUI：{root}"
                return False
            args = runtime.build_args(self.cfg, self.gpu)
            run_dir = root / "_launcher"
            log_dir = run_dir / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            self.log_path = log_dir / time.strftime("comfy_%Y%m%d_%H%M%S.log")
            self.tail.clear()
            self.error_hint = ""
            self.last_exit_code = None
            self._stopping = False
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"
            mirrors = d.get("mirrors", {})
            if mirrors.get("pypi"):
                env.setdefault("PIP_INDEX_URL", mirrors["pypi"])
            try:
                self._proc = subprocess.Popen(
                    [str(py), *args],
                    cwd=str(root),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=CREATE_NO_WINDOW,
                )
            except Exception as e:  # noqa: BLE001
                self.state = "error"
                self.error_hint = f"进程创建失败：{e}"
                self._proc = None
                return False
            self.pid = self._proc.pid
            self._job = _JobObject()
            self._job.assign(self._proc)
            self.state = "starting"
            threading.Thread(target=self._reader, args=(self._proc,), daemon=True).start()
            threading.Thread(target=self._monitor, args=(self._proc,), daemon=True).start()
            return True

    def _reader(self, proc: subprocess.Popen) -> None:
        try:
            f = open(self.log_path, "a", encoding="utf-8", errors="replace") if self.log_path else None
        except Exception:
            f = None
        try:
            for line in proc.stdout:
                self.tail.append(line.rstrip("\n"))
                if f:
                    try:
                        f.write(line)
                        f.flush()
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            if f:
                try:
                    f.close()
                except Exception:
                    pass

    def _port_open(self) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=0.4):
                return True
        except OSError:
            return False

    def _monitor(self, proc: subprocess.Popen) -> None:
        became_running = False
        while proc.poll() is None:
            if not became_running and self.state == "starting" and self._port_open():
                became_running = True
                self.state = "running"
            time.sleep(0.5)
        code = proc.returncode
        self.last_exit_code = code
        if self._job:
            self._job.close()
            self._job = None
        self.pid = None
        if self._stopping:
            self.state = "stopped"
        elif code == 0:
            self.state = "stopped"
        else:
            self.state = "error"
            if not self.error_hint:
                self.error_hint = "ComfyUI 启动失败"

    # ---------- 停止 ----------
    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                if self.state not in ("error",):
                    self.state = "stopped"
                return
            self._stopping = True
            self.state = "stopping"
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW,
                )
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                proc.wait(timeout=8)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            self.state = "stopped"
            self._proc = None
            self.pid = None

    def shutdown(self) -> None:
        try:
            self.stop()
        except Exception:
            pass
        if self._job:
            self._job.close()
            self._job = None
