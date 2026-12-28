@echo off
chcp 65001 >nul
cd /d "%~dp0"

python --version >nul 2>&1
if errorlevel 1 (
    echo [Error] Working Python 3 installation not found in PATH.
    echo [错误] 未检测到可用的 Python 3（请从 python.org 安装并勾选 Add to PATH）。
    pause
    exit /b 1
)

where pythonw >nul 2>&1
if not errorlevel 1 (
    start "" pythonw "%~dp0gui_app.py" %*
    exit /b 0
)

python "%~dp0gui_app.py" %*
set "RC=%errorlevel%"
if not "%RC%"=="0" pause
exit /b %RC%
