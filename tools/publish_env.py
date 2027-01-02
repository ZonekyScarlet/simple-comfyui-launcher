"""独立发布环境快照脚本（不打包进启动器 exe）。

由维护者在终端执行，把当前 ComfyUI 内核提交与 git 插件清单发布到仓库的 sync 分支；
启动器内不提供上传入口，学生端只读快照。

用法：
    set GH_TOKEN=ghp_xxx
    python tools/publish_env.py

    python tools/publish_env.py --dry-run    # 只生成快照并打印摘要，不推送

令牌仅通过 GIT_CONFIG_COUNT 环境变量在进程内传给 git 子进程，不写入任何文件、
不改动 Windows 凭据管理器。未设置 GH_TOKEN 时沿用本机 Git 凭据（GCM）。
"""
from __future__ import annotations

import argparse
import base64
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import envsync
from core.config import load_config


def _apply_ephemeral_token(token: str) -> None:
    """通过 git 环境变量注入一次性认证，不落盘。"""
    raw = f"x-access-token:{token}".encode("ascii")
    header = "AUTHORIZATION: basic " + base64.b64encode(raw).decode("ascii")
    os.environ["GIT_CONFIG_COUNT"] = "1"
    os.environ["GIT_CONFIG_KEY_0"] = "http.extraheader"
    os.environ["GIT_CONFIG_VALUE_0"] = header


def main() -> int:
    ap = argparse.ArgumentParser(description="发布当前 ComfyUI 环境快照到 sync 分支")
    ap.add_argument("--dry-run", action="store_true", help="只生成快照并打印摘要，不推送")
    ap.add_argument("--token", default="", help="GitHub 令牌；建议改用 GH_TOKEN 环境变量以免进入命令行历史")
    args = ap.parse_args()

    token = args.token.strip() or os.environ.get("GH_TOKEN", "").strip() or os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        _apply_ephemeral_token(token)

    cfg = load_config()
    try:
        snap = envsync.snapshot_local(cfg)
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] 生成快照失败：{e}")
        return 1

    core = snap.get("core", {}) or {}
    cnt = snap.get("counts", {}) or {}
    fe = ((snap.get("frontend") or {}) if isinstance(snap.get("frontend"), dict) else {}).get("version") or "未检测"
    torch_info = snap.get("torch") if isinstance(snap.get("torch"), dict) else {}
    torch_ver = str(torch_info.get("torch") or "未检测")
    cuda = str(torch_info.get("cuda") or "")
    print(f"快照编号：{snap.get('snapshot_id', '')}")
    print(f"内核：{core.get('short', '—')}（{core.get('subject', '')}）· 分支 {core.get('branch', '—')}")
    print(f"插件：{cnt.get('plugins', len(snap.get('plugins', [])))} 个（禁用 {cnt.get('disabled', 0)} 个）")
    print(f"前端：{fe} · PyTorch：{torch_ver}" + (f"（CUDA {cuda}）" if cuda else ""))
    print(f"加速组件：{cnt.get('accel', len(snap.get('accel', [])))} 个 · "
          f"核心包：{cnt.get('packages', len(snap.get('packages', {})))} 个")

    if args.dry_run:
        print("[OK] --dry-run 模式，未推送")
        return 0

    res = envsync.publish(cfg, snap)
    if res.get("ok"):
        print(f"[OK] {res.get('message', '已发布')}")
        return 0
    print(f"[FAIL] {res.get('message', '发布失败')}")
    if res.get("detail"):
        print(res["detail"])
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
