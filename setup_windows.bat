@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
    py -m venv .venv || goto :error
) else (
    python -m venv .venv || goto :error
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt || goto :error
if not exist .env copy .env.example .env
echo.
echo Setup finished. Now edit .env, then run check_windows.bat
notepad .env
pause
exit /b 0
:error
echo Setup failed. Is Python installed and added to PATH?
pause
