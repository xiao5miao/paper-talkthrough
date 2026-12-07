@echo off
cd /d "%~dp0"
rem Use the project's own Python environment (.venv) when it exists
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" server.py
) else (
    py server.py
)
pause
