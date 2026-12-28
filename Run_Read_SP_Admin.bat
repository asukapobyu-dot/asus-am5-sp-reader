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

net session >nul 2>&1
if errorlevel 1 goto :elevate

python "%~dp0read_asusai.py" --dump "%~dp0asusai_dump.bin" %*
set "RC=%errorlevel%"
echo.
pause
exit /b %RC%

:elevate
echo Requesting Administrator privileges to read UEFI NVRAM variable AsusAI...
echo 正在请求管理员权限以读取 UEFI NVRAM 变量 AsusAI...
python -c "import ctypes, os, subprocess, sys; rc = ctypes.windll.shell32.ShellExecuteW(None, 'runas', sys.argv[1], subprocess.list2cmdline(sys.argv[2:]), os.path.dirname(sys.argv[1]), 1); sys.exit(0 if rc > 32 else 1)" "%~f0" %*
if errorlevel 1 (
    echo [Cancelled] Administrator privileges not granted; cannot read UEFI NVRAM.
    echo [已取消] 未授予管理员权限，无法读取 UEFI NVRAM。
    pause
    exit /b 1
)
exit /b 0
