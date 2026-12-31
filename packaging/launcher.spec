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
    "core.changelog",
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
    "PySide6.QtMultimediaWidgets", "PySide6.QtSpatialAudio", "PySide6.QtMultimedia", "PySide6.QtNetwork",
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

# 后置过滤：剔除 PySide6 中用不到的组件（统一按小写、/ 分隔的 dest 匹配），无损压体积且不启用 UPX
_QT_DROP_BASENAME_PREFIXES = (
    "qt6multimedia", "qtmultimedia", "qt6quick", "qt6qml", "qt6opengl",
    "qt6pdf", "qt6network", "qtnetwork", "qt6svg", "qt6virtualkeyboard",
)
_QT_DROP_BASENAME_EXACT = {"opengl32sw.dll"}
_QT_DROP_BASENAME_FFMPEG = ("avcodec-", "avformat-", "avutil-", "swscale-", "swresample-")
_QT_DROP_DIR_PREFIXES = (
    "plugins/multimedia/", "plugins/tls/", "plugins/networkinformation/",
)
_QT_DROP_PLUGIN_FILES = (
    "plugins/imageformats/qpdf.dll",
    "plugins/iconengines/qsvgicon.dll",
    "plugins/imageformats/qsvg.dll",
    "plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll",
    "plugins/generic/qtuiotouchplugin.dll",
    "plugins/platforms/qdirect2d.dll",
    "plugins/platforms/qoffscreen.dll",
    "plugins/platforms/qminimal.dll",
    "plugins/imageformats/qtiff.dll",
    "plugins/imageformats/qicns.dll",
    "plugins/imageformats/qtga.dll",
    "plugins/imageformats/qwbmp.dll",
)


def _drop_pyside6_asset(dest: str) -> bool:
    d = str(dest or "").replace("\\", "/").lower()
    if not d:
        return False
    base = d.rsplit("/", 1)[-1]
    if base in _QT_DROP_BASENAME_EXACT or base.startswith(_QT_DROP_BASENAME_PREFIXES):
        return True
    if base.startswith(_QT_DROP_BASENAME_FFMPEG):
        return True
    if any(prefix in d for prefix in _QT_DROP_DIR_PREFIXES):
        return True
    if any(d == p or d.endswith("/" + p) for p in _QT_DROP_PLUGIN_FILES):
        return True
    # 翻译文件只保留文件名包含 zh_cn 的 .qm
    if "pyside6/translations/" in d and base.endswith(".qm") and "zh_cn" not in base:
        return True
    return False


def _prune_assets(entries):
    return [entry for entry in entries if not _drop_pyside6_asset(entry[0])]


a.binaries = _prune_assets(a.binaries)
a.datas = _prune_assets(a.datas)

pyz = PYZ(a.pure)

# 启动画面脚本注入 Apple 风格 60fps 动画（淡入淡出、圆角进度条缓动、流光扫光、呼吸加载点与动态文案 RPC）
import PyInstaller.building.splash_templates as _splash_tpl

_orig_build_script = _splash_tpl.build_script

_ANIM_IPC = '''        # set_progress command
        if {[string match "set_progress*" $cmd]} {
            set first [expr {[string first "(" $cmd] + 1}]
            set last [expr {[string last ")" $cmd] - 1}]
            set_progress [string range $cmd $first $last]
        }
        # set_text command
        if {[string match "set_text*" $cmd]} {
            set first [expr {[string first "(" $cmd] + 1}]
            set last [expr {[string last ")" $cmd] - 1}]
            set_text [string range $cmd $first $last]
        }
        # fade_close command
        if {[string match "fade_close*" $cmd]} {
            start_fade_close
        }
'''

