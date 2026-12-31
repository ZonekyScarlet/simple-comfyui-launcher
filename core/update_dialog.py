"""版本更新对话框：由侧栏底部「版本更新」打开，检查并下载启动器新版本。"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

import version
from core import updater
from core.bg import Bg


def _gh_proxy_url(url: str, cfg: dict) -> str:
    """github.com 下载地址转 gh-proxy 加速地址；其它域名返回空串。"""
    u = str(url or "").strip()
    if not u.lower().startswith(("https://github.com/", "http://github.com/")):
        return ""
    mirrors = ((cfg or {}).get("defaults") or {}).get("mirrors") or {}
    proxy = str(mirrors.get("github_proxy") or "https://gh-proxy.com/").strip()
    if not proxy:
        proxy = "https://gh-proxy.com/"
    if not proxy.endswith("/"):
        proxy += "/"
    return proxy + u


def _format_speed(bps: float) -> str:
    if bps >= 1048576:
        return f"{bps / 1048576:.1f} MB/s"
    return f"{bps / 1024:.1f} KB/s"


class UpdateDialog(QDialog):
    def __init__(self, parent, cfg: dict):
        super().__init__(parent)
        self.cfg = cfg
        self._busy = False
        self._result: dict | None = None
        self._downloaded_path = ""
        self._speed_bps = 0.0
        self._last_done = 0
        self._last_ts = 0.0
        self.setWindowTitle("版本更新")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        row = QHBoxLayout()
        row.setSpacing(10)
        title = QLabel("版本更新")
        title.setObjectName("H2")
        row.addWidget(title)
        ver = QLabel(f"当前版本 V{version.display_version()}")
        ver.setObjectName("Muted")
        row.addWidget(ver)
        row.addStretch(1)
        self.btn = QPushButton("检查更新")
        self.btn.setObjectName("CompactPrimary")
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.clicked.connect(self._on_click)
        row.addWidget(self.btn)
        lay.addLayout(row)

        self.status = QLabel("点击「检查更新」获取启动器最新版本。")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        self.bar = QProgressBar()
        self.bar.setObjectName("ResBar")
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.bar.hide()
        lay.addWidget(self.bar)
        self._style_bar()

        self._prog = {"pct": 0.0, "text": ""}
        self._prog_timer = QTimer(self)
        self._prog_timer.timeout.connect(self._refresh_progress)

        self.cancel_btn = QPushButton("取消下载")
        self.cancel_btn.setCursor(Qt.PointingHandCursor)
        self.cancel_btn.hide()
        self.cancel_btn.clicked.connect(self._on_cancel)
        lay.addWidget(self.cancel_btn)

        self._cancel_event = threading.Event()
        self._bg = Bg(self)

    def preset_result(self, res: dict) -> None:
        """启动自动检查发现新版本后预填结果，打开即显示并可直接下载。"""
        if not isinstance(res, dict) or not res.get("available"):
            return
        self._after_check(dict(res))

    def _reset_btn(self, text: str = "检查更新") -> None:
        self._busy = False
        self.btn.setText(text)
        self.btn.setEnabled(True)

    def _on_click(self) -> None:
        if self._busy:
            return
        if self._downloaded_path:
            self._busy = True
            self.btn.setEnabled(False)
            self.status.setText("正在退出并应用更新…")
            try:
                bat = updater.apply_update(self._downloaded_path, pid=os.getpid())
            except Exception:  # noqa: BLE001 - 转为中文友好提示
                self._busy = False
                self.btn.setEnabled(True)
                self.btn.setText("立即重启并更新")
                self.status.setText("应用更新失败，请关闭杀毒软件后重试，或手动下载新版本替换。")
                return
            if bat:
                app = QApplication.instance()
                if app is not None:
                    app.quit()
                return
            self._busy = False
            self.btn.setEnabled(True)
            self.btn.setText("立即重启并更新")
            self.status.setText("当前环境无法应用更新（开发模式不执行替换，正式 exe 下生效）")
            return
        res = self._result
        if isinstance(res, dict) and res.get("available"):
            url = str(res.get("url") or "").strip()
            if not url:
                self.status.setText("下载失败：更新地址为空")
                return
            self._busy = True
            self.btn.setEnabled(False)
            self.btn.setText("正在下载…")
            self.status.setText("正在下载…")
            self.bar.setValue(0)
            self.bar.show()
            self.cancel_btn.show()
            self._cancel_event.clear()
            self._prog["pct"] = 0.0
            self._prog["text"] = ""
            self._speed_bps = 0.0
            self._last_done = 0
            self._last_ts = 0.0
            self._prog_timer.start(100)
            sha = str(res.get("sha256") or "")
            mirrors = res.get("mirrors") or []
            fallback_urls: list[str] = []
            candidates: list[str] = []
            if isinstance(mirrors, list):
                candidates.extend(str(m or "").strip() for m in mirrors)
            candidates.append(_gh_proxy_url(url, self.cfg))
            for m in candidates:
                if m and m != url and m not in fallback_urls:
                    fallback_urls.append(m)
            self._bg.run(
                lambda: self._download(url, sha, fallback_urls),
                self._after_download,
                lambda e: self._after_download({"error": str(e)}),
            )
            return
        self._busy = True
        self.btn.setEnabled(False)
        self.btn.setText("检查中…")
        self.status.setText("正在检查更新…")
        self._bg.run(
            lambda: updater.check_update(self.cfg, version.__version__),
            self._after_check,
            lambda e: self._after_check({"error": str(e)}),
        )

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        from core import branding

        branding.apply_titlebar(self, self.cfg)

    def _style_bar(self) -> None:
        from core import branding

        pal = branding.palette_for(branding.theme_key(self.cfg))
        self.bar.setStyleSheet(
            f"QProgressBar#ResBar {{ background: {pal['bar_bg']}; border: none; border-radius: 4px; }}"
            f"QProgressBar#ResBar::chunk {{ background: {pal['primary']}; border-radius: 4px; }}"
        )

    def _refresh_progress(self) -> None:
        pct = int(self._prog.get("pct") or 0)
        self.bar.setValue(max(0, min(100, pct)))
        text = str(self._prog.get("text") or "")
        if text:
            self.status.setText(f"{text}（{pct}%）")

    def _on_cancel(self) -> None:
        self._cancel_event.set()
        self.status.setText("正在取消…")
        self.cancel_btn.setEnabled(False)

    def _download(self, url: str, sha: str, fallback_urls: list[str] | None = None) -> dict:
        holder = self._prog

        def on_prog(pct: float, done: int, total: int) -> None:
            now = time.monotonic()
            if self._last_ts <= 0:
                self._last_ts = now
                self._last_done = done
            elif now - self._last_ts >= 0.4:
                dt = now - self._last_ts
                inst = max(0.0, float(done - self._last_done)) / dt
                self._speed_bps = inst if self._speed_bps <= 0 else self._speed_bps * 0.7 + inst * 0.3
                self._last_done = done
                self._last_ts = now
            holder["pct"] = pct
            text = ""
            if total > 0:
                text = f"已下载 {done / 1048576:.1f} / {total / 1048576:.1f} MB"
            elif done > 0:
                text = f"已下载 {done / 1048576:.1f} MB"
            if text and self._speed_bps > 0 and done > 0:
                text += f" · {_format_speed(self._speed_bps)}"
            holder["text"] = text

        try:
            path = updater.download_file(
                url, tempfile.gettempdir(), sha256=sha,
                progress=on_prog, cancel_event=self._cancel_event,
                fallback_urls=fallback_urls or [], connections=6,
            )
        except updater.DownloadCancelled:
            return {"canceled": True}
        if not path:
            return {"error": "未获取到下载文件"}
        return {"path": path}

    def _after_check(self, res) -> None:
        res = res if isinstance(res, dict) else {}
        err = str(res.get("error") or "").strip()
        if err:
            self.status.setText(f"检查失败：{err}")
            self._reset_btn()
            return
        if res.get("available"):
            self._result = res
            latest = str(res.get("latest") or "").strip()
            notes = str(res.get("notes") or "").strip()
            msg = f"发现新版本 {latest}" if latest else "发现新版本"
            if notes:
                msg += f"（{notes}）"
            self.status.setText(msg)
            self._reset_btn("下载更新")
        else:
            self._result = None
            self.status.setText("已是最新版本")
            self._reset_btn()

    def _after_download(self, out) -> None:
        out = out if isinstance(out, dict) else {}
        self._prog_timer.stop()
        self.bar.hide()
        self.cancel_btn.hide()
        self.cancel_btn.setEnabled(True)
        if out.get("canceled"):
            self.status.setText("已取消下载；下次点「下载更新」会从断点继续。")
            self._reset_btn("下载更新")
            return
        err = str(out.get("error") or "").strip()
        if err:
            self.status.setText(f"下载失败：{err}\n下次下载会从断点继续，也可稍后重试。")
            self._reset_btn("下载更新")
            return
        path = str(out.get("path") or "").strip()
        if path:
            if not getattr(sys, "frozen", False):
                self._result = None
                self.status.setText("更新已下载（开发模式不执行替换，正式 exe 下生效）")
                self._reset_btn()
            else:
                self._downloaded_path = path
                self._result = None
                self._busy = False
                self.btn.setText("立即重启并更新")
                self.btn.setObjectName("CompactPrimary")
                self.btn.setEnabled(True)
                self.status.setText("新版本已下载并校验完成，点击「立即重启并更新」自动替换并重启。")
            return
        self.status.setText("下载失败：未获取到下载文件")
        self._reset_btn("下载更新")
