<#
.SYNOPSIS
  Находит все принтеры, подключённые по USB, и заводит для них очереди печати Windows.

.DESCRIPTION
  Агент печати отправляет принтеру сырые команды (ESC/POS для чеков, TSPL для этикеток), поэтому
  драйвер производителя не нужен: хватает стандартного "Generic / Text Only", который есть в Windows.
  Скрипт:
    1. Запускает службу печати (Spooler), если она остановлена.
    2. Для каждого USB-принтера без очереди создаёт очередь с именем устройства.
    3. Если очередь с таким именем есть, но смотрит на старый USB-порт (кабель переткнули
       в другое гнездо) — переключает её на текущий порт.
    4. Предупреждает об USB-устройствах, похожих на принтер, которые Windows не распознала как
       принтер (обычно это принтер в режиме COM-порта или без драйвера USB).

.EXAMPLE
  .\add-usb-printers.ps1
#>
param(
    # Служебный: скрипт перезапущен с правами администратора.
    [switch]$Elevated
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# Ошибка в окне администратора не должна закрыть его раньше, чем человек её прочитает.
trap {
    Write-Host $_ -ForegroundColor Red
    if ($Elevated) { Read-Host 'Нажмите Enter, чтобы закрыть это окно' | Out-Null }
    exit 1
}

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)

# Порт, который Windows выдала устройству (USB001, USB002...), записан в реестре рядом с описанием.
function Get-DevicePort($device) {
    $path = 'HKLM:\SYSTEM\CurrentControlSet\Enum\' + $device.InstanceId + '\Device Parameters'
    if (Test-Path $path) { return (Get-ItemProperty $path).PortName }
    return $null
}

# Создавать очереди и запускать службу печати может только администратор. Права спрашиваем,
# только если есть что менять, чтобы повторный запуск не дёргал окно UAC.
if (-not $isAdmin) {
    $needsAdmin = (Get-Service -Name Spooler).Status -ne 'Running'
    if (-not $needsAdmin) {
        $ports = @(Get-Printer | ForEach-Object { $_.PortName })
        $needsAdmin = [bool](Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
            Where-Object { $_.InstanceId -like 'USBPRINT*' } |
            Where-Object { $port = Get-DevicePort $_; $port -and ($ports -notcontains $port) })
    }
    if ($needsAdmin) {
        Write-Host '    Нужны права администратора, чтобы завести принтеры — подтвердите в окне Windows.'
        $process = Start-Process -FilePath 'powershell.exe' -Verb RunAs -Wait -PassThru -ArgumentList @(
            '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Elevated')
        exit $process.ExitCode
    }
}

$spooler = Get-Service -Name Spooler
if ($spooler.Status -ne 'Running') {
    Write-Host 'Служба печати остановлена — запускаю.'
    Set-Service -Name Spooler -StartupType Automatic
    Start-Service -Name Spooler
}

# Драйвер для RAW-печати: "Generic / Text Only", а если его нет — любой уже установленный.
function Get-RawDriverName {
    $name = 'Generic / Text Only'
    if (-not (Get-PrinterDriver -Name $name -ErrorAction SilentlyContinue)) {
        try { Add-PrinterDriver -Name $name -ErrorAction Stop } catch { }
    }
    if (Get-PrinterDriver -Name $name -ErrorAction SilentlyContinue) { return $name }

    $fallback = (Get-PrinterDriver | Where-Object { $_.Name -notmatch 'PDF|Virtual|Kingsoft|Point and Print' } | Select-Object -First 1).Name
    if (-not $fallback) { $fallback = (Get-PrinterDriver | Select-Object -First 1).Name }
    if (-not $fallback) { throw 'В Windows нет ни одного драйвера принтера, очередь создать не из чего.' }
    Write-Host "    Драйвера «Generic / Text Only» нет, используем «$fallback» (для RAW-печати это не важно)."
    return $fallback
}

$devices = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -like 'USBPRINT*' })
$queues = @(Get-Printer)
$driver = $null

if ($devices.Count -eq 0) {
    Write-Host '    USB-принтеров не найдено. Проверьте, что принтер включён и кабель вставлен.'
}

foreach ($device in $devices) {
    $name = $device.FriendlyName
    $port = Get-DevicePort $device
    if (-not $port) {
        Write-Warning "Не удалось определить USB-порт устройства «$name», пропускаю."
        continue
    }

    $onPort = $queues | Where-Object { $_.PortName -eq $port } | Select-Object -First 1
    if ($onPort) {
        Write-Host "    $name ($port): уже есть очередь «$($onPort.Name)»."
        continue
    }

    $sameName = $queues | Where-Object { $_.Name -eq $name } | Select-Object -First 1
    if ($sameName) {
        Set-Printer -Name $name -PortName $port
        Write-Host "    $name ($port): очередь переключена со старого порта $($sameName.PortName)." -ForegroundColor Yellow
        continue
    }

    if (-not $driver) { $driver = Get-RawDriverName }
    Add-Printer -Name $name -DriverName $driver -PortName $port
    Write-Host "    $name ($port): создана очередь печати." -ForegroundColor Green
}

# Принтер, который Windows видит как COM-порт или «неизвестное устройство», очередью не заведёшь.
$suspects = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
    $_.InstanceId -notlike 'USBPRINT*' -and
    ($_.InstanceId -like 'USB\*' -or $_.Class -eq 'Ports') -and
    ($_.FriendlyName -match 'POS|Printer|Принтер|Xprinter|XP-|Rongta|CH340|USB-SERIAL|Prolific' -or
        ($_.Status -eq 'Error' -and $_.Class -in @('Printer', 'Ports', '')))
})
foreach ($device in $suspects) {
    $message = 'Устройство «{0}» ({1}) не распознано как принтер. Если это чековый принтер: переключите его ' +
        'в режим USB (не COM/Serial) или установите драйвер USB с диска/сайта производителя.'
    Write-Warning ($message -f $device.FriendlyName, $device.Status)
}

Write-Host ''
Write-Host '    Принтеры в Windows:'
Get-Printer | Where-Object { $_.Name -notmatch 'PDF|XPS|OneNote|Fax|Факс' } |
    ForEach-Object { Write-Host ("      {0}  ({1}, {2})" -f $_.Name, $_.PortName, $_.DriverName) }

# В отдельном окне администратора результат иначе исчез бы сразу после выполнения.
if ($Elevated) { Read-Host 'Нажмите Enter, чтобы закрыть это окно' | Out-Null }
