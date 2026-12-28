@echo off
chcp 65001 >nul
cd /d "%~dp0"

if "%~1"=="" (
    echo Drag and drop an ASUS AM5 BIOS file (.CAP or .zip) onto this script.
    echo 请将华硕 AM5 BIOS 文件 (.CAP 或 .zip) 直接拖拽到本脚本图标上运行。
    echo Example / 示例: Check_BIOS_Compat.bat "ROG-STRIX-B850-F-GAMING-WIFI7-NEO-ASUS-1816.zip"
    echo.
    pause
    exit /b 1
)

python --version >nul 2>&1
if errorlevel 1 (
    echo [Error] Working Python 3 installation not found in PATH.
    echo [错误] 未检测到可用的 Python 3（请从 python.org 安装并勾选 Add to PATH）。
    pause
    exit /b 1
)

python "%~dp0read_asusai.py" --check-bios "%~1"
set "RC=%errorlevel%"
echo.
pause
exit /b %RC%
