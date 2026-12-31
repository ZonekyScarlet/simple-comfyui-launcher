"""运行日志独立窗口：读取最近的 comfy_*.log，支持关键字过滤、复制与打开日志目录。

底部双进度条：模型下载（蓝）与采样生成（绿）分别实时显示，解析 ComfyUI 的
tqdm 进度行（如 ``45%|...| 2.1G/4.7G [00:12<00:15, 172MB/s]``）。
"""
from __future__ import annotations

import os
import re
from collections import deque
from pathlib import Path
from urllib.parse import quote, urlencode

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.bg import Bg

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")

# tqdm 进度行：xx%|███| n/m [00:12<00:15, 1.5it/s, ...]；\r 使多帧可能挤在同一行
_TQDM_RE = re.compile(
    r"(?P<prefix>[^|\[\r]*?)\s*(?P<pct>\d{1,3})%\|[^|]*\|\s*"
    r"(?P<done>[\d.]+\w*)/(?P<total>[\d.]+\w*)\s*\[(?P<rest>[^]]*)\]"
)
_SPEED_RE = re.compile(r"[\d.?]+\s*(?P<unit>B/s|KB/s|MB/s|GB/s|it/s|s/it)")
_MODEL_EXT_RE = re.compile(r"\.(?:safetensors|ckpt|pt|pth|gguf|bin)\b", re.I)


def strip_ansi(text: str) -> str:
    """去掉终端颜色/控制转义序列，避免 Qt 纯文本框显示成方框乱码。"""
    return _ANSI_RE.sub("", text).replace("\r", "").replace("\x1b", "").replace("\x07", "")


def _mojibake_signature(line: str) -> bool:
    """所有非 ASCII 字符的 GBK 首字节都落在 UTF-8 多字节前导区 E2-F0。

    这是「UTF-8 多字节序列被 GBK 配对解读」的典型指纹；正常汉字的 GBK
    首字节多在 B0-F7，不会整行都命中该区间。
    """
    chars = [c for c in line if ord(c) > 0x7F]
    if not chars:
        return False
    for c in chars:
        try:
            b = c.encode("gbk")
        except UnicodeEncodeError:
            return False
        if not (0xE2 <= b[0] <= 0xF0):
            return False
    return True


def fix_mojibake(line: str) -> str:
    """尝试恢复「UTF-8 字节被按 GBK 误解码」产生的乱码行。

    双层判定（不依赖特征字白名单），满足其一才替换：
    A. 主体恢复：非 ASCII ≥ 3 个，且恢复后替换符不超过其一半；
    B. 孤立符号：ASCII 主导行（非 ASCII ≤ 1/3 长度）且全部非 ASCII 字符
       都带 mojibake 指纹（GBK 首字节落在 UTF-8 前导区）。
    另需整行能 encode 回 GBK，且恢复结果与原行不同。
    恢复后剔除 U+FFFD（上游配对时已丢失的字节），保持文本干净可读。

    可覆盖：汉字乱码（閰嶇疆… → 配置…）、ASCII-art 横幅乱码（鈻堚枅… → ███╗）
    以及混在英文里的孤立错解符号。正常中文/英文/模型列表行原样返回。
    """
    if len(line) < 4:
        return line
    non_ascii = sum(1 for c in line if ord(c) > 0x7F)
    if non_ascii < 1:
        return line
    try:
        raw = line.encode("gbk")
    except UnicodeEncodeError:
        return line
    cand = raw.decode("utf-8", errors="replace")
    if cand == line:
        return line
    bad = cand.count("\ufffd")
    if not ((non_ascii >= 3 and bad * 2 <= non_ascii)
            or (non_ascii * 3 <= len(line) and _mojibake_signature(line))):
        return line
    return cand.replace("\ufffd", "")


def parse_progress_line(line: str) -> dict | None:
    """把一行 tqdm 文本解析成进度信息；非进度行返回 None。

    返回 {"kind": "download"|"generate", "pct": 0-100, "label": str}。
    速度单位为 B/s~GB/s 视为模型下载；it/s 或 s/it 视为采样生成。
    一行里可能有多帧（tqdm 用 \\r 覆盖刷新后被合并），取最后一帧。
    """
    frames = [m for m in _TQDM_RE.finditer(line) if _SPEED_RE.search(m.group("rest"))]
    if not frames:
        return None
    m = frames[-1]
    rest = m.group("rest")
    speed = _SPEED_RE.search(rest)
    unit = speed.group("unit") if speed else ""
    if unit in ("it/s", "s/it"):
        kind = "generate"
    elif unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        kind = "download"
    else:
        return None
    prefix = m.group("prefix").strip()
    speed_text = speed.group(0).strip() if speed else ""
    label = f"{prefix}  {m.group('done')}/{m.group('total')}  {speed_text}" if prefix else (
        f"{m.group('done')}/{m.group('total')}  {speed_text}"
    )
    return {"kind": kind, "pct": min(100, max(0, int(m.group("pct")))), "label": label}


