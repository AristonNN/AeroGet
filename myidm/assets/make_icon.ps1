# Generates the AeroGet icon source PNGs (1024 master + app/extension sizes).
# Requires Windows PowerShell / pwsh with System.Drawing.
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing

$assets = Split-Path -Parent $MyInvocation.MyCommand.Path
$extIcons = Join-Path (Split-Path -Parent $assets) "extension\icons"
New-Item -ItemType Directory -Force -Path $assets | Out-Null
New-Item -ItemType Directory -Force -Path $extIcons | Out-Null

function New-RoundRect([float]$x, [float]$y, [float]$w, [float]$h, [float]$r) {
    $p = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = 2 * $r
    $p.AddArc($x, $y, $d, $d, 180, 90)
    $p.AddArc($x + $w - $d, $y, $d, $d, 270, 90)
    $p.AddArc($x + $w - $d, $y + $h - $d, $d, $d, 0, 90)
    $p.AddArc($x, $y + $h - $d, $d, $d, 90, 90)
    $p.CloseFigure()
    return $p
}

$S = 1024
$bmp = New-Object System.Drawing.Bitmap($S, $S, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
$g.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighQuality
$g.Clear([System.Drawing.Color]::Transparent)

$card = New-RoundRect 64 64 896 896 210
$c1 = [System.Drawing.Color]::FromArgb(255, 38, 110, 255)
$c2 = [System.Drawing.Color]::FromArgb(255, 0, 198, 235)
$grad = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
    (New-Object System.Drawing.Point(64, 64)),
    (New-Object System.Drawing.Point(960, 960)),
    $c1, $c2)
$g.FillPath($grad, $card)

# soft top-left highlight
$hl = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(16, 255, 255, 255))
$g.FillEllipse($hl, 130, 90, 470, 320)

# subtle inner border
$border = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(70, 255, 255, 255), 10)
$border.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round
$g.DrawPath($border, $card)

# letter A
$white = [System.Drawing.Color]::White
$pen = New-Object System.Drawing.Pen($white, 104)
$pen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
$pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
$pen.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round
$g.DrawLine($pen, 512, 300, 286, 742)
$g.DrawLine($pen, 512, 300, 738, 742)

# download arrow in the middle of A
$shaftPen = New-Object System.Drawing.Pen($white, 64)
$shaftPen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
$shaftPen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
$g.DrawLine($shaftPen, 512, 430, 512, 610)
$head = New-Object System.Drawing.Drawing2D.GraphicsPath
$head.AddPolygon(@(
    (New-Object System.Drawing.Point(426, 584)),
    (New-Object System.Drawing.Point(598, 584)),
    (New-Object System.Drawing.Point(512, 706))
))
$g.FillPath((New-Object System.Drawing.SolidBrush($white)), $head)

$bmp.Save((Join-Path $assets "aeroget-1024.png"), [System.Drawing.Imaging.ImageFormat]::Png)

function Save-Scaled([string]$path, [int]$size) {
    $dst = New-Object System.Drawing.Bitmap($size, $size, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $dg = [System.Drawing.Graphics]::FromImage($dst)
    $dg.CompositingMode = [System.Drawing.Drawing2D.CompositingMode]::SourceCopy
    $dg.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $dg.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality
    $dg.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
    $dg.DrawImage($bmp, 0, 0, $size, $size)
    $dst.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
    $dg.Dispose()
    $dst.Dispose()
}

foreach ($n in 16, 24, 32, 48, 64, 128, 256) {
    Save-Scaled (Join-Path $assets "aeroget-$n.png") $n
}
foreach ($n in 16, 32, 48, 128) {
    Save-Scaled (Join-Path $extIcons "icon$n.png") $n
}

$g.Dispose()
$bmp.Dispose()
Write-Output "icons generated: $assets and $extIcons"
