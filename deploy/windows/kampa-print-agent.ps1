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
    [string]$DumpTo = '',

    # --- Этикетки со штрихкодом (принтер этикеток, язык TSPL; например Xprinter XP-350B) ---
    # Имя принтера этикеток в Windows. Пусто — печать этикеток отключена.
    [string]$LabelPrinter = '',
    [double]$LabelWidthMm = 58,
    [double]$LabelHeightMm = 30,
    [double]$LabelGapMm = 2,
    # Сдвиг рисунка по вертикали, мм: плюс — ниже, минус — выше (если печать не по центру наклейки).
    [double]$LabelShiftMm = 0,
    [int]$LabelDpi = 203,
    [int]$LabelDensity = 8,
    [int]$LabelDirection = 1,
    # Если этикетка печатается «негативом» (чёрный фон), добавьте этот ключ.
    [switch]$InvertBitmap,
    # Калибровка: принтер сам прогоняет ленту и находит промежутки между наклейками (TSPL GAPDETECT).
    # Нужна один раз после смены рулона/размера, если печать «съезжает» на две наклейки.
    [switch]$LabelCalibrate,
    # Напечатать пробную этикетку и выйти.
    [switch]$LabelTest,
    # Сохранить картинку этикетки в PNG (проверка вида без печати).
    [string]$PreviewTo = '',
    # Дополнительные сайты, которым можно печатать (например, свой адрес сервера в десктоп-приложении).
    [string[]]$ExtraOrigins = @()
)

$ErrorActionPreference = 'Stop'
$AgentVersion = '1.1'
$MaxBodyBytes = 65536
$MaxTextChars = 20000
$AllowedOrigins = @('https://pos.bsc.kg', 'http://localhost:3000', 'http://127.0.0.1:3000')
$AllowedOrigins += @($ExtraOrigins | Where-Object { $_ -match '^https?://[^/\s]+$' })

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

