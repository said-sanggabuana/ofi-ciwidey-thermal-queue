@echo off
setlocal
set "APP_URL=file:///%~dp0Ciwidey_Thermal_Queue_App.html"
set "APP_URL=%APP_URL:\=/%"
set "APP_URL=%APP_URL: =%%20%"

REM Launch Chrome or Edge with --kiosk-printing so clicking "Cetak" prints immediately to the Windows default thermal printer without a print dialog.
set "PROFILE=%TEMP%\ofi_ciwidey_thermal_kiosk_profile"

if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" (
  start "" "%ProgramFiles%\Google\Chrome\Application\chrome.exe" --kiosk-printing --user-data-dir="%PROFILE%" --app="%APP_URL%"
  exit /b 0
)
if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" (
  start "" "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" --kiosk-printing --user-data-dir="%PROFILE%" --app="%APP_URL%"
  exit /b 0
)
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" (
  start "" "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" --kiosk-printing --user-data-dir="%PROFILE%" --app="%APP_URL%"
  exit /b 0
)
if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" (
  start "" "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" --kiosk-printing --user-data-dir="%PROFILE%" --app="%APP_URL%"
  exit /b 0
)

echo Chrome or Microsoft Edge not found. Open Ciwidey_Thermal_Queue_App.html directly in your browser.
pause
