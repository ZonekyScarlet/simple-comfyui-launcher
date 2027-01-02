"""全自动更新日志记录：把环境同步、内核 / 前端 / PyTorch / 插件变更写入整合包更新日志目录。

约定：
- 日志目录：{comfyui_root}/更新日志，跟随配置动态解析；路径无效时静默跳过；
- 单次日志命名：YYYYMMDD_HHMMSS.txt（同秒冲突时递增秒数），UTF-8 无 BOM；
- 保留最近 10 份单次日志，更早的合并进 总更新日志.txt 后删除原文件；
- 总更新日志.txt 最多保留最近 50 条记录，超出后自动清理最早的记录；
- 所有公开函数均吞掉异常，日志失败绝不影响主业务流程。
"""
from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta
from pathlib import Path

from core import gitops

MAX_SINGLE_LOGS = 10
MAX_TOTAL_ENTRIES = 50
_LAST_LOG: datetime | None = None
_LOCK = threading.Lock()
TOTAL_LOG_NAME = "总更新日志.txt"
_HEADER = (
    "# ComfyUI 总更新日志（合并）\n\n"
    "> 本文件由单次更新日志合并而来。规则：保留最近 10 次单次日志，"
    "更早的合并进本文件后删除原文件；总更新日志最多保留最近 50 条记录，"
    "超出后自动清理最早的记录。\n"
)
_NAME_RE = re.compile(r"^\d{8}_\d{6}\.txt$")
_ENTRY_RE = re.compile(r"(?m)^## \d{4}-\d{2}-\d{2}(?:[^\n]*)$")


def _log_dir(cfg: dict) -> Path | None:
    """从 cfg 动态读取整合包根目录并返回更新日志目录；无效时返回 None。"""
    try:
        d = (cfg or {}).get("defaults") or {}
        root_s = str(d.get("comfyui_root") or "").strip()
        if not root_s:
            return None
        root = Path(root_s)
        if not root.is_dir():
            return None
        return root / "更新日志"
    except Exception:  # noqa: BLE001
        return None


