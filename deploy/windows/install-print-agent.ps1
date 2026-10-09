<#
.SYNOPSIS
  Ставит агент печати КАМПА в автозапуск Windows и запускает его.

.EXAMPLE
  .\install-print-agent.ps1                          # принтер по умолчанию
  .\install-print-agent.ps1 -Printer "Xprinter XP-80C"
  .\install-print-agent.ps1 -Printer "POSPrinter POS-80C" -LabelPrinter "Xprinter XP-350B"
  .\install-print-agent.ps1 -Uninstall               # убрать из автозапуска и остановить
#>
param(
    [string]$Printer = '',
    # Принтер этикеток со штрихкодом (например "Xprinter XP-350B"). Пусто — этикетки не печатаются.
    [string]$LabelPrinter = '',
    [string]$ExtraArgs = '',
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$agent = Join-Path $PSScriptRoot 'kampa-print-agent.ps1'
$shortcut = Join-Path ([Environment]::GetFolderPath('Startup')) 'КАМПА агент печати.lnk'

function Stop-Agent {
    Get-CimInstance Win32_Process |
        Where-Object { $_.CommandLine -and $_.CommandLine -match 'kampa-print-agent\.ps1' -and $_.ProcessId -ne $PID } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

if ($Uninstall) {
    Stop-Agent
    if (Test-Path $shortcut) { Remove-Item $shortcut -Force }
    Write-Host 'Агент печати удалён из автозапуска и остановлен.'
    exit 0
}

if (-not (Test-Path $agent)) { throw "Не найден файл $agent" }

$arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$agent`""
if ($Printer) { $arguments += " -Printer `"$Printer`"" }
if ($LabelPrinter) { $arguments += " -LabelPrinter `"$LabelPrinter`"" }
if ($ExtraArgs) { $arguments += " $ExtraArgs" }

$link = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcut)
$link.TargetPath = 'powershell.exe'
$link.Arguments = $arguments
$link.WorkingDirectory = $PSScriptRoot
$link.WindowStyle = 7   # свёрнутое окно
$link.Description = 'Агент печати чеков КАМПА'
$link.Save()

Stop-Agent
Start-Process -FilePath 'powershell.exe' -ArgumentList $arguments -WorkingDirectory $PSScriptRoot -WindowStyle Minimized

Write-Host "Готово. Агент печати запущен и будет стартовать вместе с Windows."
Write-Host "Ярлык автозапуска: $shortcut"
Write-Host 'Проверка принтера: .\kampa-print-agent.ps1 -Test'
