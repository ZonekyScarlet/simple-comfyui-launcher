"""版本号（更新接口与构建信息共用）。"""

__version__ = "1.0.0"          # 更新比较用：只写数字版本，不要带后缀
__stage__ = ""                 # 开发阶段：Beta=测试版；空字符串 ""=正式版
__beta__ = ""                  # Beta 代号，与 git 标签 beta-0.16 对应；正式版留空 ""

APP_NAME = "ComfyUI启动器"


def display_version() -> str:
    """界面展示用版本号：Beta 期显示「0.1 Beta」，正式版只显示数字版本。

    同步 git 后按最新 beta-x.y 标签更新 __beta__ 字段即可，无需改动 __version__。
    """
    stage = str(__stage__ or "").strip()
    beta = str(__beta__ or "").strip()
    if stage and beta:
        return f"{beta} {stage}"
    return f"{__version__} {stage}" if stage else __version__
