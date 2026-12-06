@echo off
title Ciwidey Thermal Queue Server (RPP02N)
cd /d "%~dp0"
echo ============================================================
echo   OFI WEST JAVA - CIWIDEY THERMAL QUEUE SERVER (RPP02N)
echo   Biarkan jendela ini terbuka selama mencetak antrian.
echo   Tekan Ctrl+C atau tutup jendela ini jika sudah selesai.
echo ============================================================
echo.
python "%~dp0ciwidey_thermal_server.py"
if errorlevel 1 (
  echo.
  echo [ERROR] Server berhenti. Pastikan Python terpasang dan printer RPP02N menyala.
  pause
)
