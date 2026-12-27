"""版本更新对话框：由侧栏底部「版本更新」打开，检查并下载启动器新版本。"""
from __future__ import annotations

import tempfile

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

import version
from core import updater
from core.bg import Bg


class UpdateDialog(QDialog):
    def __init__(self, parent, cfg: dict):
        super().__init__(parent)
        self.cfg = cfg
        self._busy = False
        self._result: dict | None = None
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
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.clicked.connect(self._on_click)
        row.addWidget(self.btn)
        lay.addLayout(row)

        self.status = QLabel("点击「检查更新」获取启动器最新版本。")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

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
            sha = str(res.get("sha256") or "")
            self._bg.run(
                lambda: self._download(url, sha),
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

    @staticmethod
    def _download(url: str, sha: str) -> dict:
        path = updater.download_file(url, tempfile.gettempdir(), sha256=sha)
        if not path:
            return {"error": "未获取到下载文件"}
        return {"applied": updater.apply_update(path)}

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
        err = str(out.get("error") or "").strip()
        if err:
            self.status.setText(f"下载失败：{err}")
            self._reset_btn("下载更新")
            return
        self._result = None
        if out.get("applied") is None:
            self.status.setText("开发模式不执行替换，正式 exe 下生效")
        else:
            self.status.setText("更新已下载，重启启动器后生效")
        self._reset_btn()
