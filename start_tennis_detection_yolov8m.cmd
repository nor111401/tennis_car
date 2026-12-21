@echo off
call "%~dp0start_tennis_detection.cmd" --detector kjfk --device CPU --confidence 0.50 %*
exit /b %errorlevel%
