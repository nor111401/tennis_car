@echo off
setlocal
cd /d "%~dp0"
set "TENNIS_PYTHON=%~dp0.venv-yolo\Scripts\python.exe"
if not exist "%TENNIS_PYTHON%" (
    echo YOLO environment not found. See docs\RTSP_CAMERA_PREVIEW.md for setup.
    pause
    exit /b 1
)
"%TENNIS_PYTHON%" -X utf8 "%~dp0rtsp_tennis_camera.py" %*
set "TENNIS_EXIT_CODE=%errorlevel%"
if not "%TENNIS_EXIT_CODE%"=="0" pause
exit /b %TENNIS_EXIT_CODE%
