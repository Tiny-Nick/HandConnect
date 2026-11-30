@echo off
rem HandLink console launcher.
rem All logic lives in desktop\launch.ps1 (a Chinese .bat gets mis-parsed by
rem cmd.exe under chcp 65001, so this file stays pure ASCII on purpose).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0desktop\launch.ps1" %*
exit /b %ERRORLEVEL%
