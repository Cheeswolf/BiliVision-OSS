@echo off
setlocal
pushd "%~dp0" || exit /b 1
where ffmpeg >nul 2>&1 || goto missing
where ffprobe >nul 2>&1 || goto missing
if exist ".venv\Scripts\python.exe" goto ready
where py >nul 2>&1
if errorlevel 1 (
  python -m venv .venv || goto missing
) else (
  py -3 -m venv .venv || goto missing
)
:ready
set "PY=.venv\Scripts\python.exe"
"%PY%" -c "import sys, tkinter; sys.exit(sys.version_info < (3,11))" || goto missing
if exist ".venv\bilivision.ready" goto run
echo Installing Python packages and speech models...
"%PY%" -m pip install -r requirements.lock.txt || goto fail
"%PY%" -m bili_vision.model_setup || goto fail
"%PY%" -c "import bili_vision.server, sherpa_onnx, faster_whisper" || goto fail
echo ready>".venv\bilivision.ready"
:run
"%PY%" scripts\desktop.py || goto fail
popd
exit /b 0
:missing
echo Requires Python 3.11+ with Tk, ffmpeg and ffprobe on PATH.
:fail
echo See docs/LAUNCH.md for troubleshooting.
pause
popd
exit /b 1