if (-not ('KampaLabelPack' -as [type])) {
    Add-Type -TypeDefinition @'
public static class KampaLabelPack
{
    // Пакует 32-битный растр (BGRA) в 1 бит на точку для команды BITMAP принтера этикеток TSPL:
    // 0 - чёрная точка, 1 - белая. Строка дополняется до целого байта белыми битами.
    public static byte[] Pack(byte[] bgra, int width, int height, int stride, bool invert)
    {
        int rowBytes = (width + 7) / 8;
        byte[] result = new byte[rowBytes * height];
        for (int y = 0; y < height; y++)
        {
            for (int x = 0; x < rowBytes * 8; x++)
            {
                bool black = false;
                if (x < width)
                {
                    int i = y * stride + x * 4;
                    int luminance = (bgra[i] * 29 + bgra[i + 1] * 150 + bgra[i + 2] * 77) >> 8;
                    black = luminance < 128;
                    if (invert) black = !black;
                }
                if (!black) result[y * rowBytes + (x >> 3)] |= (byte)(0x80 >> (x & 7));
            }
        }
        return result;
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

# --- Этикетки со штрихкодом ---------------------------------------------------------------------

$script:EanL = @('0001101','0011001','0010011','0111101','0100011','0110001','0101111','0111011','0110111','0001011')
$script:EanG = @('0100111','0110011','0011011','0100001','0011101','0111001','0000101','0010001','0001001','0010111')
$script:EanR = @('1110010','1100110','1101100','1000010','1011100','1001110','1010000','1000100','1001000','1110100')
$script:EanParity = @('LLLLLL','LLGLGG','LLGGLG','LLGGGL','LGLLGG','LGGLLG','LGGGLL','LGLGLG','LGLGGL','LGGLGL')

# Верный ли EAN-13: 13 цифр и правильная контрольная цифра.
function Test-Ean13([string]$code) {
    if ($code -notmatch '^\d{13}$') { return $false }
    $sum = 0
    for ($i = 0; $i -lt 12; $i++) { $sum += [int][string]$code[$i] * $(if ($i % 2) { 3 } else { 1 }) }
    return (((10 - ($sum % 10)) % 10) -eq [int][string]$code[12])
}

# 95 модулей EAN-13 строкой из 0 и 1 (1 - чёрная полоса).
function Get-EanModules([string]$code) {
    $parity = $script:EanParity[[int][string]$code[0]]
    $bits = '101'
    for ($i = 1; $i -le 6; $i++) {
        $digit = [int][string]$code[$i]
        $bits += $(if ($parity[$i - 1] -eq 'L') { $script:EanL[$digit] } else { $script:EanG[$digit] })
    }
    $bits += '01010'
    for ($i = 7; $i -le 12; $i++) { $bits += $script:EanR[[int][string]$code[$i]] }
    return $bits + '101'
}

# Разбивает текст на строки по ширине, лишнее обрезает многоточием.
function Split-LabelText($graphics, [string]$text, $font, [int]$maxWidth, [int]$maxLines) {
    $lines = New-Object System.Collections.Generic.List[string]
    $current = ''
    foreach ($word in ($text -split '\s+' | Where-Object { $_ })) {
        $candidate = $(if ($current) { "$current $word" } else { $word })
        if ($graphics.MeasureString($candidate, $font).Width -le $maxWidth) { $current = $candidate; continue }
        if ($current) { $lines.Add($current) }
        $current = $word
        # слово длиннее строки — режем по символам
        while ($graphics.MeasureString($current, $font).Width -gt $maxWidth -and $current.Length -gt 1) {
            $cut = $current.Length - 1
            while ($cut -gt 1 -and $graphics.MeasureString($current.Substring(0, $cut), $font).Width -gt $maxWidth) { $cut-- }
            $lines.Add($current.Substring(0, $cut)); $current = $current.Substring($cut)
        }
    }
    if ($current) { $lines.Add($current) }
    if ($lines.Count -gt $maxLines) {
        $kept = $lines.GetRange(0, $maxLines)
        $last = $kept[$maxLines - 1]
        while ($last.Length -gt 1 -and $graphics.MeasureString("$last…", $font).Width -gt $maxWidth) { $last = $last.Substring(0, $last.Length - 1) }
        $kept[$maxLines - 1] = "$last…"
        return $kept
    }
    return $lines
}

# Форматирует цену: 1450 -> «1 450», 99.5 -> «99.5».
function Format-LabelPrice([string]$price) {
    $text = ($price -replace ',', '.').Trim()
    if ($text -notmatch '^\d+(\.\d{1,2})?$') { return $price.Trim() }
    $parts = $text.Split('.')
    $int = [string]([System.Numerics.BigInteger]::Parse($parts[0]))
    $grouped = [regex]::Replace($int, '\B(?=(\d{3})+(?!\d))', ' ')
    if ($parts.Length -gt 1 -and $parts[1] -notmatch '^0+$') { return "$grouped.$($parts[1])" }
    return $grouped
}

# Рисует этикетку и возвращает растр: @{ WidthPx; HeightPx; Packed; Bitmap }.
function New-LabelRaster($label) {
    Add-Type -AssemblyName System.Drawing
    $dotsPerMm = $LabelDpi / 25.4
    $w = [int][Math]::Round($LabelWidthMm * $dotsPerMm)
    $h = [int][Math]::Round($LabelHeightMm * $dotsPerMm)
    $margin = [int][Math]::Round(1.5 * $dotsPerMm)

    $bmp = New-Object System.Drawing.Bitmap($w, $h, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.Clear([System.Drawing.Color]::White)
    # Без сглаживания: принтер печатает только чёрные и белые точки, серые края дали бы «кашу».
    $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::SingleBitPerPixelGridFit
    $black = [System.Drawing.Brushes]::Black
    $format = New-Object System.Drawing.StringFormat
    $format.Alignment = [System.Drawing.StringAlignment]::Center

    $nameSize = [Math]::Max(9, [int]($h * 0.075))
    $nameFont = New-Object System.Drawing.Font('Arial', $nameSize, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    $y = $margin
    $lineHeight = [int]($nameSize * 1.2)
    foreach ($line in (Split-LabelText $g ([string]$label.name) $nameFont ($w - 2 * $margin) 2)) {
        $g.DrawString($line, $nameFont, $black, (New-Object System.Drawing.RectangleF(0, $y, $w, ($lineHeight + 4))), $format)
        $y += $lineHeight
    }

    $barcode = ([string]$label.barcode).Trim()
    $drawn = $false
    $digitsSize = [Math]::Max(8, [int]($h * 0.055))
    $digitsFont = New-Object System.Drawing.Font('Consolas', $digitsSize, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Pixel)
    $priceTop = $h - [int]($h * 0.27) - $margin

    if (Test-Ean13 $barcode) {
        $module = [Math]::Max(1, [int][Math]::Floor(($w - 2 * $margin) / 105))
        $bars = Get-EanModules $barcode
        $x0 = [int](($w - 95 * $module) / 2)
        $barTop = $y + [int]($h * 0.02)
        $barHeight = [Math]::Max(10, $priceTop - $barTop - $digitsSize - 6)
        for ($i = 0; $i -lt 95; $i++) {
            if ($bars[$i] -eq '1') { $g.FillRectangle($black, $x0 + $i * $module, $barTop, $module, $barHeight) }
        }
        $digits = "$($barcode[0])  $($barcode.Substring(1, 6))  $($barcode.Substring(7, 6))"
        $g.DrawString($digits, $digitsFont, $black, (New-Object System.Drawing.RectangleF(0, ($barTop + $barHeight + 1), $w, ($digitsSize + 6))), $format)
        $drawn = $true
    } elseif ($barcode) {
        # Не EAN-13 (чужой формат) — печатаем число текстом, чтобы этикетка не вышла пустой.
        $g.DrawString($barcode, $digitsFont, $black, (New-Object System.Drawing.RectangleF(0, ($y + 8), $w, ($digitsSize + 6))), $format)
    }

    $priceText = (Format-LabelPrice ([string]$label.price)) + ' ' + $(if ($label.currency) { [string]$label.currency } else { 'сом' })
    $priceSize = [Math]::Max(12, [int]($h * 0.2))
    $priceFont = New-Object System.Drawing.Font('Arial', $priceSize, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    while ($priceSize -gt 12 -and $g.MeasureString($priceText, $priceFont).Width -gt ($w - 2 * $margin)) {
        $priceSize -= 2
        $priceFont = New-Object System.Drawing.Font('Arial', $priceSize, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    }
    $g.DrawString($priceText, $priceFont, $black, (New-Object System.Drawing.RectangleF(0, $priceTop, $w, ($priceSize + 8))), $format)
    $g.Dispose()

    $rect = New-Object System.Drawing.Rectangle(0, 0, $w, $h)
    $data = $bmp.LockBits($rect, [System.Drawing.Imaging.ImageLockMode]::ReadOnly, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $raw = New-Object byte[] ($data.Stride * $h)
    [System.Runtime.InteropServices.Marshal]::Copy($data.Scan0, $raw, 0, $raw.Length)
    $bmp.UnlockBits($data)
    $packed = [KampaLabelPack]::Pack($raw, $w, $h, $data.Stride, [bool]$InvertBitmap)

    return @{ WidthPx = $w; HeightPx = $h; Packed = $packed; Bitmap = $bmp; BarcodeDrawn = $drawn }
}

# Команды TSPL: настройка этикетки, растр, печать нужного числа копий.
function ConvertTo-Tspl($label, [int]$copies) {
    $raster = New-LabelRaster $label
    if ($PreviewTo) { $raster.Bitmap.Save($PreviewTo, [System.Drawing.Imaging.ImageFormat]::Png) }
    $raster.Bitmap.Dispose()

    $ascii = [System.Text.Encoding]::ASCII
    $widthBytes = [int][Math]::Ceiling($raster.WidthPx / 8)
    $stream = New-Object System.IO.MemoryStream
    $head = "SIZE $LabelWidthMm mm,$LabelHeightMm mm`r`nGAP $LabelGapMm mm,0 mm`r`nDIRECTION $LabelDirection`r`nREFERENCE 0,0`r`nOFFSET 0 mm`r`nSHIFT $([int][Math]::Round($LabelShiftMm * $LabelDpi / 25.4))`r`nDENSITY $LabelDensity`r`nCLS`r`nBITMAP 0,0,$widthBytes,$($raster.HeightPx),0,"
    $headBytes = $ascii.GetBytes($head)
    $stream.Write($headBytes, 0, $headBytes.Length)
    $stream.Write($raster.Packed, 0, $raster.Packed.Length)
    $tail = $ascii.GetBytes("`r`nPRINT 1,$copies`r`n")
    $stream.Write($tail, 0, $tail.Length)
    return @{ Bytes = $stream.ToArray(); BarcodeDrawn = $raster.BarcodeDrawn }
}

function Invoke-LabelPrint($label, [int]$copies) {
    $tspl = ConvertTo-Tspl $label $copies
    if ($DumpTo) {
        [System.IO.File]::WriteAllBytes("$DumpTo.label", $tspl.Bytes)
    } elseif ($LabelPrinter) {
        $error = [KampaRawPrinter]::Send($LabelPrinter, $tspl.Bytes, 'KAMPA этикетка')
        if ($error) { throw $error }
    }
    return @{ bytes = $tspl.Bytes.Length; barcodeDrawn = $tspl.BarcodeDrawn }
}

# Проверка запроса на этикетку: возвращает текст ошибки или $null.
function Test-LabelRequest($label) {
    if ($null -eq $label -or $label -isnot [System.Management.Automation.PSCustomObject]) { return 'Нужен JSON с полями name, barcode, price.' }
    $name = [string]$label.name
    if ([string]::IsNullOrWhiteSpace($name) -or $name.Length -gt 120) { return 'Название обязательно и не длиннее 120 символов.' }
    $barcode = [string]$label.barcode
    if ($barcode -notmatch '^[0-9A-Za-z\-]{1,40}$') { return 'Штрихкод обязателен: только цифры и латинские буквы, до 40 знаков.' }
    $price = [string]$label.price
    if ([string]::IsNullOrWhiteSpace($price) -or $price.Length -gt 20) { return 'Цена обязательна и не длиннее 20 знаков.' }
    if ($null -ne $label.copies) {
        $n = 0
        if (-not [int]::TryParse([string]$label.copies, [ref]$n) -or $n -lt 1 -or $n -gt 200) { return 'Количество копий: от 1 до 200.' }
    }
    return $null
}

# ---------------------------------------------------------------------------------------------

if ($LabelCalibrate) {
    if (-not $LabelPrinter) { throw 'Укажите -LabelPrinter "Имя принтера этикеток".' }
    $calibrate = [System.Text.Encoding]::ASCII.GetBytes("SIZE $LabelWidthMm mm,$LabelHeightMm mm`r`nGAP $LabelGapMm mm,0 mm`r`nGAPDETECT`r`n")
    $sendError = [KampaRawPrinter]::Send($LabelPrinter, $calibrate, 'KAMPA калибровка')
    if ($sendError) { throw $sendError }
    Write-Host "Калибровка отправлена на $LabelPrinter ($LabelWidthMm x $LabelHeightMm мм). Принтер протянет несколько наклеек — это нормально."
    exit 0
}

if ($LabelTest) {
    $sample = [pscustomobject]@{ name = 'Футболка Basic Белый M'; price = '1450'; barcode = '2110000001360'; currency = 'сом' }
    $result = Invoke-LabelPrint $sample 1
    $where = $(if ($DumpTo) { "файл $DumpTo.label" } elseif ($LabelPrinter) { $LabelPrinter } else { 'никуда (только картинка)' })
    Write-Host "Пробная этикетка готова ($($result.bytes) байт): $where"
    if ($PreviewTo) { Write-Host "Картинка: $PreviewTo" }
    exit 0
}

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
    $reasons = @{ 200 = 'OK'; 204 = 'No Content'; 400 = 'Bad Request'; 403 = 'Forbidden'; 404 = 'Not Found'; 413 = 'Payload Too Large'; 500 = 'Internal Server Error'; 503 = 'Service Unavailable' }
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
            Send-HttpResponse $stream 200 @{ ok = $true; printer = $script:PrinterName; label_printer = $LabelPrinter; version = $AgentVersion } $origin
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

        if ($request.Method -eq 'POST' -and $request.Path -eq '/label') {
            if (-not $originAllowed -or $request.Headers['x-kampa-print'] -ne '1') {
                Send-HttpResponse $stream 403 @{ error = 'Запрос не разрешён.' } $origin
                return
            }
            if ($request.TooLarge) { Send-HttpResponse $stream 413 @{ error = 'Слишком большой запрос.' } $origin; return }
            if (-not $LabelPrinter -and -not $DumpTo) {
                Send-HttpResponse $stream 503 @{ error = 'Принтер этикеток не настроен: запустите агент с параметром -LabelPrinter "Имя принтера".' } $origin
                return
            }

            $label = $null
            try { $label = $request.Body | ConvertFrom-Json } catch { }
            $problem = Test-LabelRequest $label
            if ($problem) { Send-HttpResponse $stream 400 @{ error = $problem } $origin; return }

            $copies = 1
            if ($null -ne $label.copies) { $copies = [int]$label.copies }
            try {
                $result = Invoke-LabelPrint $label $copies
                Write-Host ("{0:HH:mm:ss} этикетка: {1} шт." -f (Get-Date), $copies)
                Send-HttpResponse $stream 200 @{ ok = $true; copies = $copies; barcode_drawn = $result.barcodeDrawn } $origin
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
if ($LabelPrinter) { Write-Host "Принтер этикеток: $LabelPrinter ($LabelWidthMm x $LabelHeightMm мм)" }
Write-Host 'Не закрывайте это окно. Для остановки нажмите Ctrl+C.'

while ($true) {
    $client = $listener.AcceptTcpClient()
    try { Handle-Connection $client } catch { Write-Warning ("Ошибка запроса: {0}" -f $_) }
}
