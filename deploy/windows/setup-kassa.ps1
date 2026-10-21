<#
.SYNOPSIS
  Настройка печати КАМПА на новом кассовом компьютере в один шаг.

.DESCRIPTION
  1. Копирует агент печати в %LOCALAPPDATA%\KampaPrint (можно запускать с флешки или из «Загрузок»).
  2. Находит все USB-принтеры и заводит для них очереди печати (драйвер производителя не нужен:
     агент печатает сырыми командами, хватает стандартного "Generic / Text Only").
  3. Находит принтер этикеток (XP-350B).
  4. Находит чековый принтер (POS-80 / Xprinter и т. п.); если их несколько — спрашивает.
  5. Ставит агент в автозапуск, запускает, проверяет, что он отвечает, и печатает тестовый чек.

.EXAMPLE
  .\setup-kassa.ps1
  .\setup-kassa.ps1 -Printer "POSPrinter POS-80C" -LabelPrinter "Xprinter XP-350B"
#>
param(
    [string]$Printer = '',
    [string]$LabelPrinter = '',
    [string]$LabelMatch = 'XP-350B',
    [string]$ExtraArgs = ''
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$target = Join-Path $env:LOCALAPPDATA 'KampaPrint'
$files = 'kampa-print-agent.ps1', 'install-print-agent.ps1', 'add-label-printer.ps1', 'add-usb-printers.ps1', 'start-print-agent.bat'

Write-Host '==> 1/5 Копирую агент печати в' $target
New-Item -ItemType Directory -Force -Path $target | Out-Null
foreach ($file in $files) {
    $source = Join-Path $PSScriptRoot $file
    if (-not (Test-Path $source)) { throw "Рядом с установщиком нет файла $file. Скопируйте папку deploy\windows целиком." }
    if ((Resolve-Path $source).Path -ne (Join-Path $target $file)) { Copy-Item $source $target -Force }
}

Write-Host '==> 2/5 USB-принтеры'
# Отдельным процессом, как и остальные шаги со своим exit/throw.
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $target 'add-usb-printers.ps1')
if ($LASTEXITCODE -ne 0) { throw 'Не удалось завести очереди для USB-принтеров (см. сообщение выше).' }

Write-Host '==> 3/5 Принтер этикеток'
if (-not $LabelPrinter) {
    $queue = Get-Printer | Where-Object { $_.Name -match [regex]::Escape($LabelMatch) } | Select-Object -First 1
    if ($queue) { $LabelPrinter = $queue.Name }
}
if ($LabelPrinter) { Write-Host "    Этикетки: $LabelPrinter" }
else { Write-Host '    Принтер этикеток не найден — этикетки печататься не будут (чеки будут).' }

Write-Host '==> 4/5 Чековый принтер'
if (-not $Printer) {
    $skip = 'PDF|XPS|OneNote|Fax|Факс|WPS|Kingsoft|Virtual|AnyDesk'
    $candidates = @(Get-Printer | Where-Object { $_.Name -notmatch $skip -and $_.Name -ne $LabelPrinter })
    $receipt = @($candidates | Where-Object { $_.Name -match 'POS|80|58|Receipt|Чек|Xprinter|XP-|Rongta|Sewoo|Epson TM|TM-' })
    if ($receipt.Count -eq 1) {
        $Printer = $receipt[0].Name
    } elseif ($candidates.Count -gt 0) {
        $list = $(if ($receipt.Count -gt 1) { $receipt } else { $candidates })
        for ($i = 0; $i -lt $list.Count; $i++) { Write-Host ("    {0}. {1} ({2})" -f ($i + 1), $list[$i].Name, $list[$i].PortName) }
        $choice = Read-Host '    Номер чекового принтера'
        $index = 0
        if ([int]::TryParse($choice, [ref]$index) -and $index -ge 1 -and $index -le $list.Count) { $Printer = $list[$index - 1].Name }
    }
}
if (-not $Printer) {
    throw 'Чековый принтер не найден. Включите его, подключите по USB и запустите установку снова. Если не помогло — посмотрите предупреждения на шаге 2/5.'
}
Write-Host "    Чеки: $Printer"

Write-Host '==> 5/5 Ставлю агент в автозапуск и запускаю'
$installArgs = @{ Printer = $Printer }
if ($LabelPrinter) { $installArgs.LabelPrinter = $LabelPrinter }
if ($ExtraArgs) { $installArgs.ExtraArgs = $ExtraArgs }
& (Join-Path $target 'install-print-agent.ps1') @installArgs

$health = $null
for ($i = 0; $i -lt 20 -and -not $health; $i++) {
    Start-Sleep -Seconds 1
    try { $health = Invoke-RestMethod 'http://127.0.0.1:9101/health' -TimeoutSec 2 } catch { }
}
if (-not $health) {
    throw 'Агент не ответил. Запустите start-print-agent.bat из папки ' + $target + ' и посмотрите сообщение в окне.'
}

$answer = Read-Host "    Напечатать тестовый чек на «$Printer»? (Д/н)"
if ($answer -notmatch '^(н|n)') {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $target 'kampa-print-agent.ps1') -Test -Printer $Printer
    if ($LASTEXITCODE -ne 0) { Write-Warning 'Тестовый чек не напечатался (см. сообщение выше).' }
    else { Write-Host '    Если чек вышел с кракозябрами — см. раздел «Если что-то не так» в PRINTING.md.' }
}

Write-Host ''
Write-Host 'Готово: агент печати работает.' -ForegroundColor Green
Write-Host "  Чеки:     $($health.printer)"
Write-Host "  Этикетки: $(if ($health.label_printer) { $health.label_printer } else { 'нет' })"
Write-Host ''
Write-Host 'Дальше: откройте https://pos.bsc.kg в Chrome. Если браузер спросит про доступ к устройствам'
Write-Host 'в локальной сети — нажмите «Разрешить». В кассе нажмите «Тест» — должен выйти тестовый чек.'
if ($LabelPrinter) {
    Write-Host "Если этикетка съезжает на две наклейки: $target\kampa-print-agent.ps1 -LabelCalibrate -LabelPrinter `"$LabelPrinter`""
}
