<#
.SYNOPSIS
  Агент печати чеков КАМПА: принимает текст чека от сайта кассы и печатает его на термопринтере
  напрямую (ESC/POS), без драйверной «страницы». Печатается ровно чек и сразу отрезается.

.DESCRIPTION
  Слушает только 127.0.0.1:9101. Сайт кассы шлёт POST /print с JSON {"text": "..."}.
  Принимает запросы только с разрешённых сайтов и только с заголовком X-Kampa-Print, чтобы
  посторонняя страница в браузере не могла печатать на вашем принтере.

.EXAMPLE
  .\kampa-print-agent.ps1                       # принтер по умолчанию
  .\kampa-print-agent.ps1 -Printer "Xprinter XP-80C"
  .\kampa-print-agent.ps1 -Test                 # напечатать тестовый чек и выйти
  .\kampa-print-agent.ps1 -CodePage 1251 -EscTable 46   # если кириллица печатается кракозябрами
#>
param(
    # Имя принтера в Windows. Пусто — принтер по умолчанию.
    [string]$Printer = '',
    [int]$Port = 9101,
    # Кодировка текста и номер кодовой таблицы принтера (команда ESC t n).
    # Чаще всего PC866: CodePage 866 / EscTable 17. Если буквы «поехали» — 1251 / 46.
    [int]$CodePage = 866,
    [int]$EscTable = 17,
    # Сколько пустых строк протянуть перед отрезкой, чтобы текст не остался под ножом.
    [int]$FeedLines = 4,
    [switch]$NoCut,
    # Не отключать режим китайских иероглифов (нужно только для принтеров, где команда FS . мешает).
    [switch]$KeepChineseMode,
    # Напечатать тестовый чек и завершить.
    [switch]$Test,
    # Вместо печати записать байты в файл (проверка без принтера).
    [string]$DumpTo = ''
)

$ErrorActionPreference = 'Stop'
$AgentVersion = '1.0'
$MaxBodyBytes = 65536
$MaxTextChars = 20000
$AllowedOrigins = @('https://pos.bsc.kg', 'http://localhost:3000', 'http://127.0.0.1:3000')

try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
# В PowerShell 7 кодовые страницы (866, 1251) нужно подключить явно; в Windows PowerShell они есть.
try { [System.Text.Encoding]::RegisterProvider([System.Text.CodePagesEncodingProvider]::Instance) } catch { }

