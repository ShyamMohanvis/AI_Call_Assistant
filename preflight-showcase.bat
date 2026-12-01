@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run run-showcase.bat once to install the showcase dependencies.
    exit /b 1
)
".venv\Scripts\python.exe" showcase_preflight.py %*
