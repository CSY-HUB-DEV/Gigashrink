@echo off
setlocal
title Video Compressor
cd /d "%~dp0"

rem ---- 1. Python virtual environment ----
if not exist ".venv\Scripts\activate.bat" (
    echo The virtual environment was not found in this folder.
    echo Create it once with:   python -m venv .venv
    echo Then install packages: .venv\Scripts\activate  and  pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)
call ".venv\Scripts\activate.bat"

rem ---- 2. FFmpeg, for this window only (nothing is changed permanently) ----
where ffmpeg >nul 2>&1
if errorlevel 1 (
    for /f "delims=" %%F in ('dir /s /b "%LOCALAPPDATA%\Microsoft\WinGet\Packages\ffmpeg.exe" 2^>nul') do (
        if not defined FFBIN set "FFBIN=%%~dpF"
    )
)
if defined FFBIN set "PATH=%FFBIN%;%PATH%"

where ffmpeg >nul 2>&1
if errorlevel 1 (
    echo FFmpeg was not found. Install it with:  winget install Gyan.FFmpeg
    echo.
    pause
    exit /b 1
)

rem ---- 3. Start the app and open the page ----
echo Starting Video Compressor at http://127.0.0.1:8000
echo Keep this window open while videos are compressing. Press Ctrl+C to stop.
echo.
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep 3; Start-Process 'http://127.0.0.1:8000'"
python -m uvicorn app.main:app

echo.
echo The app has stopped. If you saw "address already in use", it is already running in another window.
pause
