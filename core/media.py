"""视频封面缩略图辅助：Windows 原生 Shell 缩略图（零额外体积），不依赖 QtMultimedia。"""
from __future__ import annotations

import sys
import threading
from collections import deque

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QImage


def fmt_ms(ms: int) -> str:
    s = max(0, int(ms or 0)) // 1000
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def shell_video_thumbnail(path: str, size: int = 256) -> QImage | None:
    """仅在 Windows 上用 Shell 缩略图接口取视频封面，失败或非 Windows 返回 None。"""
    if sys.platform != "win32" or not path:
        return None
    try:
        import ctypes
        import uuid
        from ctypes import wintypes
    except Exception:  # noqa: BLE001
        return None

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _SIZE(ctypes.Structure):
        _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]

    class _BITMAP(ctypes.Structure):
        _fields_ = [
            ("bmType", wintypes.LONG),
            ("bmWidth", wintypes.LONG),
            ("bmHeight", wintypes.LONG),
            ("bmWidthBytes", wintypes.LONG),
            ("bmPlanes", wintypes.WORD),
            ("bmBitsPixel", wintypes.WORD),
            ("bmBits", ctypes.c_void_p),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    try:
        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        gdi32 = ctypes.windll.gdi32
        user32 = ctypes.windll.user32
        shell32.SHCreateItemFromParsingName.argtypes = [
            wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.GetDC.restype = ctypes.c_void_p
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.ReleaseDC.restype = ctypes.c_int
        gdi32.GetObjectW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        gdi32.GetObjectW.restype = ctypes.c_int
        gdi32.GetDIBits.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
            ctypes.c_void_p, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
        ]
        gdi32.GetDIBits.restype = ctypes.c_int
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi32.DeleteObject.restype = ctypes.c_int
    except Exception:  # noqa: BLE001
        return None

    _GetImageFn = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, _SIZE, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p),
    )
    _ReleaseFn = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)

    item = ctypes.c_void_p()
    hbm = ctypes.c_void_p()
    vtbl = None
    com_inited = False
    try:
        try:
            hr_init = ole32.CoInitializeEx(None, 0x2)
        except Exception:  # noqa: BLE001
            hr_init = -1
        com_inited = hr_init in (0, 1)

        g = uuid.UUID("{bcc18b79-ba16-442f-80c4-8a59c30c463b}")
        iid = _GUID(g.fields[0], g.fields[1], g.fields[2], (ctypes.c_ubyte * 8)(*g.bytes[8:]))
        if shell32.SHCreateItemFromParsingName(path, None, ctypes.byref(iid), ctypes.byref(item)) != 0:
            return None
        if not item.value:
            return None
        vtbl = ctypes.cast(item.value, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_image = _GetImageFn(vtbl[3])
        # SIIGBF_THUMBNAILONLY(0x08) | SIIGBF_BIGGERSIZEOK(0x01)
        if get_image(item, _SIZE(int(size), int(size)), 0x09, ctypes.byref(hbm)) != 0:
            return None
        if not hbm.value:
            return None
        bmp = _BITMAP()
        if gdi32.GetObjectW(hbm, ctypes.sizeof(bmp), ctypes.byref(bmp)) == 0:
            return None
        w, h = int(bmp.bmWidth), int(bmp.bmHeight)
        if w <= 0 or h <= 0:
            return None
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down 32-bit DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        buf = (ctypes.c_ubyte * (w * h * 4))()
        hdc = user32.GetDC(None)
        if not hdc:
            return None
        try:
            lines = gdi32.GetDIBits(hdc, hbm, 0, h, buf, ctypes.byref(bmi), 0)
        finally:
            user32.ReleaseDC(None, hdc)
        if lines != h:
            return None
        return QImage(bytes(buf), w, h, w * 4, QImage.Format.Format_RGB32).copy()
    except Exception:  # noqa: BLE001
        return None
    finally:
        if item.value and vtbl is not None:
            try:
                _ReleaseFn(vtbl[2])(item)
            except Exception:  # noqa: BLE001
                pass
        if hbm.value:
            try:
                gdi32.DeleteObject(hbm)
            except Exception:  # noqa: BLE001
                pass
        if com_inited:
            try:
                ole32.CoUninitialize()
            except Exception:  # noqa: BLE001
                pass


class MediaThumbQueue(QObject):
    """单后台线程按队列提取视频封面；done(path, QImage|None, info) 在主线程发出。"""

    done = Signal(str, object, dict)
    _result = Signal(str, object, dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._queue: deque[tuple[str, str]] = deque()
        self._seen: set[str] = set()
        self._cond = threading.Condition()
        self._generation = 0
        self._stop = False
        self._thread = threading.Thread(target=self._worker, name="media-thumb", daemon=True)
        self._thread.start()
        self._result.connect(self._relay, Qt.ConnectionType.QueuedConnection)
        if parent is not None:
            parent.destroyed.connect(self.shutdown)

    def _relay(self, path: str, img, info: dict) -> None:
        self.done.emit(path, img, info)

    def request(self, path: str, kind: str) -> None:
        if not path or kind != "video":
            return
        with self._cond:
            if self._stop or path in self._seen:
                return
            self._seen.add(path)
            self._queue.append((path, kind))
            self._cond.notify()

    def reset(self) -> None:
        with self._cond:
            self._generation += 1
            self._seen.clear()
            self._queue.clear()

    def shutdown(self) -> None:
        with self._cond:
            self._stop = True
            self._generation += 1
            self._queue.clear()
            self._cond.notify_all()

    def _worker(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._stop:
                    self._cond.wait()
                if self._stop:
                    return
                path, _kind = self._queue.popleft()
                gen = self._generation
            img = shell_video_thumbnail(path, 256)
            with self._cond:
                stale = self._stop or gen != self._generation
            if stale:
                continue
            try:
                if img is not None and not img.isNull():
                    self._result.emit(path, img, {"kind": "video"})
                else:
                    self._result.emit(path, None, {"kind": "video", "error": "无缩略图"})
            except RuntimeError:
                return
