@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "GRADIO_ANALYTICS_ENABLED=False"

if not defined VINI_EDITOR_PYTHON set "VINI_EDITOR_PYTHON=%~dp0.venv-editor\Scripts\python.exe"
if not exist "%VINI_EDITOR_PYTHON%" set "VINI_EDITOR_PYTHON=D:\Sub_video\.venv\Scripts\python.exe"
if not defined VINI_DOWNLOAD_PYTHON set "VINI_DOWNLOAD_PYTHON=%~dp0.venv-download\Scripts\python.exe"
if not exist "%VINI_DOWNLOAD_PYTHON%" set "VINI_DOWNLOAD_PYTHON=D:\Down_vd\.venv\Scripts\python.exe"
if not defined VINI_PORT set "VINI_PORT=7861"

if not exist "%VINI_EDITOR_PYTHON%" goto missing
if not exist "%VINI_DOWNLOAD_PYTHON%" goto missing
echo CueDeck - http://127.0.0.1:%VINI_PORT%/
echo Keep this window open while downloading or exporting. Ctrl+C to stop.
"%VINI_EDITOR_PYTHON%" -u -X utf8 "%~dp0src\launch.py"
set "APP_EXIT=%ERRORLEVEL%"
if not "%APP_EXIT%"=="0" pause
popd
exit /b %APP_EXIT%

:missing
echo Python environments are missing. See README.md for setup.
pause
popd
exit /b 1
