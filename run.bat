@echo off
REM LinkedIn Job Bot Launcher Script for Windows

echo ================================
echo LinkedIn Job Bot Launcher
echo ================================
echo.

REM Check if Python is installed
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo Error: Python is not installed!
    echo Please install Python from https://www.python.org/
    pause
    exit /b 1
)

REM Check if virtual environment exists
if exist ".venv\Scripts\activate.bat" (
    echo Activating virtual environment...
    call .venv\Scripts\activate.bat
) else (
    echo No virtual environment found. Install dependencies with:
    echo    pip install -r requirements.txt
    echo.
)

REM Run the launcher
python launcher.py

REM Deactivate virtual environment if it was activated
if defined VIRTUAL_ENV (
    call deactivate
)

pause

