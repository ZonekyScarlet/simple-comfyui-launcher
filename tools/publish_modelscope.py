"""独立魔搭自动发布脚本（不打包进启动器 exe）。

将 dist/ComfyUILauncher-<version>.exe 与 dist/update.json 通过 Git LFS 推送到
魔搭仓库，并把本地 dist/update.json 的主链切到魔搭直链、GitHub Release 作为备链。

用法：
    set MODELSCOPE_API_TOKEN=xxx
    python tools/publish_modelscope.py
    python tools/publish_modelscope.py --dry-run    # 只预览 update.json，不推送

令牌只从环境变量（Windows 兜底读 HKCU\\Environment）读取，经临时 GIT_ASKPASS
批处理脚本传给 git，用完即删；不写入 .git/config，不打印令牌内容。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import version as version_mod

MS_HOST = "https://www.modelscope.cn"
MS_USER = "Zoneky"
DEFAULT_REPO = "Zoneky/simple-comfyui-launcher"
GITHUB_REPO = "ZonekyScarlet/simple-comfyui-launcher"
WORK_DIR = ROOT / ".ms-repo"
DIST_DIR = ROOT / "dist"
TOKEN_ENV = "MODELSCOPE_API_TOKEN"
ASKPASS_SECRET_ENV = "MS_ASKPASS_SECRET"


def _load_token() -> str:
    """优先读进程环境，Windows 下兜底读当前用户环境变量（未广播时进程环境可能没有）。"""
    token = os.environ.get(TOKEN_ENV, "").strip()
    if token:
        return token
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value, _ = winreg.QueryValueEx(key, TOKEN_ENV)
            return str(value).strip()
        except OSError:
            return ""
    return ""


def _write_askpass(tmp_dir: str) -> Path:
    """生成临时 askpass 批处理：用户名固定，密码从子进程环境变量读取，不落盘。"""
    path = Path(tmp_dir) / "askpass.bat"
    script = (
        "@echo off\r\n"
        "setlocal enabledelayedexpansion\r\n"
        'echo %~1 | findstr /i "username" >nul\r\n'
        "if %errorlevel%==0 (\r\n"
        "  echo oauth2\r\n"
        ") else (\r\n"
        f"  echo !{ASKPASS_SECRET_ENV}!\r\n"
        ")\r\n"
    )
    path.write_bytes(script.encode("ascii"))
    return path


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    full_env = os.environ.copy()
    full_env["GIT_LFS_SKIP_SMUDGE"] = "1"
    full_env["GIT_TERMINAL_PROMPT"] = "0"
    if env:
        full_env.update(env)
    res = subprocess.run(
        ["git", "-c", "credential.helper=", *args],
        cwd=str(cwd),
        env=full_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise RuntimeError(f"git {' '.join(args)} 失败：{detail}")
    return res


def _git_author() -> tuple[str, str]:
    name = _git(ROOT, "config", "--get", "user.name", check=False).stdout.strip() or MS_USER
    email = _git(ROOT, "config", "--get", "user.email", check=False).stdout.strip() or f"{MS_USER}@users.noreply.modelscope.cn"
    return name, email


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_existing_update() -> dict[str, object]:
    path = DIST_DIR / "update.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _build_update(ver: str, repo: str, exe_name: str, sha256: str, notes: str, published_at: str) -> dict[str, object]:
    return {
        "version": ver,
        "min_supported": "0.1.0",
        "url": f"{MS_HOST}/models/{repo}/resolve/master/{exe_name}",
        "mirrors": [f"https://github.com/{GITHUB_REPO}/releases/download/v{ver}/{exe_name}"],
        "sha256": sha256,
        "notes": notes,
        "published_at": published_at,
        "force": False,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="通过 Git LFS 将启动器 exe 与 update.json 发布到魔搭仓库")
    ap.add_argument("--version", default="", help="版本号，默认读取 version.__version__")
    ap.add_argument("--repo", default=DEFAULT_REPO, help=f"魔搭仓库，默认 {DEFAULT_REPO}")
    ap.add_argument("--exe", default="", help="exe 路径，默认 dist/ComfyUILauncher-<version>.exe")
    ap.add_argument("--notes", default=None, help="更新说明，默认沿用 dist/update.json 的 notes")
    ap.add_argument("--dry-run", action="store_true", help="只预览 update.json 并检查文件与 SHA256，不推送")
    args = ap.parse_args()

    ver = (args.version or str(version_mod.__version__)).strip()
    exe_path = Path(args.exe) if args.exe else DIST_DIR / f"ComfyUILauncher-{ver}.exe"
    if not exe_path.is_absolute():
        exe_path = ROOT / exe_path
    if not exe_path.is_file():
        print(f"[FAIL] 找不到 exe：{exe_path}")
        return 1

    sha256 = _sha256(exe_path)
    size = exe_path.stat().st_size
    exe_name = exe_path.name

    existing = _load_existing_update()
    notes = args.notes if args.notes is not None else str(existing.get("notes", "") or "")
    published_at = str(existing.get("published_at") or date.today().isoformat())
    update = _build_update(ver, args.repo, exe_name, sha256, notes, published_at)
    update_text = json.dumps(update, ensure_ascii=False, indent=2) + "\n"

    print(f"版本：{ver}")
    print(f"文件：{exe_path}（{size} 字节）")
    print(f"SHA256：{sha256}")
    if args.dry_run:
        print(update_text)
        print("[OK] --dry-run 模式，未写入 dist/update.json，未推送")
        return 0

    token = _load_token()
    if not token:
        print(f"[FAIL] 未找到 {TOKEN_ENV}（进程环境与当前用户环境变量均未设置）")
        return 1

    update_path = DIST_DIR / "update.json"
    update_path.write_bytes(update_text.encode("utf-8"))

    tmp_dir = tempfile.mkdtemp(prefix="ms-askpass-")
    try:
        askpass = _write_askpass(tmp_dir)
        auth_env = {"GIT_ASKPASS": str(askpass), ASKPASS_SECRET_ENV: token}

        if (WORK_DIR / ".git").is_dir():
            _git(WORK_DIR, "fetch", "origin", env=auth_env)
            _git(WORK_DIR, "reset", "--hard", "origin/master", env=auth_env)
        else:
            if WORK_DIR.exists():
                shutil.rmtree(WORK_DIR)
            _git(ROOT, "clone", f"{MS_HOST}/{args.repo}.git", str(WORK_DIR), env=auth_env)

        _git(WORK_DIR, "lfs", "install", "--local", env=auth_env)
        _git(WORK_DIR, "lfs", "track", "*.exe", env=auth_env)
        shutil.copy2(exe_path, WORK_DIR / exe_name)
        shutil.copy2(update_path, WORK_DIR / "update.json")
        _git(WORK_DIR, "add", ".gitattributes", exe_name, "update.json", env=auth_env)

        staged = _git(WORK_DIR, "diff", "--cached", "--quiet", env=auth_env, check=False).returncode != 0
        if staged:
            author_name, author_email = _git_author()
            _git(
                WORK_DIR,
                "-c", f"user.name={author_name}",
                "-c", f"user.email={author_email}",
                "commit", "-m", f"release: v{ver}",
                env=auth_env,
            )
            _git(WORK_DIR, "push", "origin", "master", env=auth_env)
        else:
            print("[OK] 暂存区无改动，跳过 commit 与 push")
    except RuntimeError as e:
        print(f"[FAIL] {e}")
        return 1
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    print("[OK] 发布成功")
    print(f"版本：{ver}")
    print(f"魔搭 exe 直链：{update['url']}")
    print(f"魔搭 update.json 直链：{MS_HOST}/models/{args.repo}/resolve/master/update.json")
    print(f"SHA256：{sha256}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