def _clean_line(raw: str) -> str:
    """清理一行日志：处理 \\r 覆盖帧并去掉 ANSI/乱码。

    tqdm 用 \\r 回车刷新进度，终端里前帧被后帧覆盖；读取时只保留最后一帧，
    避免把一长串进度帧全显示出来。
    """
    parts = [strip_ansi(p) for p in str(raw).split("\r")]
    parts = [p for p in parts if p.strip()]
    if not parts:
        return ""
    return fix_mojibake(parts[-1])


def _collapse_progress(lines: list[str]) -> list[str]:
    """把连续的同类型进度行折叠成一行（只保留最新帧），避免挤爆行数窗口。"""
    out: list[str] = []
    last_kind: str | None = None
    for ln in lines:
        info = parse_progress_line(ln)
        if info is not None and info["kind"] == last_kind and out:
            out[-1] = ln            # 同类型连续进度：覆盖上一帧
            continue
        out.append(ln)
        last_kind = info["kind"] if info is not None else None
    return out


# 报错识别：Traceback 块、[ERROR]、CUDA OOM 以及 NameError/RuntimeError 这类异常后缀
_ERR_RE = re.compile(
    r"Traceback \(most recent call last\)|\[ERROR\]|CUDA out of memory|\b\w*(?:Error|Exception)\b"
)
# 发给 WorkBuddy 的正文上限（字符）：中文 URL 编码后约 9 倍，需留在命令行 32767 字符以内
_AGENT_PROMPT_LIMIT = 2500


def collect_errors(lines: list[str], max_lines: int = 120) -> list[str]:
    """挑出日志里的报错行；Traceback 连同后面堆栈一起带出。"""
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n and len(out) < max_lines:
        ln = lines[i]
        if not _ERR_RE.search(ln):
            i += 1
            continue
        out.append(ln)
        if "Traceback" in ln:
            j = i + 1
            while j < n and j - i <= 30 and lines[j].strip() and len(out) < max_lines:
                out.append(lines[j])
                j += 1
            i = j
        else:
            i += 1
    return out


def build_agent_prompt(cfg: dict, lines: list[str], path: str) -> str:
    """拼出发给 WorkBuddy 的检查请求；没有报错行返回空串。"""
    errs = collect_errors(lines)
    if not errs:
        return ""
    import version
    from core import envs

    env_key = envs.current_env(cfg)
    env = envs.ENV_LABELS.get(env_key, env_key)
    root = str((cfg.get("defaults", {}) or {}).get("comfyui_root", "") or "")
    head = (
        "请帮我检查下面这份 ComfyUI 运行日志里的报错，说明原因并给出解决步骤。\n"
        f"环境：{env}；启动器版本：{version.display_version()}；ComfyUI 目录：{root}\n"
        f"日志文件：{path}\n\n【报错片段】\n"
    )
    tail_label = "\n\n【日志最后部分】\n"
    room = _AGENT_PROMPT_LIMIT - len(head) - len(tail_label)
    err_text = "\n".join(errs)
    if len(err_text) > room // 2:
        err_text = err_text[: room // 2]
    tail = "\n".join(lines[-200:])
    tail_room = room - len(err_text)
    if tail_room <= 0:
        tail = ""
    elif len(tail) > tail_room:
        tail = "…" + tail[-tail_room:]
    return head + err_text + (tail_label + tail if tail else "")


def _task_deeplink(prompt: str) -> str:
    """WorkBuddy 的 task 协议链接：打开新任务并把 prompt 预填进输入框。"""
    return "workbuddy://task?" + urlencode(
        {"action": "start", "prompt": prompt[:8000]}, quote_via=quote
    )


def _workbuddy_exe() -> str:
    """从 workbuddy:// 协议注册表取程序路径；未安装时返回空串。"""
    if os.name != "nt":
        return ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Classes\workbuddy\shell\open\command"
        ) as k:
            cmd = str(winreg.QueryValue(k, "") or "").strip()
    except OSError:
        return ""
    if not cmd:
        return ""
    if cmd.startswith('"'):
        exe = cmd.split('"', 2)[1]
    else:
        exe = cmd.split(" ", 1)[0]
    return exe if exe.lower().endswith(".exe") else ""


