@echo off
REM 使用 UTF-8 显示中文提示，并把工作目录切到脚本所在位置以稳定解析相对路径。
chcp 65001 >nul
REM setlocal 隔离环境变量与当前目录，脚本结束后自动还原，避免污染调用方控制台。
setlocal
cd /d "%~dp0"

REM ===== 查找 Python =====
REM 优先使用 Windows Python 启动器；不存在时再尝试 PATH 中的 python。
set "PYTHON="
py -3 -c "import sys" >nul 2>&1 && set "PYTHON=py -3"
if not defined PYTHON (
    python -c "import sys" >nul 2>&1
    if not errorlevel 1 set "PYTHON=python"
)
if not defined PYTHON (
    echo [错误] 未找到 Python。请安装 Python 3.12，安装时勾选 "Add python.exe to PATH"。
    echo 之后在命令行运行:  python -m pip install -r requirements.txt
    pause
    exit /b 1
)

REM ===== 检查并安装依赖 =====
REM 以桌面版必需模块作为快速检查，缺失时按项目依赖清单安装。
%PYTHON% -c "from PySide6 import QtQuick, QtMultimedia; import numpy, matplotlib, PIL" >nul 2>&1
if errorlevel 1 (
    echo [提示] 首次运行，正在安装依赖，请稍候...
    %PYTHON% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络后重新双击本脚本。
        pause
        exit /b 1
    )
)

REM 将用户附加的命令行参数原样交给模块入口；异常退出时暂停以保留错误信息。
echo 正在启动 Maimai Rhythm Analysis 桌面版...
%PYTHON% -m mra.desktop %*
if errorlevel 1 (
    echo.
    echo [错误] 桌面版异常退出，请查看上方错误信息。
    pause
)
exit /b %errorlevel%
