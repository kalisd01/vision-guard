@echo off
setlocal
set "PY=%USERPROFILE%\arivien-webcam\venv2\Scripts\python.exe"
if not exist "%PY%" (
  echo Arivien is not installed yet. Double-click install.bat first.
  pause
  exit /b 1
)
pushd "%~dp0.."
if "%~1"=="live" goto live
start "Arivien engine (keep open)" wsl.exe -d Ubuntu -- bash local/run-demo.sh vision
start "Arivien live screen (keep open)" cmd /c ""%~f0" live"
echo Starting Arivien. The page opens when the cameras and alerts are ready,
echo usually in under a minute.
echo To stop it, close the two Arivien windows.
for /l %%i in (1,1,240) do (
  curl.exe -s -m 2 http://localhost:8090/api/state | findstr /c:"\"engine\":true" >nul && goto up
  ping -n 2 127.0.0.1 >nul
)
echo It did not start. Look for an error in the two Arivien windows.
pause
exit /b 1
:up
start "" http://localhost:8090
exit /b 0

:live
rem Runs the live screen and starts it again if it ever crashes.
"%PY%" -B local\vision\app.py
if %errorlevel%==3 (
  pause
  exit /b 0
)
echo.
echo The live screen stopped. Starting it again in 5 seconds. Close this window to stop.
set ARIVIEN_AGAIN=1
ping -n 6 127.0.0.1 >nul
goto live
