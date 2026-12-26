@echo off
setlocal EnableExtensions
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python Launcher not found. Install 64-bit Python 3.11 and enable the Python Launcher.
    exit /b 1
)

py -3.11 -m venv .venv
if errorlevel 1 goto :failed
call .venv\Scripts\activate.bat
if errorlevel 1 goto :failed

python -m pip install --upgrade pip
if errorlevel 1 goto :failed
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto :failed

python -m compileall -q .
if errorlevel 1 goto :failed

python -m PyInstaller --noconfirm --clean --windowed --onedir ^
    --name "MHR-Relay" ^
    --add-data "assets;assets" ^
    --collect-all cryptography ^
    --collect-all h2 ^
    --collect-all brotli ^
    --collect-all certifi ^
    main.py
if errorlevel 1 goto :failed

if not exist "dist\MHR-Relay\MHR-Relay.exe" (
    echo ERROR: PyInstaller finished but MHR-Relay.exe was not created.
    exit /b 1
)

echo.
echo Build complete: dist\MHR-Relay\MHR-Relay.exe
echo Copy the complete dist\MHR-Relay folder to the target Windows PC.
pause
exit /b 0

:failed
echo.
echo BUILD FAILED. Review the error messages above.
pause
exit /b 1
