# CLI 与后台诊断约定（P2）

_2026-12-22_

## 1. 启动器 CLI（A53）

源码运行：

```bat
.venv\Scripts\python.exe main.py start     启动 ComfyUI（后台守护进程，就绪后命令返回）
.venv\Scripts\python.exe main.py status    查看状态，输出 JSON；运行中退出码 0，否则 3
.venv\Scripts\python.exe main.py stop      停止由守护进程托管的 ComfyUI
```

- `start` 会拉起一个隐藏的 `main.py --daemon` 守护进程，由它启动 ComfyUI 并持有 Job Object，命令行立即得到 JSON 结果：`{"ok": true, "state": "running", "pid": ..., "port": 8188, "url": "http://127.0.0.1:8188"}`。
- `status` 同时检查 `state.json` 与端口连通性，Agent 可直接解析 JSON。
- `stop` 通过 `_launcher/stop.flag` 通知守护进程优雅停止，超时才 `taskkill` 兜底。
- 打包成 exe 后等价命令为：`ComfyUI启动器.exe start | status | stop`。

## 2. 运行期文件（都在 `<ComfyUI 根目录>/_launcher/`）

| 文件 | 说明 |
|---|---|
| `launcher_error.json`（在**根目录**，不在 `_launcher`） | 当前未处理的报错报告。启动失败时覆盖写入，**启动成功时自动删除** |
| `_launcher/error/<时间戳>.json` | 历史报错档案（含自动重启的每次尝试），成功后保留 |
| `_launcher/env.json` | 环境描述：root / python / git / ffmpeg 路径、env（PIP_INDEX_URL、HF_ENDPOINT）、port |
| `_launcher/env.cmd` | 隐藏兜底：双击进入带好环境的命令行（界面不暴露入口） |
| `_launcher/state.json` | `state / pid / port / url / error_hint / updated_at` |
| `_launcher/logs/comfy_*.log` | 后台采集的 ComfyUI 标准输出日志（界面不展示） |
| `_launcher/daemon.pid`、`stop.flag` | CLI 守护进程用，自动清理 |

## 3. 报错报告字段

```json
{
  "schema": 1,
  "time": "2026-12-22T19:23:34+08:00",
  "status": "pending",
  "stage": "runtime | preflight",
  "exit_code": 1,
  "error_type": "ModuleNotFoundError",
  "error_line": "ModuleNotFoundError: No module named 'sageattention'",
  "last_logs": ["...最后 80 行..."],
  "report_file": "_launcher/error/2026-12-22_192334.json",
  "env": {"torch": "2.9.1+cu130", "cuda": "13.0", "gpu": "RTX 4070 Ti SUPER", "port": 8188, "python": "...", "vram_mb": 16376},
  "cmd": "\"...python.exe\" -s ComfyUI/main.py --port 8188 --listen 127.0.0.1",
  "recent_changes": []
}
```

`error_type` 首批可识别：`ModuleNotFoundError`、`ImportError`、`CUDAOutOfMemory`、`PortInUse`、`CudaNotAvailable`、`FileNotFoundError`、`PermissionError`、`NetworkError`，其余归 `UnknownError`。

## 4. 自动重启（A03）

- `config.json` 的 `defaults.auto_restart`（默认 true）与 `defaults.auto_restart_max`（默认 3）。
- ComfyUI 非零退出（未点停止时）→ 写报告 → 自动重启；连续失败达到上限后停止，状态置 `error`，保留最后一份报告。
- 端口就绪即视为启动成功：删除根目录 `launcher_error.json`、`state.json` 置 `running`。

## 5. 启动前检测（A04）

`ComfyProcess.start()` 内置检查：`python` 是否存在、`ComfyUI/main.py` 是否存在、端口是否被占用。失败不弹栈，只写 `launcher_error.json`（`stage: "preflight"`），界面显示友好提示。

## 6. Agent 处理流程

1. 读 `<ComfyUI 根目录>/launcher_error.json`（不存在 = 当前无报错）；
2. 按 `error_type` / `last_logs` 判断并修复；需要动环境的操作先备份、说明、确认；
3. 修完写 `_launcher/error/<时间戳>.resolved.json`，把 `launcher_error.json` 的 `status` 改为 `handled`；
4. 环境路径统一读 `_launcher/env.json`，不要猜 Python / Git / FFmpeg 位置；
5. 自动化可用 `main.py start / status / stop` 控制启停。
