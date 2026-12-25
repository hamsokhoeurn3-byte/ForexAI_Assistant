@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe -m voice.system_tray
pause