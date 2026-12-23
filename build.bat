@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [!] .venv not found. Run: py -3.12 -m venv .venv
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip show pyinstaller >nul 2>&1
if errorlevel 1 (
    echo [*] Installing PyInstaller via Tencent mirror...
    ".venv\Scripts\python.exe" -m pip install pyinstaller -i https://mirrors.cloud.tencent.com/pypi/simple/
)
echo [*] Building single exe...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean packaging\launcher.spec
if errorlevel 1 (
    echo [!] Build failed.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" tools\hash_exe.py
pause
