"""ComfyUI 进程管理：启动/停止、Job Object 防孤儿、日志采集、自动重启、诊断报告。"""
from __future__ import annotations

import collections
import ctypes
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

from core import diag, healthcheck, runtime

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _decode_line(raw: bytes) -> str:
    """日志行解码：子进程可能输出 utf-8 或本地 GBK。"""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("gbk")
        except UnicodeDecodeError:
            return raw.decode("utf-8", errors="replace")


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
        self.last_preflight: list[dict] = []
        self.last_exit_code: int | None = None
        self.tail: collections.deque[str] = collections.deque(maxlen=200)
        self._proc: subprocess.Popen | None = None
        self._job: _JobObject | None = None
        self._stopping = False
        self._cmd_line = ""
        self._lock = threading.RLock()
        d = cfg.get("defaults", {})
        self.auto_restart = bool(d.get("auto_restart", True))
        try:
            self.auto_restart_max = max(0, int(d.get("auto_restart_max", 3)))
        except (TypeError, ValueError):
            self.auto_restart_max = 3
        self.restart_count = 0

    # ---------- 启动 ----------
    def start(self) -> bool:
        with self._lock:
            if self.state in ("starting", "running", "stopping"):
                return False
            self.restart_count = 0
            self._stopping = False
            self.error_hint = ""
            self.last_preflight = []
            if healthcheck.enabled(self.cfg):
                try:
                    issues = healthcheck.run_preflight(self.cfg)
                except Exception:  # noqa: BLE001
                    issues = []
                self.last_preflight = issues
                failed = healthcheck.failed_items(issues)
                if failed:
                    hint = "启动预检未通过：" + "；".join(
                        str(it.get("message") or it.get("key") or "未知问题") for it in failed
                    )
                    return self._fail_preflight(hint)
            return self._spawn()

    def _fail_preflight(self, hint: str) -> bool:
        self.state = "error"
        self.error_hint = hint
        self.pid = None
        report = diag.write_error_report(
            self.cfg, "preflight", -1, [], cmd=self._cmd_line, message=hint, gpu=self.gpu,
        )
        diag.write_state(self.cfg, "error", None, f"{hint}（{report.get('error_type')}）")
        return False

    def _spawn(self) -> bool:
        d = self.cfg.get("defaults", {})
        root = Path(d.get("comfyui_root", ""))
        py = runtime.comfy_python(self.cfg)
        main_py = root / "ComfyUI" / "main.py"
        missing = []
        if not py.exists():
            missing.append(f"python: {py}")
        if not main_py.exists():
            missing.append(f"ComfyUI/main.py: {main_py}")
        if missing:
            return self._fail_preflight("启动环境不完整：" + "；".join(missing))
        if self._port_open():
            return self._fail_preflight(f"端口 {self.port} 已被占用，可能有另一个 ComfyUI 正在运行")

        args = runtime.build_args(self.cfg, self.gpu)
        self._cmd_line = subprocess.list2cmdline([str(py), *args])
        log_dir = root / "_launcher" / "logs"
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self.log_path = log_dir / time.strftime("comfy_%Y%m%d_%H%M%S.log")
        self.error_hint = ""
        self.last_exit_code = None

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
                text=False,
                bufsize=0,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as e:  # noqa: BLE001
            self._proc = None
            return self._fail_preflight(f"进程创建失败：{e}")

        self.pid = self._proc.pid
        self._job = _JobObject()
        self._job.assign(self._proc)
        self.state = "starting"
        diag.write_env_json(self.cfg, self.gpu)
        diag.write_state(self.cfg, "starting", self.pid)
        threading.Thread(target=self._reader, args=(self._proc,), daemon=True).start()
        threading.Thread(target=self._monitor, args=(self._proc,), daemon=True).start()
        return True

    def _reader(self, proc: subprocess.Popen) -> None:
        """读取子进程输出并实时写日志。

        tqdm 进度用 \\r 回车刷新（不换行），按 \\n 迭代会让整段进度卡到结束后
        才落盘；这里按块读取，按 \\r 与 \\n 一起切分，每帧立即写入。
        """
        try:
            f = open(self.log_path, "a", encoding="utf-8", errors="replace") if self.log_path else None
        except Exception:
            f = None
        buf = b""
        try:
            fd = proc.stdout.fileno() if proc.stdout else None
            while True:
                chunk = os.read(fd, 4096) if fd is not None else b""
                if not chunk:
                    break
                buf += chunk
                # 统一按 \r 或 \n 切分：tqdm 的 \r 帧也逐帧落盘
                while True:
                    idx = -1
                    for i, b in enumerate(buf):
                        if b in (0x0A, 0x0D):
                            idx = i
                            break
                    if idx < 0:
                        break
                    seg = buf[:idx]
                    buf = buf[idx + 1:]
                    if not seg:
                        continue
                    text = _decode_line(seg)
                    self.tail.append(text)
                    if f:
                        try:
                            f.write(text + "\n")
                            f.flush()
                        except Exception:
                            pass
            if buf:
                text = _decode_line(buf)
                self.tail.append(text)
                if f:
                    try:
                        f.write(text + "\n")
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
                self.restart_count = 0
                diag.clear_error_report(self.cfg)
                diag.write_state(self.cfg, "running", proc.pid)
            time.sleep(0.5)
        code = proc.returncode
        self.last_exit_code = code
        if self._job:
            self._job.close()
            self._job = None
        if self._stopping:
            self.pid = None
            self.state = "stopped"
            diag.write_state(self.cfg, "stopped", None)
            return
        if code == 0:
            self.pid = None
            self.state = "stopped"
            diag.write_state(self.cfg, "stopped", None)
            return

        # 异常退出：写诊断报告，按需自动重启
        logs = list(self.tail)
        report = diag.write_error_report(
            self.cfg, "runtime", code, logs, self._cmd_line, gpu=self.gpu,
        )
        with self._lock:
            if self._stopping:
                self.pid = None
                self.state = "stopped"
                diag.write_state(self.cfg, "stopped", None)
                return
            self._proc = None
            self.pid = None
            if self.auto_restart and self.restart_count < self.auto_restart_max:
                self.restart_count += 1
                self.state = "starting"
                self.tail.clear()
                self._spawn()
                return
            self.state = "error"
            self.error_hint = f"启动失败（{report.get('error_type')}）"
            diag.write_state(self.cfg, "error", None, self.error_hint)

    # ---------- 停止 ----------
    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                if self.state != "error":
                    self.state = "stopped"
                diag.write_state(self.cfg, "stopped", None)
                return
            self._stopping = True
            self.state = "stopping"
            diag.write_state(self.cfg, "stopping", proc.pid)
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
            diag.write_state(self.cfg, "stopped", None)

    def shutdown(self) -> None:
        try:
            self.stop()
        except Exception:
            pass
        if self._job:
            self._job.close()
            self._job = None
