@echo off
chcp 65001 >nul
rem Настройка печати КАМПА на кассовом компьютере: двойной клик по этому файлу.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup-kassa.ps1" %*
pause
