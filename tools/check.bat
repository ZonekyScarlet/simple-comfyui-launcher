@echo off
setlocal
cd /d "%~dp0\.."

echo [1/2] ruff ...
".venv\Scripts\python.exe" -m ruff check .
if errorlevel 1 (
  echo [FAIL] ruff failed, see details above
  exit /b 1
)

echo [2/2] pyright ...
".venv\Scripts\python.exe" -m pyright
if errorlevel 1 (
  echo [FAIL] pyright has errors - warnings do not block
  exit /b 1
)

echo [OK] static checks passed
exit /b 0
