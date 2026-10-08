@echo off
chcp 65001 >nul
rem Касса КАМПА: запуск Chrome в режиме «тихой» печати (чек уходит на принтер без окон).
rem Положите ярлык этого файла на рабочий стол кассы. Адрес сайта поменяйте при необходимости.
set "URL=https://pos.bsc.kg/cashier"

set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%LocalAppData%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" (
  echo Не найден Google Chrome. Установите его: https://www.google.com/chrome/
  pause
  exit /b 1
)

rem --kiosk-printing: window.print() печатает сразу на принтер по умолчанию.
rem Отдельный профиль (--user-data-dir) нужен, чтобы Chrome стартовал новым процессом:
rem в уже запущенном Chrome флаг не применяется и появится обычное окно печати.
start "" "%CHROME%" --kiosk-printing --user-data-dir="%LocalAppData%\KampaKassa" --app="%URL%"