def _root_text(cfg: dict) -> str:
    try:
        return str(((cfg or {}).get("defaults") or {}).get("comfyui_root") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def _unique_name(log_dir: Path) -> str:
    """生成不与现有文件冲突的 YYYYMMDD_HHMMSS.txt 文件名（同秒冲突时递增秒数）。"""
    global _LAST_LOG
    base = datetime.now().replace(microsecond=0)
    if _LAST_LOG is not None and base <= _LAST_LOG:
        base = _LAST_LOG + timedelta(seconds=1)
    for _ in range(86400):
        name = base.strftime("%Y%m%d_%H%M%S") + ".txt"
        if not (log_dir / name).exists():
            _LAST_LOG = base
            return name
        base += timedelta(seconds=1)
    return base.strftime("%Y%m%d_%H%M%S") + ".txt"


def _strip_tail(s: str) -> str:
    """去掉末尾多余空行与末尾单独的 --- 分隔线。"""
    lines = s.rstrip().split("\n")
    while lines and (not lines[-1].strip() or lines[-1].strip() == "---"):
        lines.pop()
    return "\n".join(lines)


def _trim_total_log(text: str, max_entries: int = MAX_TOTAL_ENTRIES) -> str:
    """总更新日志仅保留最新 max_entries 条顶层条目，超出时返回裁剪后的文本。"""
    try:
        matches = list(_ENTRY_RE.finditer(text))
        if len(matches) <= max_entries:
            return text
        if max_entries <= 0:
            max_entries = 0
        header = _strip_tail(text[: matches[0].start()])
        entries: list[str] = []
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            entries.append(_strip_tail(text[m.start():end]))
        kept = entries[-max_entries:] if max_entries > 0 else []
        parts = ([header] if header else []) + kept
        if not parts:
            return text
        return "\n\n---\n\n".join(parts) + "\n"
    except Exception:  # noqa: BLE001
        return text


def _rotate(log_dir: Path) -> bool:
    """单次日志超过 MAX_SINGLE_LOGS 时，把最旧的合并进总日志并删除；返回是否写入了总日志。"""
    files: list[Path] = []
    for p in log_dir.iterdir():
        try:
            if p.is_file() and _NAME_RE.match(p.name):
                files.append(p)
        except OSError:
            continue
    files.sort(key=lambda p: p.name)
    if len(files) <= MAX_SINGLE_LOGS:
        return False
    overflow = files[: len(files) - MAX_SINGLE_LOGS]
    today = datetime.now().strftime("%Y-%m-%d")
    total = log_dir / TOTAL_LOG_NAME
    blocks: list[str] = []
    merged_files: list[Path] = []
    for p in overflow:
        try:
            old_text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            continue
        name = p.name
        day = f"{name[0:4]}-{name[4:6]}-{name[6:8]}"
        blocks.append(f"\n---\n\n## {day}（合并自 {name}，{today} 并入）\n\n{old_text.strip()}\n")
        merged_files.append(p)
    if not blocks:
        return False
    try:
        if total.exists():
            base_text = total.read_text(encoding="utf-8", errors="replace")
        else:
            base_text = _HEADER
        new_text = _trim_total_log(base_text + "".join(blocks), MAX_TOTAL_ENTRIES)
        _write_text(total, new_text)
        written = total.read_text(encoding="utf-8", errors="replace")
        if written != new_text:
            return False
    except Exception:  # noqa: BLE001
        return False
    for p in merged_files:
        try:
            p.unlink()
        except Exception:  # noqa: BLE001
            continue
    return True


def write_entry(cfg: dict, content: str) -> Path | None:
    """统一写入口：新建单次日志并执行轮转合并；任何失败返回 None，不抛异常。"""
    try:
        log_dir = _log_dir(cfg)
        if log_dir is None:
            return None
        body = str(content or "").strip()
        if not body:
            return None
        log_dir.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            target = log_dir / _unique_name(log_dir)
            _write_text(target, body + "\n")
            wrote_total = False
            try:
                wrote_total = _rotate(log_dir)
            except Exception:  # noqa: BLE001
                pass
            if not wrote_total:
                try:
                    total = log_dir / TOTAL_LOG_NAME
                    if total.exists():
                        old_text = total.read_text(encoding="utf-8", errors="replace")
                        trimmed = _trim_total_log(old_text, MAX_TOTAL_ENTRIES)
                        if trimmed != old_text:
                            _write_text(total, trimmed)
                except Exception:  # noqa: BLE001
                    pass
        return target
    except Exception:  # noqa: BLE001
        return None


def _short_commit(h: str) -> str:
    s = str(h or "").strip()
    return s[:7] if s else ""


def _fmt_commit(full: str, short: str = "") -> str:
    full_s = str(full or "").strip()
    short_s = str(short or "").strip() or _short_commit(full_s)
    if full_s and short_s:
        return f"`{full_s}`（{short_s}）"
    if full_s:
        return f"`{full_s}`"
    if short_s:
        return f"`{short_s}`"
    return "未知"


def _path_git_info(dest: Path, git_exe: str = "") -> dict:
    """读取插件目录的当前提交信息；读不到时各字段留空，不抛异常。"""
    info = {"hash": "", "short": "", "date": "", "branch": ""}
    try:
        p = Path(dest)
        exe = str(git_exe or "").strip() or None
        head = gitops.head_detail(p, git_exe=exe) or {}
        info["hash"] = str(head.get("hash") or "")
        info["short"] = str(head.get("short") or "")
        info["date"] = str(head.get("date") or "")
        branch = gitops.current_branch(p, git_exe=exe)
        info["branch"] = "" if branch in ("", "HEAD") else branch
    except Exception:  # noqa: BLE001
        pass
    return info


def record_env_sync(cfg: dict, target: dict, diff: dict, result: dict) -> Path | None:
    """记录课程环境同步结果。仅在有实际成功变更时写入。"""
    try:
        if not isinstance(target, dict) or not isinstance(diff, dict) or not isinstance(result, dict):
            return None
        applied = [str(x) for x in (result.get("applied") or []) if str(x)]
        core_ok = result.get("core") == "ok"
        frontend_res = str(result.get("frontend") or "noop")
        torch_res = str(result.get("torch") or "noop")
        accel_applied = [str(x) for x in (result.get("accel_applied") or []) if str(x)]
        packages_applied = [str(x) for x in (result.get("packages_applied") or []) if str(x)]
        if (not applied and not core_ok and frontend_res != "ok" and torch_res != "ok"
                and not accel_applied and not packages_applied):
            return None
        now = datetime.now()
        date_s = now.strftime("%Y-%m-%d")
        time_s = now.strftime("%Y-%m-%d %H:%M:%S")
        lines = [
            f"# ComfyUI 课程环境同步记录（{date_s}）",
            "",
            f"- 记录时间：{time_s}",
            f"- 整合包路径：{_root_text(cfg) or '未知'}",
            f"- 快照编号：{target.get('snapshot_id') or '未知'}",
            f"- 快照时间：{target.get('created_at') or '未知'}",
        ]
        core_diff = diff.get("core") or {}
        if core_ok or core_diff.get("needed"):
            old_c = _fmt_commit(str(core_diff.get("current_commit") or ""), str(core_diff.get("current_short") or ""))
            new_c = _fmt_commit(str(core_diff.get("target_commit") or ""), str(core_diff.get("target_short") or ""))
            status = "已切换" if core_ok else ("切换失败" if core_diff.get("needed") else "无需切换")
            lines += [
                "",
                "## 内核版本",
                "",
                f"- 状态：{status}",
                f"- 内核提交：{old_c} -> {new_c}",
            ]

        fe_diff = diff.get("frontend") or {}
        if frontend_res != "noop" or fe_diff.get("needed"):
            status = {"ok": "已切换", "failed": "切换失败"}.get(frontend_res, "无需切换")
            lines += [
                "",
                "## 前端版本",
                "",
                f"- 状态：{status}",
                f"- comfyui-frontend-package：{fe_diff.get('current') or '未安装'} -> {fe_diff.get('target') or '未知'}",
            ]

        torch_diff = diff.get("torch") or {}
        if torch_res != "noop" or torch_diff.get("needed"):
            status = {"ok": "已安装", "failed": "安装失败"}.get(torch_res, "无需安装")
            lines += [
                "",
                "## PyTorch 环境",
                "",
                f"- 状态：{status}",
                f"- Torch：{torch_diff.get('current') or '未检测'} -> {torch_diff.get('target') or '未知'}",
            ]
            if torch_diff.get("cuda"):
                lines.append(f"- CUDA：{torch_diff.get('cuda')}")
            if torch_diff.get("torchvision"):
                lines.append(f"- torchvision：{torch_diff.get('torchvision')}")
            if torch_diff.get("torchaudio"):
                lines.append(f"- torchaudio：{torch_diff.get('torchaudio')}")

        if accel_applied:
            accel_diff = {str(a.get("name")): a for a in (diff.get("accel") or [])
                          if isinstance(a, dict) and a.get("name")}
            lines += ["", "## 加速组件", ""]
            for name in accel_applied:
                a = accel_diff.get(name) or {}
                state = "启用" if a.get("enabled") else "禁用"
                lines.append(
                    f"- {name}：{a.get('current') or '未安装'} -> {a.get('target') or '未知'}（{state}）"
                )

        if packages_applied:
            pkg_diff = {str(p.get("name")): p for p in (diff.get("packages") or [])
                        if isinstance(p, dict) and p.get("name")}
            lines += ["", "## 核心依赖包", ""]
            for name in packages_applied:
                p = pkg_diff.get(name) or {}
                lines.append(f"- {name}：{p.get('current') or '未安装'} -> {p.get('target') or '未知'}")

        actions = {}
        for a in diff.get("plugins") or []:
            if isinstance(a, dict) and a.get("name"):
                actions[str(a.get("name"))] = a
        installs: list[dict] = []
        updates: list[dict] = []
        toggles: list[dict] = []
        others: list[str] = []
        for name in applied:
            a = actions.get(name) or {}
            act = str(a.get("action") or "")
            if act == "install":
                installs.append(a)
            elif act == "update":
                updates.append(a)
            elif act == "toggle":
                toggles.append(a)
            else:
                others.append(name)

        if installs:
            lines += ["", "## 已安装插件", ""]
            for a in installs:
                lines += [
                    f"- {a.get('name')}",
                    f"  - 目标版本：{_fmt_commit(str(a.get('commit') or ''), str(a.get('short') or ''))}",
                    f"  - 仓库地址：{a.get('url') or '未知'}",
                ]
        if updates:
            lines += ["", "## 已对齐插件", ""]
            for a in updates:
                old_c = str(a.get("current_commit") or "") or "未知"
                new_c = _fmt_commit(str(a.get("commit") or ""), str(a.get("short") or ""))
                lines += [
                    f"- {a.get('name')}",
                    f"  - 版本变更：`{old_c}` -> {new_c}",
                    f"  - 仓库地址：{a.get('url') or '未知'}",
                ]
        if toggles:
            lines += ["", "## 已启停插件", ""]
            for a in toggles:
                state = "禁用" if a.get("target_disabled") else "启用"
                lines += [
                    f"- {a.get('name')}：{state}",
                    f"  - 仓库地址：{a.get('url') or '未知'}",
                ]
        if others:
            lines += ["", "## 其他已应用插件", ""]
            for name in others:
                lines.append(f"- {name}")

        skipped = [str(x) for x in (result.get("skipped") or []) if str(x)]
        failed = result.get("failed") or []
        if skipped or failed:
            lines += ["", "## 跳过与失败", ""]
            if skipped:
                lines.append(f"- 跳过（仓库地址冲突等）：{'、'.join(skipped)}")
            for f in failed:
                if isinstance(f, dict):
                    nm = str(f.get("name") or "")
                    reason = str(f.get("reason") or "操作失败")
                    lines.append(f"- 失败：{nm}（{reason}）")
                elif str(f):
                    lines.append(f"- 失败：{f}")
        return write_entry(cfg, "\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001
        return None


def record_core_change(cfg: dict, action: str, before: dict, after: dict,
                       target_ref: str = "") -> Path | None:
    """记录 ComfyUI 内核（主程序）切换 / 更新；版本未变化时不写。"""
    try:
        b = before if isinstance(before, dict) else {}
        a = after if isinstance(after, dict) else {}
        b_hash = str(b.get("hash") or "").strip()
        a_hash = str(a.get("hash") or "").strip()
        if b_hash == a_hash:
            return None
        now = datetime.now()
        date_s = now.strftime("%Y-%m-%d")
        time_s = now.strftime("%Y-%m-%d %H:%M:%S")
        root = _root_text(cfg)
        comfy_dir = str(Path(root) / "ComfyUI") if root else "未知"
        lines = [
            "# ComfyUI 内核（主程序）更新记录",
            "",
            f"- 记录日期：{date_s}",
            f"- 记录时间：{time_s}",
            f"- 操作方式：{str(action or '').strip() or '更新内核'}",
        ]
        if str(target_ref or "").strip():
            lines.append(f"- 目标版本 / 分支：{str(target_ref).strip()}")
        lines += [
            f"- ComfyUI 目录：{comfy_dir}",
            "",
            "## 旧版本",
            "",
            f"- commit：{_fmt_commit(b_hash, str(b.get('short') or ''))}",
            f"- tag：{b.get('tag') or '无'}",
            f"- 提交说明：{b.get('subject') or '无'}",
            "",
            "## 新版本",
            "",
            f"- commit：{_fmt_commit(a_hash, str(a.get('short') or ''))}",
            f"- tag：{a.get('tag') or '无'}",
            f"- 分支：{a.get('branch') or '无'}",
            f"- 提交说明：{a.get('subject') or '无'}",
        ]
        return write_entry(cfg, "\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001
        return None


def record_frontend_change(cfg: dict, old_ver: str, new_ver: str) -> Path | None:
    """记录 comfyui-frontend-package 版本切换；新旧版本相同或目标为空时不写。"""
    try:
        new_s = str(new_ver or "").strip()
        old_s = str(old_ver or "").strip()
        if not new_s or old_s == new_s:
            return None
        now = datetime.now()
        lines = [
            "# ComfyUI 前端版本切换记录",
            "",
            f"- 记录时间：{now.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- 整合包路径：{_root_text(cfg) or '未知'}",
            "",
            "## comfyui-frontend-package",
            "",
            f"- 变更前版本：{old_s or '未知'}",
            f"- 变更后版本：{new_s}",
        ]
        return write_entry(cfg, "\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001
        return None


def record_torch_change(cfg: dict, old_desc: str, target_desc: str) -> Path | None:
    """记录 PyTorch 环境安装 / 修复。"""
    try:
        now = datetime.now()
        lines = [
            "# ComfyUI PyTorch 环境更新记录",
            "",
            f"- 记录时间：{now.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- 整合包路径：{_root_text(cfg) or '未知'}",
            f"- 变更前环境：{str(old_desc or '').strip() or '未知'}",
            f"- 目标环境：{str(target_desc or '').strip() or '未知'}",
        ]
        return write_entry(cfg, "\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001
        return None


def record_accel_change(cfg: dict, action: str, names: list[str]) -> Path | None:
    """记录加速组件的安装 / 卸载明细；names 为空时不写。"""
    try:
        items = [str(n).strip() for n in (names or []) if str(n or "").strip()]
        if not items:
            return None
        now = datetime.now()
        act = str(action or "").strip() or "变更加速组件"
        lines = [
            f"# ComfyUI {act}记录（{now.strftime('%Y-%m-%d')}）",
            "",
            f"- 记录时间：{now.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- 整合包路径：{_root_text(cfg) or '未知'}",
            f"- 操作类型：{act}",
            f"- 组件数量：{len(items)}",
            "",
            "## 组件列表",
            "",
        ]
        for n in items:
            lines.append(f"- {n}")
        return write_entry(cfg, "\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001
        return None


def record_plugin_install(cfg: dict, name: str, url: str, dest: Path,
                          git_exe: str = "") -> Path | None:
    """记录插件安装；自动读取安装后的 commit / 日期 / 分支。"""
    try:
        info = _path_git_info(dest, git_exe)
        now = datetime.now()
        date_s = now.strftime("%Y-%m-%d")
        lines = [
            f"# ComfyUI 插件安装记录（{date_s}）",
            "",
            f"- 记录时间：{now.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- 整合包路径：{_root_text(cfg) or '未知'}",
            f"- 插件名称：{name}",
            f"- 仓库地址：{url or '未知'}",
            f"- 安装版本 commit：{_fmt_commit(info.get('hash', ''), info.get('short', ''))}",
            f"- 提交时间：{info.get('date') or '未知'}",
            f"- 分支：{info.get('branch') or '未知'}",
            f"- 本地路径：{dest}",
        ]
        return write_entry(cfg, "\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001
        return None


def record_plugin_updates(cfg: dict, updated_items: list[dict]) -> Path | None:
    """记录插件更新；updated_items 为空时不写。"""
    try:
        items = [it for it in (updated_items or []) if isinstance(it, dict) and it.get("name")]
        if not items:
            return None
        now = datetime.now()
        date_s = now.strftime("%Y-%m-%d")
        lines = [
            f"# ComfyUI 插件更新记录（{date_s}）",
            "",
            f"- 记录时间：{now.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- 整合包路径：{_root_text(cfg) or '未知'}",
            f"- 更新插件数量：{len(items)}",
        ]
        for i, it in enumerate(items, 1):
            before = str(it.get("before_short") or "").strip() or "未知"
            after = str(it.get("after_short") or "").strip() or "未知"
            lines += [
                "",
                f"## {i}. {it.get('name')}",
                "",
                f"- 仓库地址：{it.get('url') or '未知'}",
                f"- 版本变更：`{before}` -> `{after}`",
                f"- 分支：{it.get('branch') or '未知'}",
                f"- 最新提交时间：{it.get('after_date') or '未知'}",
                f"- 最新提交说明：{it.get('after_subject') or '无'}",
            ]
        return write_entry(cfg, "\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001
        return None


def record_plugin_rollback(cfg: dict, name: str, url: str, before_short: str,
                           after_short: str, path: str = "") -> Path | None:
    """记录插件版本回退。"""
    try:
        now = datetime.now()
        date_s = now.strftime("%Y-%m-%d")
        lines = [
            f"# ComfyUI 插件版本回退记录（{date_s}）",
            "",
            f"- 记录时间：{now.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- 整合包路径：{_root_text(cfg) or '未知'}",
            f"- 插件名称：{name}",
            f"- 仓库地址：{url or '未知'}",
            f"- 版本回退：`{str(before_short or '').strip() or '未知'}` -> `{str(after_short or '').strip() or '未知'}`",
        ]
        if str(path or "").strip():
            lines.append(f"- 本地路径：{path}")
        return write_entry(cfg, "\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001
        return None


def record_plugin_uninstall(cfg: dict, removed_items: list[dict]) -> Path | None:
    """记录已永久删除的插件；removed_items 为空时不写。"""
    try:
        items = [it for it in (removed_items or []) if isinstance(it, dict) and it.get("name")]
        if not items:
            return None
        now = datetime.now()
        date_s = now.strftime("%Y-%m-%d")
        lines = [
            f"# ComfyUI 插件卸载记录（{date_s}）",
            "",
            f"- 记录时间：{now.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- 整合包路径：{_root_text(cfg) or '未知'}",
            f"- 卸载插件数量：{len(items)}",
            "",
            "以下插件目录已永久删除：",
        ]
        for i, it in enumerate(items, 1):
            lines += [
                "",
                f"## {i}. {it.get('name')}",
                "",
                f"- 仓库地址：{it.get('url') or '未知'}",
                f"- 卸载前版本：`{str(it.get('short') or '').strip() or '未知'}`",
                f"- 本地路径：{it.get('path') or '未知'}",
            ]
        return write_entry(cfg, "\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001
        return None
