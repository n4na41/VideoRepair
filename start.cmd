@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0dist\VideoRepair-0.0.1\VideoRepair.exe" (
  start "" "%~dp0dist\VideoRepair-0.0.1\VideoRepair.exe"
  exit /b
)
where python >nul 2>&1
if errorlevel 1 (
  echo Python 3.10 or newer is required. See readme.md.
  pause
  exit /b 1
)
python -c "import fastapi,uvicorn,cv2,numpy,imageio_ffmpeg,multipart" >nul 2>&1
if errorlevel 1 (
  python -m pip install -r requirements.txt
  if errorlevel 1 (
    pause
    exit /b 1
  )
)
python launcher.py
if errorlevel 1 pause
