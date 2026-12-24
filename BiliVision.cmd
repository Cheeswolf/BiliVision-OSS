@echo off
setlocal
pushd "%~dp0" || exit /b 1
where ffmpeg >nul 2>&1 || goto missing
where ffprobe >nul 2>&1 || goto missing
if exist ".venv\Scripts\python.exe" goto ready
python -c "import sys; sys.exit(sys.version_info[:2] != (3,14) or sys.maxsize < 2**32)" >nul 2>&1
if errorlevel 1 (
  py -3.14 -m venv .venv || goto missing
) else (
  python -m venv .venv || goto missing
)
:ready
set "PY=.venv\Scripts\python.exe"
"%PY%" -c "import sys, tkinter; sys.exit(sys.version_info[:2] != (3,14) or sys.maxsize < 2**32)" || goto missing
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
echo Requires Python 3.14 x64 with Tk, ffmpeg and ffprobe on PATH.
echo If .venv uses another Python version, stop the service and rename .venv first.
:fail
echo See docs/LAUNCH.md for troubleshooting.
pause
popd
exit /b 1