_ANIM_PROCS = r'''
set ::_cur_pct 0.0
set ::_target_pct 0.0
set ::_py_connected 0
set ::_tick 0
set ::_alpha 0.15
set ::_closing 0

catch { wm attributes . -alpha 0.15 }

.root.canvas create text 240 206 -text "\u6b63\u5728\u542f\u52a8\u5de5\u4f5c\u73af\u5883\u2026" \
    -fill #98989d -font {{Microsoft YaHei UI} 9} -tags status_lbl

# Capsule rounded progress bar (left cap + body + right cap + shimmer)
.root.canvas create oval 90 226 90 232 -fill #0a84ff -outline {} -tags bar_cap_l
.root.canvas create rectangle 90 226 90 232 -fill #0a84ff -outline {} -tags bar_body
.root.canvas create oval 90 226 90 232 -fill #0a84ff -outline {} -tags bar_cap_r
.root.canvas create rectangle 90 226 90 232 -fill #66b8ff -outline {} -tags bar_shimmer

# Bottom three breathing pulse dots
.root.canvas create oval 225 247 230 252 -fill #3a3a40 -outline {} -tags dot_0
.root.canvas create oval 237 247 242 252 -fill #3a3a40 -outline {} -tags dot_1
.root.canvas create oval 249 247 254 252 -fill #3a3a40 -outline {} -tags dot_2

proc _lerp_color {r1 g1 b1 r2 g2 b2 t} {
    if {$t < 0.0} { set t 0.0 }
    if {$t > 1.0} { set t 1.0 }
    set r [expr {int($r1 + ($r2 - $r1) * $t)}]
    set g [expr {int($g1 + ($g2 - $g1) * $t)}]
    set b [expr {int($b1 + ($b2 - $b1) * $t)}]
    return [format "#%02x%02x%02x" $r $g $b]
}

proc set_progress {pct} {
    if {![string is double -strict $pct]} { return }
    if {$pct < 0.0} { set pct 0.0 }
    if {$pct > 100.0} { set pct 100.0 }
    set ::_py_connected 1
    if {$pct > $::_target_pct} {
        set ::_target_pct [expr {double($pct)}]
    }
}

proc set_text {txt} {
    catch { .root.canvas itemconfigure status_lbl -text $txt }
}

proc start_fade_close {} {
    set ::_target_pct 100.0
    set ::_closing 1
}

proc _draw_bar {pct} {
    set x0 90.0
    set y0 226.0
    set y1 232.0
    set w [expr {3.0 * $pct}]
    if {$w < 1.0} {
        .root.canvas coords bar_cap_l 0 0 0 0
        .root.canvas coords bar_body 0 0 0 0
        .root.canvas coords bar_cap_r 0 0 0 0
        .root.canvas coords bar_shimmer 0 0 0 0
        return
    }
    set rx [expr {$x0 + $w}]
    if {$w < 6.0} {
        .root.canvas coords bar_cap_l $x0 $y0 $rx $y1
        .root.canvas coords bar_body 0 0 0 0
        .root.canvas coords bar_cap_r 0 0 0 0
        .root.canvas coords bar_shimmer 0 0 0 0
        return
    }
    .root.canvas coords bar_cap_l $x0 $y0 [expr {$x0 + 6.0}] $y1
    .root.canvas coords bar_body [expr {$x0 + 3.0}] $y0 [expr {$rx - 3.0}] $y1
    .root.canvas coords bar_cap_r [expr {$rx - 6.0}] $y0 $rx $y1

    # Shimmer highlight sweeps across the filled range
    set phase [expr {fmod($::_tick * 3.8, 360.0) - 48.0}]
    set sx0 [expr {$x0 + $phase}]
    set sx1 [expr {$sx0 + 44.0}]
    set lo [expr {$x0 + 3.0}]
    set hi [expr {$rx - 3.0}]
    if {$sx0 < $lo} { set sx0 $lo }
    if {$sx1 > $hi} { set sx1 $hi }
    if {$sx1 > $sx0 + 2.0} {
        .root.canvas coords bar_shimmer $sx0 [expr {$y0 + 1.0}] $sx1 [expr {$y1 - 1.0}]
    } else {
        .root.canvas coords bar_shimmer 0 0 0 0
    }
}

proc _anim_tick {} {
    incr ::_tick
    if {$::_closing} {
        set ::_cur_pct [expr {$::_cur_pct + (100.0 - $::_cur_pct) * 0.35}]
        _draw_bar $::_cur_pct
        set ::_alpha [expr {$::_alpha - 0.11}]
        if {$::_alpha <= 0.02} {
            catch { wm attributes . -alpha 0.0 }
            exit
        }
        catch { wm attributes . -alpha $::_alpha }
        after 16 _anim_tick
        return
    }

    if {$::_alpha < 1.0} {
        set ::_alpha [expr {$::_alpha + 0.10}]
        if {$::_alpha > 1.0} { set ::_alpha 1.0 }
        catch { wm attributes . -alpha $::_alpha }
    }

    # Extraction stage (Python not connected to IPC yet): slowly climb to 28%
    if {!$::_py_connected && $::_target_pct < 28.0} {
        set ::_target_pct [expr {$::_target_pct + (28.0 - $::_target_pct) * 0.022}]
    }

    set ::_cur_pct [expr {$::_cur_pct + ($::_target_pct - $::_cur_pct) * 0.16}]
    _draw_bar $::_cur_pct

    # Three breathing pulse dots
    for {set i 0} {$i < 3} {incr i} {
        set s [expr {(sin($::_tick * 0.14 - $i * 0.85) + 1.0) * 0.5}]
        set col [_lerp_color 58 58 64 10 132 255 $s]
        .root.canvas itemconfigure dot_$i -fill $col
    }

    after 16 _anim_tick
}

after 16 _anim_tick
'''


def _build_script_with_progress(text_options=None, always_on_top=False):
    script = _orig_build_script(text_options=text_options, always_on_top=always_on_top)
    marker = "        # Implement other procedures here"
    if marker in script:
        script = script.replace(marker, _ANIM_IPC + marker)
    # 若正在执行淡出动画，EOF 断开连接时不立即硬切退出，交由淡出动画收尾
    eof_old = "        chan close $channel\n        exit"
    eof_new = "        chan close $channel\n        if {!$::_closing} { exit }"
    if eof_old in script:
        script = script.replace(eof_old, eof_new)
    script += _ANIM_PROCS
    assert script.isascii(), "PyInstaller SplashWriter requires pure-ASCII Tcl script"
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
