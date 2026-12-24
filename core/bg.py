"""后台任务桥接：线程内只做计算与 git 操作，结果由主线程 QTimer 取回。"""
from __future__ import annotations

import queue
import threading
import traceback

from PySide6.QtCore import QTimer


class Bg:
    """后台任务：线程内只做计算和 git 操作，结果由主线程的 QTimer 取回。

    供各页面复用，避免每个模块各维护一份相同的队列与轮询逻辑。
    """

    def __init__(self, parent):
        self._q: "queue.Queue" = queue.Queue()
        self._timer = QTimer(parent)
        self._timer.timeout.connect(self._drain)
        self._timer.start(100)

    def run(self, fn, callback, on_error=None) -> None:
        def _target():
            try:
                res = fn()
                self._q.put((callback, res, None))
            except Exception as e:  # noqa: BLE001
                self._q.put((on_error, None, str(e)))

        threading.Thread(target=_target, daemon=True).start()

    def _drain(self) -> None:
        while True:
            try:
                cb, res, err = self._q.get_nowait()
            except queue.Empty:
                break
            try:
                if err is not None:
                    if cb is not None:
                        cb(err)
                elif cb is not None:
                    cb(res)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