def open_workbuddy(prompt: str) -> bool:
    """把 prompt 送进 WorkBuddy：直接带 URL 启动（长链接不受 ShellExecute 限制），失败再走协议。"""
    url = _task_deeplink(prompt)
    exe = _workbuddy_exe()
    if exe:
        try:
            import subprocess

            flags = 0x00000008 if os.name == "nt" else 0  # DETACHED_PROCESS
            subprocess.Popen([exe, url], creationflags=flags, close_fds=True)
            return True
        except OSError:
            pass
    return QDesktopServices.openUrl(QUrl(url))


class LogDialog(QDialog):
    """独立日志查看窗口（非模态）。"""

    def __init__(self, parent, cfg: dict):
        super().__init__(parent)
        self.cfg = cfg
        d = cfg.get("defaults", {}) or {}
        self._dir = Path(str(d.get("comfyui_root", "") or "")) / "_launcher" / "logs"
        self._lines: list[str] = []
        self._path = ""

        self.setWindowTitle("运行日志")
        self.resize(900, 600)
        self.setMinimumSize(720, 480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        tools = QHBoxLayout()
        tools.setSpacing(8)
        self.btn_refresh = QPushButton("刷新")
        self.btn_copy = QPushButton("复制")
        self.btn_open = QPushButton("打开日志目录")
        self.btn_agent = QPushButton("AGENT 检测报错")
        self.btn_agent.setCursor(Qt.PointingHandCursor)
        self.btn_agent.setToolTip("自动打开 WorkBuddy，把日志中的报错片段填进对话框，回车即可发送给 AI 排查")
        for b in (self.btn_refresh, self.btn_copy, self.btn_open, self.btn_agent):
            b.setCursor(Qt.PointingHandCursor)
            tools.addWidget(b)
        tools.addStretch(1)
        self.btn_pin = QPushButton("置顶")
        self.btn_pin.setCheckable(True)
        self.btn_pin.setCursor(Qt.PointingHandCursor)
        self.btn_pin.setToolTip("让日志窗口始终保持在其它窗口最前")
        self.btn_pin.toggled.connect(self._toggle_pin)
        tools.addWidget(self.btn_pin)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("按关键字过滤（留空显示全部）")
        self.filter_edit.setMaximumWidth(280)
        tools.addWidget(self.filter_edit)
        lay.addLayout(tools)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        pal = {
            "input_bg": "#1f1f22",
            "input_text": "#f5f5f7",
            "card_border": "#3a3a3d",
            "primary": "#0a84ff",
            "success": "#30d158",
            "bar_bg": "#3a3a3e",
        }
        try:
            from core import branding
            p = branding.palette_for(branding.theme_key(self.cfg))
            pal = {
                "input_bg": p["input_bg"],
                "input_text": p["input_text"],
                "card_border": p["card_border"],
                "primary": p["primary"],
                "success": p.get("success", p["primary"]),
                "bar_bg": p.get("bar_bg", "#3a3a3e"),
            }
        except Exception:  # noqa: BLE001
            pass
        self.view.setStyleSheet(
            f"QPlainTextEdit {{ background: {pal['input_bg']}; color: {pal['input_text']}; "
            f"border: 1px solid {pal['card_border']}; border-radius: 10px; padding: 10px; "
            f"selection-background-color: {pal['primary']}; selection-color: #ffffff; }}"
        )
        font = QFont("Consolas")
        self.view.setFont(font)
        lay.addWidget(self.view, 1)

        self.status = QLabel("正在读取日志…")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        # ---------- 双进度条：下载（蓝）/ 生成（绿） ----------
        bars = QWidget()
        bv = QVBoxLayout(bars)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.setSpacing(4)

        def _bar_row(title: str, color: str) -> tuple[QProgressBar, QLabel]:
            row = QHBoxLayout()
            row.setSpacing(8)
            name = QLabel(title)
            name.setObjectName("Muted")
            name.setFixedWidth(64)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(0)
            bar.setTextVisible(False)
            bar.setFixedHeight(6)
            bar.setStyleSheet(
                f"QProgressBar {{ background: {pal['bar_bg']}; border: none; border-radius: 3px; }}"
                f"QProgressBar::chunk {{ background: {color}; border-radius: 3px; }}"
            )
            val = QLabel("")
            val.setObjectName("Muted")
            val.setFixedWidth(280)
            val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row.addWidget(name)
            row.addWidget(bar, 1)
            row.addWidget(val)
            bv.addLayout(row)
            return bar, val

        self.dl_bar, self.dl_val = _bar_row("模型下载", pal["primary"])
        self.gen_bar, self.gen_val = _bar_row("生成进度", pal["success"])
        bars.setVisible(False)
        self._bars_widget = bars
        lay.addWidget(bars)
        self._dl_active = False
        self._gen_active = False

        self._bg = Bg(self)
        self.btn_refresh.clicked.connect(self._load_log)
        self.btn_copy.clicked.connect(self._copy_log)
        self.btn_open.clicked.connect(self._open_log_dir)
        self.btn_agent.clicked.connect(self._send_to_agent)
        self.filter_edit.textChanged.connect(lambda _t: self._render())

        # 实时跟进：增量读取新追加的日志行（正文 + 进度条一起刷新）
        self._offset = 0        # 已读到的文件字节位置
        self._partial = ""      # 尚未遇到换行的半行
        from PySide6.QtCore import QTimer as _QTimer
        self._timer = _QTimer(self)
        self._timer.setInterval(500)     # 0.5 秒轮询，采样进度跟得更紧
        self._timer.timeout.connect(self._on_timer)
        self._timer.start(500)

        self._load_log()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        try:
            from core import branding

            branding.apply_titlebar(self, self.cfg)
        except Exception:  # noqa: BLE001
            pass

    def _toggle_pin(self, checked: bool) -> None:
        """置顶开关：WindowStaysOnTopHint 需要重新 show 才能生效/撤销。"""
        self.setWindowFlag(Qt.WindowStaysOnTopHint, bool(checked))
        self.btn_pin.setText("取消置顶" if checked else "置顶")
        self.show()

    # ---------- 进度解析 ----------
    def _update_bars(self, lines: list[str]) -> None:
        """从最新日志行提取下载/生成进度（取每种类型最后一帧）。

        tqdm 用 \r 回车覆盖刷新，日志里多帧可能挤在同一行，先按 \r 拆帧。
        """
        dl: dict | None = None
        gen: dict | None = None
        for raw in lines:
            for ln in str(raw).split("\r"):
                info = parse_progress_line(ln)
                if info is None:
                    continue
                if info["kind"] == "download":
                    dl = info
                else:
                    gen = info
        for bar, val, info, active_flag in (
            (self.dl_bar, self.dl_val, dl, "_dl_active"),
            (self.gen_bar, self.gen_val, gen, "_gen_active"),
        ):
            if info is None:
                setattr(self, active_flag, False)
                bar.setValue(0)
                val.setText("")
            else:
                setattr(self, active_flag, True)
                bar.setValue(info["pct"])
                label = info["label"]
                if info["pct"] >= 100:
                    label += "  · 已完成"
                val.setText(label)
        self._bars_widget.setVisible(dl is not None or gen is not None)

    def _on_timer(self) -> None:
        """定时增量跟进：读取新追加的日志行，实时刷新正文与进度条。"""
        if not self.isVisible():
            return
        # ComfyUI 重新启动会换新日志文件 → 整份重读
        proc_path = getattr(getattr(self.parent(), "proc", None), "log_path", None)
        cur = str(proc_path) if proc_path else ""
        if cur and cur != self._path:
            self._load_log()
            return
        if not self._path:
            return
        try:
            size = os.path.getsize(self._path)
        except OSError:
            return
        if size < self._offset:      # 文件被截断/重建
            self._load_log()
            return
        if size == self._offset:     # 没有新内容
            return
        try:
            with open(self._path, "rb") as f:
                f.seek(self._offset)
                chunk = f.read()
                self._offset = f.tell()
        except OSError:
            return
        if not chunk:
            return
        text = self._partial + chunk.decode("utf-8", errors="replace")
        parts = text.split("\n")
        self._partial = parts.pop()   # 末尾半行留到下次
        new_lines = [_clean_line(p) for p in parts]
        if not new_lines:
            return
        limit = self._lines_limit(self.cfg)
        self._lines = _collapse_progress((self._lines + new_lines)[-limit:])
        self._refresh_view()

    # ---------- 行数上限 ----------
    @staticmethod
    def _lines_limit(cfg: dict) -> int:
        lv_cfg = (cfg.get("defaults", {}) or {}).get("log_viewer")
        if not isinstance(lv_cfg, dict):
            return 200
        try:
            return max(20, min(2000, int(lv_cfg.get("lines", 200))))
        except (TypeError, ValueError):
            return 200

    # ---------- 后台读取 ----------
    def _worker(self) -> dict:
        log_dir = self._dir
        limit = self._lines_limit(self.cfg)
        proc_path = getattr(getattr(self.parent(), "proc", None), "log_path", None)
        path = Path(str(proc_path)) if proc_path else None
        if path is None or not path.is_file():
            try:
                cands = sorted(
                    (p for p in log_dir.glob("comfy_*.log") if p.is_file()),
                    key=lambda p: p.stat().st_mtime, reverse=True,
                )
                path = cands[0] if cands else None
            except OSError:
                path = None
        lines: list[str] = []
        err = ""
        if path is None:
            err = "尚未生成运行日志：启动一次 ComfyUI 后即可在这里查看，日志目录为 " + str(log_dir)
        else:
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    lines = _collapse_progress([_clean_line(ln) for ln in deque(f, maxlen=limit)])
            except OSError as e:
                err = f"日志读取失败：{e}"
        return {"path": str(path) if path else "", "dir": str(log_dir), "lines": lines, "error": err}

    def _after_load(self, res) -> None:
        data = res if isinstance(res, dict) else {}
        self._lines = [str(x) for x in (data.get("lines") or [])]
        self._path = str(data.get("path") or "")
        # 记录已读位置，后续定时器只读新增部分
        self._partial = ""
        try:
            self._offset = os.path.getsize(self._path) if self._path else 0
        except OSError:
            self._offset = 0
        self._render(str(data.get("error") or ""))
        self._update_bars(self._lines)
        sb = self.view.verticalScrollBar()
        sb.setValue(sb.maximum())   # 首次加载滚到最新

    def _load_log(self) -> None:
        self.status.setText("正在读取日志…")
        self._bg.run(self._worker, self._after_load, lambda e: self._after_load({"error": f"日志读取失败：{e}"}))

    # ---------- 显示 ----------
    def _shown_lines(self) -> list[str]:
        kw = self.filter_edit.text().strip().lower()
        if not kw:
            return self._lines
        return [ln for ln in self._lines if kw in ln.lower()]

    def _render(self, err: str = "") -> None:
        shown = self._shown_lines()
        self.view.setPlainText("\n".join(shown))
        if err:
            self.status.setText(err)
        elif not self._lines:
            self.status.setText("日志为空，或尚未启动过 ComfyUI。")
        else:
            kw = self.filter_edit.text().strip()
            suffix = f"（关键字：{kw}）" if kw else ""
            self.status.setText(
                f"共读取 {len(self._lines)} 行，显示 {len(shown)} 行{suffix}　来源：{self._path or self._dir}"
            )

    def _refresh_view(self) -> None:
        """增量刷新正文：原本停在底部则继续跟随最新，否则保留当前阅读位置。"""
        sb = self.view.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        keep = sb.value()
        shown = self._shown_lines()
        self.view.setPlainText("\n".join(shown))
        sb.setValue(sb.maximum() if at_bottom else min(keep, sb.maximum()))
        kw = self.filter_edit.text().strip()
        suffix = f"（关键字：{kw}）" if kw else ""
        self.status.setText(
            f"共读取 {len(self._lines)} 行，显示 {len(shown)} 行{suffix}　来源：{self._path or self._dir}"
        )
        self._update_bars(self._lines)

    # ---------- 操作 ----------
    def _copy_log(self) -> None:
        text = "\n".join(self._shown_lines())
        if not text:
            self.status.setText("日志为空，没有可复制的内容")
            return
        QApplication.clipboard().setText(text)
        self.status.setText("已复制当前显示的日志内容")

    def _open_log_dir(self) -> None:
        if not self._dir.is_dir():
            QMessageBox.information(self, "提示", "日志目录还不存在，启动一次 ComfyUI 后会自动生成。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._dir)))

    def _send_to_agent(self) -> None:
        """把日志里的报错送进 WorkBuddy 的新任务输入框。"""
        prompt = build_agent_prompt(self.cfg, self._lines, self._path)
        if not prompt:
            QMessageBox.information(
                self, "没有发现报错",
                "当前日志里没找到 Traceback、[ERROR] 或异常信息，无需检查；\n"
                "如要人工排查，可点「复制」把日志贴给 AI。",
            )
            return
        if open_workbuddy(prompt):
            self.status.setText("已打开 WorkBuddy 并填入报错内容，按回车发送即可让 AI 排查")
        else:
            QApplication.clipboard().setText(prompt)
            QMessageBox.warning(
                self, "未找到 WorkBuddy",
                "没能启动 WorkBuddy（未检测到 workbuddy:// 协议或程序）。\n"
                "报错内容已复制到剪贴板，可手动粘贴给 AI。",
            )
