<#
.SYNOPSIS
  Заводит в Windows очередь печати для принтера этикеток (Xprinter XP-350B и т. п.), если её ещё нет.

.DESCRIPTION
  Агенту печати нужно имя принтера в Windows. Если подключённый принтер этикеток есть в списке
  устройств, но не в списке принтеров, скрипт находит его USB-порт и создаёт очередь со стандартным
  драйвером "Generic / Text Only" (он пропускает данные как есть, что нужно для этикеток).

.EXAMPLE
  .\add-label-printer.ps1                      # ищет принтер с «XP-350B» в названии
  .\add-label-printer.ps1 -Match "XP-350B" -Name "Xprinter XP-350B"
#>
param(
    # Часть названия USB-устройства принтера этикеток.
    [string]$Match = 'XP-350B',
    # Имя будущей очереди печати (его же указывают агенту в -LabelPrinter).
    [string]$Name = 'Xprinter XP-350B'
)

$ErrorActionPreference = 'Stop'

$existing = Get-Printer -Name $Name -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Принтер «$Name» уже есть (порт $($existing.PortName))."
    Write-Host "Если печать не идёт, проверьте порт: он должен совпадать с портом подключённого устройства."
}

$device = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
    Where-Object { $_.InstanceId -like 'USBPRINT*' -and $_.FriendlyName -match [regex]::Escape($Match) } |
    Select-Object -First 1

if (-not $device) {
    Write-Warning "Принтер этикеток с «$Match» в названии не подключён. Подключите его по USB, включите и повторите."
    exit 1
}

# Порт, который Windows выдала этому устройству, записан рядом с описанием в реестре (USB001, USB002...).
$port = $null
$path = 'HKLM:\SYSTEM\CurrentControlSet\Enum\' + $device.InstanceId + '\Device Parameters'
if (Test-Path $path) { $port = (Get-ItemProperty $path).PortName }
if (-not $port) { throw "Не удалось определить USB-порт устройства $($device.FriendlyName)." }

Write-Host "Найдено: $($device.FriendlyName), порт $port"

if ($existing) {
    if ($existing.PortName -ne $port) {
        Set-Printer -Name $Name -PortName $port
        Write-Host "Очередь «$Name» переключена на порт $port."
    }
    exit 0
}

Add-Printer -Name $Name -DriverName 'Generic / Text Only' -PortName $port
Write-Host "Готово: создана очередь «$Name» на порту $port."
Write-Host "Дальше: .\install-print-agent.ps1 -Printer ""POSPrinter POS-80C"" -LabelPrinter ""$Name"""