if (-not ('KampaRawPrinter' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public class KampaRawPrinter
{
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public class DOCINFO
    {
        [MarshalAs(UnmanagedType.LPWStr)] public string pDocName;
        [MarshalAs(UnmanagedType.LPWStr)] public string pOutputFile;
        [MarshalAs(UnmanagedType.LPWStr)] public string pDataType;
    }

    [DllImport("winspool.drv", EntryPoint = "OpenPrinterW", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool OpenPrinter(string name, out IntPtr handle, IntPtr defaults);
    [DllImport("winspool.drv", SetLastError = true)]
    static extern bool ClosePrinter(IntPtr handle);
    [DllImport("winspool.drv", EntryPoint = "StartDocPrinterW", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool StartDocPrinter(IntPtr handle, int level, [In] DOCINFO info);
    [DllImport("winspool.drv", SetLastError = true)]
    static extern bool EndDocPrinter(IntPtr handle);
    [DllImport("winspool.drv", SetLastError = true)]
    static extern bool StartPagePrinter(IntPtr handle);
    [DllImport("winspool.drv", SetLastError = true)]
    static extern bool EndPagePrinter(IntPtr handle);
    [DllImport("winspool.drv", SetLastError = true)]
    static extern bool WritePrinter(IntPtr handle, byte[] data, int count, out int written);

    // Отправляет байты принтеру «как есть» (тип данных RAW), в обход графического драйвера.
    public static string Send(string printer, byte[] data, string docName)
    {
        IntPtr handle;
        if (!OpenPrinter(printer, out handle, IntPtr.Zero))
            return "Не удалось открыть принтер \"" + printer + "\" (код " + Marshal.GetLastWin32Error() + "). Проверьте имя.";

        try
        {
            DOCINFO info = new DOCINFO();
            info.pDocName = docName;
            info.pDataType = "RAW";
            if (!StartDocPrinter(handle, 1, info))
                return "Принтер не принял задание (код " + Marshal.GetLastWin32Error() + ").";
            try
            {
                if (!StartPagePrinter(handle))
                    return "Принтер не начал страницу (код " + Marshal.GetLastWin32Error() + ").";
                int written;
                bool ok = WritePrinter(handle, data, data.Length, out written);
                EndPagePrinter(handle);
                if (!ok || written != data.Length)
                    return "Не удалось передать данные принтеру (код " + Marshal.GetLastWin32Error() + ").";
            }
            finally
            {
                EndDocPrinter(handle);
            }
            return null;
        }
        finally
        {
            ClosePrinter(handle);
        }
    }
}
'@
}

function Resolve-PrinterName {
    if ($Printer) { return $Printer }
    $default = Get-CimInstance -ClassName Win32_Printer | Where-Object { $_.Default } | Select-Object -First 1
    if (-not $default) { throw 'Принтер по умолчанию не найден. Укажите имя: -Printer "Имя принтера".' }
    return $default.Name
}

function ConvertTo-EscPos([string]$text) {
    $encoding = [System.Text.Encoding]::GetEncoding($CodePage)
    $clean = ($text -replace "`r`n", "`n") -replace "`r", "`n"
    $stream = New-Object System.IO.MemoryStream
    $write = { param([byte[]]$bytes) $stream.Write($bytes, 0, $bytes.Length) }

    & $write ([byte[]](0x1B, 0x40))                 # ESC @        сброс принтера
    if (-not $KeepChineseMode) {
        # FS .   выключает режим китайских иероглифов. Китайские принтеры включают его по умолчанию,
        # и тогда пары русских байт склеиваются в иероглифы («печатает по-китайски»).
        & $write ([byte[]](0x1C, 0x2E))
    }
    & $write ([byte[]](0x1B, 0x74, $EscTable))      # ESC t n      кодовая таблица (кириллица)
    & $write ($encoding.GetBytes($clean))
    & $write ([byte[]](0x0A))
    & $write ([byte[]](0x1B, 0x64, $FeedLines))     # ESC d n      протянуть n строк
    if (-not $NoCut) {
        & $write ([byte[]](0x1D, 0x56, 0x42, 0x00)) # GS V 66 0    отрезать
    }
    return , $stream.ToArray()
}

function Invoke-Print([string]$text) {
    $bytes = ConvertTo-EscPos $text
    if ($DumpTo) {
        [System.IO.File]::WriteAllBytes($DumpTo, $bytes)
        return $bytes.Length
    }
    $error = [KampaRawPrinter]::Send($script:PrinterName, $bytes, 'KAMPA чек')
    if ($error) { throw $error }
    return $bytes.Length
}

function Get-TestReceipt {
    $width = 42
    $ruler = ('1234567890' * 5).Substring(0, $width)
    $title = 'ТЕСТ ПЕЧАТИ'
    $ok = 'Принтер работает'
    return (@(
        $title.PadLeft([int](($width + $title.Length) / 2)),
        ('=' * $width),
        $ruler,
        (Get-Date -Format 'dd.MM.yyyy HH:mm'),
        ('-' * $width),
        $ok.PadLeft([int](($width + $ok.Length) / 2))
    ) -join "`n")
}

# ---------------------------------------------------------------------------------------------

if ($DumpTo) {
    $script:PrinterName = '(файл)'
} else {
    $script:PrinterName = Resolve-PrinterName
}

if ($Test) {
    $size = Invoke-Print (Get-TestReceipt)
    Write-Host "Тестовый чек отправлен ($size байт) на: $script:PrinterName"
    exit 0
}

if ($script:PrinterName -match 'PDF|OneNote|XPS|Fax') {
    Write-Warning "Принтер по умолчанию - виртуальный ($script:PrinterName). Укажите кассовый: -Printer ""Имя"""
}

# --- минимальный HTTP-сервер на сокетах: не требует прав администратора (в отличие от HttpListener)

function Read-HttpRequest([System.Net.Sockets.NetworkStream]$stream) {
    $buffer = New-Object byte[] 4096
    $data = New-Object System.IO.MemoryStream
    $headerEnd = -1

    while ($headerEnd -lt 0) {
        $read = $stream.Read($buffer, 0, $buffer.Length)
        if ($read -le 0) { return $null }
        $data.Write($buffer, 0, $read)
        if ($data.Length -gt 32768) { throw 'Слишком длинные заголовки.' }
        $text = [System.Text.Encoding]::ASCII.GetString($data.ToArray())
        $headerEnd = $text.IndexOf("`r`n`r`n")
    }

    $all = $data.ToArray()
    $head = [System.Text.Encoding]::ASCII.GetString($all, 0, $headerEnd)
    $lines = $head -split "`r`n"
    $parts = $lines[0] -split ' '
    $headers = @{}
    foreach ($line in $lines[1..($lines.Length - 1)]) {
        $i = $line.IndexOf(':')
        if ($i -gt 0) { $headers[$line.Substring(0, $i).Trim().ToLowerInvariant()] = $line.Substring($i + 1).Trim() }
    }

    $length = 0
    if ($headers.ContainsKey('content-length')) { [void][int]::TryParse($headers['content-length'], [ref]$length) }
    if ($length -gt $MaxBodyBytes) { return @{ Method = $parts[0]; Path = $parts[1]; Headers = $headers; Body = $null; TooLarge = $true } }

    $bodyStart = $headerEnd + 4
    $body = New-Object System.IO.MemoryStream
    if ($all.Length -gt $bodyStart) { $body.Write($all, $bodyStart, $all.Length - $bodyStart) }
    while ($body.Length -lt $length) {
        $read = $stream.Read($buffer, 0, $buffer.Length)
        if ($read -le 0) { break }
        $body.Write($buffer, 0, $read)
    }

    return @{
        Method = $parts[0]; Path = ($parts[1] -split '\?')[0]; Headers = $headers
        Body = [System.Text.Encoding]::UTF8.GetString($body.ToArray()); TooLarge = $false
    }
}

function Send-HttpResponse($stream, [int]$status, $payload, [string]$origin) {
    $reasons = @{ 200 = 'OK'; 204 = 'No Content'; 400 = 'Bad Request'; 403 = 'Forbidden'; 404 = 'Not Found'; 413 = 'Payload Too Large'; 500 = 'Internal Server Error' }
    $json = if ($null -ne $payload) { $payload | ConvertTo-Json -Compress } else { '' }
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)

    $head = "HTTP/1.1 $status $($reasons[$status])`r`n"
    if ($origin -and ($AllowedOrigins -contains $origin)) {
        $head += "Access-Control-Allow-Origin: $origin`r`n"
        $head += "Access-Control-Allow-Methods: GET, POST, OPTIONS`r`n"
        $head += "Access-Control-Allow-Headers: Content-Type, X-Kampa-Print`r`n"
        # Chrome просит это разрешение, когда публичный сайт обращается к программе на этом компьютере.
        $head += "Access-Control-Allow-Private-Network: true`r`n"
        $head += "Access-Control-Max-Age: 600`r`n"
        $head += "Vary: Origin`r`n"
    }
    $head += "Content-Type: application/json; charset=utf-8`r`nContent-Length: $($bytes.Length)`r`nConnection: close`r`n`r`n"

    $headBytes = [System.Text.Encoding]::ASCII.GetBytes($head)
    $stream.Write($headBytes, 0, $headBytes.Length)
    if ($bytes.Length -gt 0) { $stream.Write($bytes, 0, $bytes.Length) }
    $stream.Flush()
}

function Handle-Connection($client) {
    $client.ReceiveTimeout = 5000
    $client.SendTimeout = 5000
    $stream = $client.GetStream()
    try {
        $request = Read-HttpRequest $stream
        if ($null -eq $request) { return }

        $origin = $request.Headers['origin']
        $originAllowed = [bool]($origin -and ($AllowedOrigins -contains $origin))

        if ($request.Method -eq 'OPTIONS') {
            if ($originAllowed) { Send-HttpResponse $stream 204 $null $origin } else { Send-HttpResponse $stream 403 @{ error = 'Сайт не разрешён.' } $origin }
            return
        }

        if ($request.Method -eq 'GET' -and $request.Path -eq '/health') {
            Send-HttpResponse $stream 200 @{ ok = $true; printer = $script:PrinterName; version = $AgentVersion } $origin
            return
        }

        if ($request.Method -eq 'POST' -and $request.Path -eq '/print') {
            if (-not $originAllowed -or $request.Headers['x-kampa-print'] -ne '1') {
                Send-HttpResponse $stream 403 @{ error = 'Запрос не разрешён.' } $origin
                return
            }
            if ($request.TooLarge) { Send-HttpResponse $stream 413 @{ error = 'Слишком большой чек.' } $origin; return }

            $text = $null
            try { $text = ($request.Body | ConvertFrom-Json).text } catch { }
            if (($text -isnot [string]) -or [string]::IsNullOrWhiteSpace($text) -or $text.Length -gt $MaxTextChars) {
                Send-HttpResponse $stream 400 @{ error = 'Нужен JSON {"text": "..."} с текстом чека.' } $origin
                return
            }

            try {
                $size = Invoke-Print $text
                Write-Host ("{0:HH:mm:ss} напечатано: {1} байт" -f (Get-Date), $size)
                Send-HttpResponse $stream 200 @{ ok = $true; bytes = $size } $origin
            } catch {
                Write-Warning $_.ToString()
                Send-HttpResponse $stream 500 @{ error = $_.ToString() } $origin
            }
            return
        }

        Send-HttpResponse $stream 404 @{ error = 'Не найдено.' } $origin
    } finally {
        $stream.Close()
        $client.Close()
    }
}

$listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $Port)
try {
    $listener.Start()
} catch {
    Write-Error "Порт $Port занят. Агент уже запущен? Закройте его окно или укажите другой порт: -Port 9102"
    exit 1
}

Write-Host "Агент печати КАМПА $AgentVersion запущен: http://127.0.0.1:$Port"
Write-Host "Принтер: $script:PrinterName   Кодировка: CP$CodePage (ESC t $EscTable)"
Write-Host 'Не закрывайте это окно. Для остановки нажмите Ctrl+C.'

while ($true) {
    $client = $listener.AcceptTcpClient()
    try { Handle-Connection $client } catch { Write-Warning ("Ошибка запроса: {0}" -f $_) }
}
