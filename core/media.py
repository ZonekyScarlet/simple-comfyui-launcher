"""视频/音频解码辅助：QtMultimedia（FFmpeg 后端）取视频首帧与音频波形。"""
from __future__ import annotations

from collections import deque

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtMultimedia import (
    QAudioDecoder,
    QAudioFormat,
    QMediaPlayer,
    QVideoSink,
)

_MAX_AUDIO_MS = 180_000
_MAX_AUDIO_CHUNKS = 2200


def fmt_ms(ms: int) -> str:
    s = max(0, int(ms or 0)) // 1000
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def render_waveform(peaks: list[float], width: int = 640, height: int = 180,
                    color: str = "#00b783") -> QImage:
    """把峰值序列画成透明底波形图；无峰值返回空白透明图。"""
    img = QImage(max(1, width), max(1, height), QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    if not peaks:
        return img
    p = QPainter(img)
    p.setPen(QPen(QColor(color), 1))
    bars = min(max(8, width // 3), 160)
    n = len(peaks)
    mid = height / 2.0
    step = width / float(bars)
    for i in range(bars):
        a = int(i * n / bars)
        b = max(a + 1, int((i + 1) * n / bars))
        peak = max(peaks[a:min(n, b)]) if a < n else 0.0
        h = max(1.0, min(1.0, peak) * (height - 6) / 2.0)
        x = int(i * step) + 1
        p.drawLine(x, int(mid - h), x, int(mid + h))
    p.end()
    return img


class AudioWaveformJob(QObject):
    """异步把音频解码为峰值波形图；done(QImage|None, duration_ms, error)。"""

    done = Signal(object, int, str)

    def __init__(self, path: str, parent=None, width: int = 640, height: int = 180,
                 color: str = "#00b783"):
        super().__init__(parent)
        self.path = path
        self._w, self._h, self._color = width, height, color
        self._peaks: list[float] = []
        self._dur_ms = 0
        self._finished = False
        self._decoder = QAudioDecoder(self)
        self._decoder.bufferReady.connect(self._on_buffer)
        self._decoder.finished.connect(self._on_finished)
        self._decoder.error.connect(self._on_error)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self._finish("解码超时"))

    def start(self) -> None:
        self._decoder.setSource(QUrl.fromLocalFile(self.path))
        self._decoder.start()
        self._timer.start(15000)

    def _on_buffer(self) -> None:
        while not self._finished and self._decoder.bufferAvailable():
            buf = self._decoder.read()
            if not buf.isValid():
                break
            fmt = buf.format()
            sf = fmt.sampleFormat()
            peak = 0.0
            try:
                mv = memoryview(buf.data())
                if sf == QAudioFormat.SampleFormat.Int16:
                    arr = mv.cast("h")
                    div = 32768.0
                elif sf == QAudioFormat.SampleFormat.Int32:
                    arr = mv.cast("i")
                    div = 2147483648.0
                elif sf == QAudioFormat.SampleFormat.Float:
                    arr = mv.cast("f")
                    div = 1.0
                elif sf == QAudioFormat.SampleFormat.UInt8:
                    arr = mv.cast("B")
                    div = 128.0
                else:
                    arr = None
                    div = 1.0
                if arr is not None and len(arr):
                    stride = max(1, len(arr) // 2048)
                    if sf == QAudioFormat.SampleFormat.UInt8:
                        peak = max(abs((v - 128) / 128.0) for v in arr[::stride])
                    else:
                        peak = max(abs(v) for v in arr[::stride]) / div
            except Exception:  # noqa: BLE001
                peak = 0.0
            self._peaks.append(min(1.0, float(peak)))
            self._dur_ms += max(1, int(buf.duration() // 1000))
            if self._dur_ms >= _MAX_AUDIO_MS or len(self._peaks) >= _MAX_AUDIO_CHUNKS:
                self._decoder.stop()
                self._finish("")
                return

    def _on_finished(self) -> None:
        self._finish("")

    def _on_error(self, _err) -> None:
        try:
            msg = str(self._decoder.errorString() or "音频解码失败")
        except Exception:  # noqa: BLE001
            msg = "音频解码失败"
        self._finish(msg)

    def _finish(self, err: str) -> None:
        if self._finished:
            return
        self._finished = True
        self._timer.stop()
        try:
            self._decoder.setSource(QUrl())
        except Exception:  # noqa: BLE001
            pass
        img = None
        if not err and self._peaks:
            img = render_waveform(self._peaks, self._w, self._h, self._color)
        self.done.emit(img, int(self._dur_ms), err)


class MediaThumbQueue(QObject):
    """按队列异步解码图库里视频首帧 / 音频波形，逐个完成后发 done(path, QImage|None, info)。"""

    done = Signal(str, object, dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._queue: deque[tuple[str, str]] = deque()
        self._seen: set[str] = set()
        self._cur: tuple[str, str] | None = None
        self._vdur = 0
        self._player = QMediaPlayer(self)
        self._sink = QVideoSink(self)
        self._player.setVideoSink(self._sink)
        self._sink.videoFrameChanged.connect(self._on_frame)
        self._player.durationChanged.connect(self._on_vdur)
        self._player.errorOccurred.connect(self._on_verr)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        self._ajob: AudioWaveformJob | None = None

    def request(self, path: str, kind: str) -> None:
        if not path or path in self._seen or kind not in ("video", "audio"):
            return
        self._seen.add(path)
        self._queue.append((path, kind))
        self._next()

    def reset(self) -> None:
        self._seen.clear()
        self._queue.clear()
        self._timer.stop()
        self._player.stop()
        self._player.setSource(QUrl())
        if self._ajob is not None:
            self._ajob.deleteLater()
            self._ajob = None
        self._cur = None

    def _next(self) -> None:
        if self._cur or not self._queue:
            return
        path, kind = self._queue.popleft()
        self._cur = (path, kind)
        self._timer.start(8000)
        if kind == "video":
            self._vdur = 0
            self._player.setSource(QUrl.fromLocalFile(path))
            self._player.play()
        else:
            job = AudioWaveformJob(path, self, 320, 110, "#00b783")
            job.done.connect(self._on_audio_done)
            self._ajob = job
            job.start()

    def _finish(self, path: str, img, info: dict) -> None:
        self._timer.stop()
        self._cur = None
        self._player.stop()
        self._player.setSource(QUrl())
        if self._ajob is not None:
            self._ajob.deleteLater()
            self._ajob = None
        self.done.emit(path, img, info)
        QTimer.singleShot(0, self._next)

    def _on_frame(self, frame) -> None:
        if not self._cur or self._cur[1] != "video" or not frame.isValid():
            return
        img = frame.toImage()
        if img.isNull():
            return
        self._finish(self._cur[0], img,
                     {"kind": "video", "w": img.width(), "h": img.height(),
                      "duration_ms": self._vdur})

    def _on_vdur(self, d) -> None:
        self._vdur = int(d or 0)

    def _on_verr(self, _err, msg) -> None:
        if self._cur and self._cur[1] == "video":
            self._finish(self._cur[0], None,
                         {"kind": "video", "error": str(msg or "视频解码失败")})

    def _on_timeout(self) -> None:
        if self._cur:
            self._finish(self._cur[0], None, {"kind": self._cur[1], "error": "解码超时"})

    def _on_audio_done(self, img, dur: int, err: str) -> None:
        if not self._cur or self._cur[1] != "audio":
            return
        self._finish(self._cur[0], img,
                     {"kind": "audio", "duration_ms": int(dur or 0), "error": str(err or "")})
