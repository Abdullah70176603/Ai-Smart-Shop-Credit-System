@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"
if errorlevel 1 (
    echo [ERROR] Project directory par jaana nakam raha.
    pause
    exit /b 1
)

echo ==================================================
echo   Al-Jannat Store - Smart AI Khata System
echo ==================================================

set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON_EXE%" (
    where python >nul 2>&1
    if errorlevel 1 (
        echo [ERROR] Python ya .venv nahi mila. Barah-e-karam Python 3.12+ install karein.
        pause
        exit /b 1
    )
    set "PYTHON_EXE=python"
)

if not exist "%~dp0backend\.env" (
    echo [WARNING] backend\.env file nahi mili. backend\.env.example se copy ki ja rahi hai...
    copy /Y "%~dp0backend\.env.example" "%~dp0backend\.env" >nul
)

echo Checking backend dependencies...
"%PYTHON_EXE%" -c "import fastapi, uvicorn, openai, dotenv" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Backend dependencies missing hain. Run: "%PYTHON_EXE%" -m pip install -r backend\requirements.txt
    pause
    exit /b 1
)

echo Opening dashboard at http://127.0.0.1:8000 ...
start "" cmd /c "timeout /t 2 /nobreak >nul && start http://127.0.0.1:8000"

echo Starting FastAPI backend server...
"%PYTHON_EXE%" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
if errorlevel 1 (
    echo [ERROR] FastAPI server start nahi ho saka. Port 8000 ya backend\main.py check karein.
    pause
    exit /b 1
)

endlocal
