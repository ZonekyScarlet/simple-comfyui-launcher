"""版本号（更新接口与构建信息共用）。"""

__version__ = "0.5.0"          # 更新比较用：只写数字版本，不要带后缀
__stage__ = "Beta"             # 开发阶段：Beta=测试版；空字符串 ""=正式版

APP_NAME = "ComfyUI启动器"


def display_version() -> str:
    """界面展示用版本号：测试期显示「0.5.0 Beta」，正式版只显示「0.5.0」。"""
    stage = str(__stage__ or "").strip()
    return f"{__version__} {stage}" if stage else __version__
