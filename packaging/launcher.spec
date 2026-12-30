# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 单文件打包配置：dist/ComfyUI启动器.exe"""
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

hidden_imports = [
    "modules.mod_launch",
    "modules.mod_plugins",
    "modules.mod_versions",
    "modules.mod_skins",
    "modules.mod_advanced",
    "modules.mod_sync",
    "core.cli",
    "core.diag",
    "core.updater",
    "core.gitops",
    "modules.mod_library", "modules.mod_accel", "modules.mod_gallery",
    "core.snapshots", "core.healthcheck", "core.hardware", "core.wizard",
    "core.downloader", "core.hf_market", "core.workflow", "core.accel", "core.gallery_index",
]

# 排除用不到的 Qt 大模块，压体积
excludes = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuick3D", "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DInput", "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras", "PySide6.Qt3DAnimation",
    "PySide6.QtMultimediaWidgets", "PySide6.QtSpatialAudio",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtGraphs",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtSql",
    "PySide6.QtTest", "PySide6.QtDesigner", "PySide6.QtHelp",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtPositioning", "PySide6.QtLocation",
    "PySide6.QtSerialPort", "PySide6.QtSensors",
    "PySide6.QtWebSockets", "PySide6.QtWebChannel",
    "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets", "PySide6.QtPrintSupport",
    "PySide6.QtTextToSpeech", "PySide6.QtRemoteObjects",
    "PySide6.QtScxml", "PySide6.QtStateMachine", "PySide6.QtSvg", "PySide6.QtSvgWidgets",
    "PySide6.QtUiTools",
    "tkinter", "unittest", "pytest",
]

a = Analysis(
    [os.path.join(ROOT, "main.py")],
    pathex=[ROOT],
    binaries=[],
    datas=[
        (os.path.join(ROOT, "assets", "logo.png"), "assets"),
        (os.path.join(ROOT, "assets", "icon.ico"), "assets"),
        (os.path.join(ROOT, "config.json"), "."),
    ],
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# 启动画面脚本注入 set_progress 进度条 RPC（供 core/splash.py 驱动）
import PyInstaller.building.splash_templates as _splash_tpl

_orig_build_script = _splash_tpl.build_script

_PROGRESS_IPC = '''        # set_progress command
        if {[string match "set_progress*" $cmd]} {
            set first [expr {[string first "(" $cmd] + 1}]
            set last [expr {[string last ")" $cmd] - 1}]
            set_progress [string range $cmd $first $last]
        }
'''

_PROGRESS_PROCS = r'''
proc set_progress {pct} {
    if {![string is double -strict $pct]} { return }
    if {$pct < 0} { set pct 0 }
    if {$pct > 100} { set pct 100 }
    .root.canvas coords progress_bar 90 212 [expr {90 + 3.0 * $pct}] 220
}
.root.canvas create rectangle 90 212 90 220 -fill #00b783 -outline {} -tags progress_bar
'''


def _build_script_with_progress(text_options=None, always_on_top=False):
    script = _orig_build_script(text_options=text_options, always_on_top=always_on_top)
    marker = "        # Implement other procedures here"
    if marker in script:
        script = script.replace(marker, _PROGRESS_IPC + marker)
    script += _PROGRESS_PROCS
    return script


_splash_tpl.build_script = _build_script_with_progress

# 启动画面：onefile 解压期间（bootloader 阶段）就显示，双击后立即有反馈
# 进度条由主程序通过 core/splash.py 的 set_progress(pct) RPC 驱动（0~100）
splash = Splash(
    os.path.join(ROOT, "assets", "splash.png"),
    binaries=a.binaries,
    datas=a.datas,
    text_pos=None,
    text_size=12,
    minify=True,
    always_on_top=False,
    center="active",   # 双屏：显示在鼠标所在屏幕，避免永远弹在主屏
)

exe = EXE(
    pyz,
    a.scripts,
    splash,
    splash.binaries,
    a.binaries,
    a.datas,
    [],
    name="ComfyUI启动器",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(ROOT, "assets", "icon.ico"),
)
