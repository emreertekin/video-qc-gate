# Windows OCR (offline) for frame images. Usage: powershell -File ocr_frames.ps1  -Images a.png,b.png
# Prints one line per image:  <path>\t<recognised text, newlines -> ' | '>
param([Parameter(Mandatory = $true)][string[]]$Images)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8  # Python reads utf-8; without this non-ASCII letters become U+FFFD
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$Images = @($Images | ForEach-Object { $_ -split ',' })
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()  # uses the Windows user-profile OCR language
foreach ($img in $Images) {
    try {
        $f = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync((Resolve-Path $img).Path)) ([Windows.Storage.StorageFile])
        $s = Await ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $d = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $b = Await ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $r = Await ($engine.RecognizeAsync($b)) ([Windows.Media.Ocr.OcrResult])
        $txt = ($r.Lines | ForEach-Object { $_.Text }) -join ' | '
        "$img`t$txt"
    } catch { "$img`tERROR: $($_.Exception.Message)" }
}
