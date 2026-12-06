@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo Dang khoi dong Excel Local Lazy (Web Workspace)...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server.ps1" start
if errorlevel 1 (
    echo.
    echo Khong the khoi dong server. Kiem tra Python va chay: python -m pip install -r requirements-server.txt
    pause
    exit /b 1
)
start "" "http://127.0.0.1:8787"
endlocal
