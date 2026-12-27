@echo off
cd /d "%~dp0"
title Build Tool Chat Admin & Agent EXEs

set "PYTHON_EXE="
if exist "C:\Users\MY LOVE\AppData\Local\Programs\Python\Python310\python.exe" (
    set "PYTHON_EXE=C:\Users\MY LOVE\AppData\Local\Programs\Python\Python310\python.exe"
) else if exist "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" (
    set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
) else (
    set "PYTHON_EXE=python"
)

"%PYTHON_EXE%" "%~dp0build_chat_exe.py"
pause
