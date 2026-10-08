@echo off
chcp 65001 >nul
rem Установка агента печати КАМПА в автозапуск. Параметры передаются установщику:
rem   install-print-agent.bat -Printer "Xprinter XP-80C"
rem   install-print-agent.bat -Uninstall
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-print-agent.ps1" %*
pause
