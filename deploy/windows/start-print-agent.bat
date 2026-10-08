@echo off
chcp 65001 >nul
rem Запуск агента печати КАМПА в окне (удобно для проверки). Параметры передаются агенту:
rem   start-print-agent.bat -Printer "Xprinter XP-80C"
rem   start-print-agent.bat -Test
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0kampa-print-agent.ps1" %*
if errorlevel 1 pause
