# 简约 ComfyUI 启动器（simple-comfyui-launcher）

邢帅教育内部使用的 ComfyUI 启动器：单个 exe 双击即用，界面精简，面向不懂代码的同学；启动失败时自动生成诊断报告，由 AI / Agent 读取并修复。

## 状态

- 当前阶段：P0~P5 完成 + 环境同步（发布/同步内核与插件清单到 sync 分支）
- 版本：见 `version.py`（0.4.0）
- 文档：[`docs/CLI与诊断约定.md`](docs/CLI与诊断约定.md)、[`docs/环境同步说明.md`](docs/环境同步说明.md)、[`docs/发布说明.md`](docs/发布说明.md)
- 报错约定：失败时写 `<ComfyUI 根目录>/launcher_error.json`，成功即删
- 打包产物：`dist/ComfyUI启动器.exe`（单文件，约 48 MB）

## 快速开始（开发）

```bash
# 使用本机 Python 3.12 创建虚拟环境
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
```

- 默认整合包路径：`D:\ComfyUI-XS-3.0`
- Python：`D:\ComfyUI-XS-3.0\python\python.exe`
- 环境实测：torch 2.9.1+cu130 / RTX 4070 Ti SUPER 16G / sageattention 已装 / xformers 未装

## 目录结构

```
main.py                 # 入口（P1 起）
version.py              # 版本号
config.json             # 默认配置（品牌 / 路径 / 模块开关 / 更新源）
core/                   # 核心壳：app / plugin / config / process / runtime / diag / updater / branding / gitops / envsync / bg / ui
modules/                # 功能模块：launch / plugins / models / versions / skins / advanced / sync
assets/                 # logo.png、icon.ico
docs/                   # 诊断、同步与发布约定
```

## 更新源

- 主源：GitHub Releases `simple-comfyui-launcher`（公开仓库）
- 备源：gh-proxy 加速地址
- 启动器只认 manifest JSON：`version / min_supported / url / sha256 / notes / force`

## 打包（单 exe）

```bat
build.bat
:: 或
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean packaging\launcher.spec
.venv\Scripts\python.exe tools\hash_exe.py
```

- 产物：`dist\ComfyUI启动器.exe`（PyInstaller onefile、无控制台、图标与 Logo 内置）
- 打包后用 `ComfyUI启动器.exe start|status|stop` 走 CLI；直接双击走图形界面
- 发布新版本：打 tag → 上传 exe 与 `update.json` 到 GitHub Releases → 更新 manifest

## Git 约定

- 分支 `main`，一个功能一次中文提交，阶段完成打 tag（`v0.1.0`、`v1.0.0`）
- `dist/`、`build/`、`_launcher/`、`.workbuddy/` 不入库

## 品牌与镜像

- 品牌色 `#00b783`，渐变 `#5acbb1 → #3bba93`，深色主题
- PyPI 阿里云（备 清华）；HF 用 ModelScope 主 + hf-mirror 备；GitHub 走 gh-proxy.com
