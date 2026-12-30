@echo off
chcp 65001 >nul
title VoxCPM2 Khmer TTS Local Worker (Port 8790)

set "VENV_PY=%USERPROFILE%\voxcpm2-khmer\.venv\Scripts\python.exe"
set "WORKER_SCRIPT=%~dp0voxcpm_worker.py"

if not exist "%VENV_PY%" (
    echo [ERROR] VoxCPM2 virtual environment not found at:
    echo   %VENV_PY%
    echo.
    echo Please install it first by running in PowerShell:
    echo   powershell -ExecutionPolicy Bypass -File "%~dp0voxcpm2-khmer-tts--main\scripts\install_voxcpm2.ps1" -CpuOnly
    echo   uv pip install --python "%VENV_PY%" fastapi uvicorn python-multipart
    pause
    exit /b 1
)

if "%VOXCPM_PORT%"=="" set "VOXCPM_PORT=8790"
if "%VOXCPM_DEVICE%"=="" set "VOXCPM_DEVICE=cpu"
if "%VOXCPM_THREADS%"=="" set "VOXCPM_THREADS=14"
if "%VOXCPM_DEFAULT_MODEL%"=="" set "VOXCPM_DEFAULT_MODEL=ravuthz/VoxCPM2-khmer"

echo ========================================================
echo   VoxCPM2 Khmer TTS ^& Voice Cloning Local Worker
echo   URL     : http://127.0.0.1:%VOXCPM_PORT%
echo   Model   : %VOXCPM_DEFAULT_MODEL%
echo   Device  : %VOXCPM_DEVICE% (Threads: %VOXCPM_THREADS%)
echo   Press Ctrl+C to stop this worker.
echo ========================================================
echo.

"%VENV_PY%" "%WORKER_SCRIPT%"
pause
