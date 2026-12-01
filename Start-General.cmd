@echo off
setlocal
set "GENERAL_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%GENERAL_PYTHON%" (
    echo BuildABot's Python environment was not found.
    echo Run uv sync from the repository root before using this launcher.
    pause
    exit /b 1
)
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
pushd "%~dp0"
"%GENERAL_PYTHON%" -B -u -m tools.start_general %*
set "GENERAL_EXIT=%ERRORLEVEL%"
popd
if not "%GENERAL_EXIT%"=="0" pause
exit /b %GENERAL_EXIT%
