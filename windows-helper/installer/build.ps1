#Requires -Version 5.1
<#
.SYNOPSIS
  Publishes a self-contained QuickScribe Overlay and builds a per-user installer.

.DESCRIPTION
  Version comes from QuickScribe.Overlay.csproj <Version> unless -Version is passed.
  That value is stamped into the assembly, which AppConfig.AppVersion reads.

  Output:
    installer\dist\QuickScribeMedicalHelper-Setup-<version>.exe  (Inno Setup, preferred)
    installer\dist\QuickScribeMedicalHelper-Portable-<version>.zip (always)

  The Setup.exe needs no .NET install on the target PC (self-contained win-x64).

  Signing (optional). Certificate material is never stored in this script.
    -SignThumbprint or QUICKSCRIBE_SIGN_THUMBPRINT
    -AzureSignDlib and -AzureSignMetadata, or QUICKSCRIBE_AZURE_SIGN_DLIB and QUICKSCRIBE_AZURE_SIGN_METADATA
    -TimestampUrl or QUICKSCRIBE_TIMESTAMP_URL (RFC 3161). Defaults to a public timestamp server.
  If none of that is set, signing is skipped with a warning.
#>
param(
    [string]$Version = "",
    [string]$SignThumbprint = "",
    [string]$AzureSignDlib = "",
    [string]$AzureSignMetadata = "",
    [string]$TimestampUrl = "",
    [switch]$SkipInno
)

$ErrorActionPreference = "Stop"
# .../windows-helper/installer → helper root is parent
$HelperRoot = Split-Path $PSScriptRoot -Parent
$Proj = Join-Path $HelperRoot "QuickScribe.Overlay\QuickScribe.Overlay.csproj"
$PublishDir = Join-Path $PSScriptRoot "publish"
$DistDir = Join-Path $PSScriptRoot "dist"

if (-not (Test-Path $Proj)) {
    throw "Project not found: $Proj"
}

function Get-CsprojVersion([string]$ProjectPath) {
    [xml]$xml = Get-Content -LiteralPath $ProjectPath -Raw
    $node = $xml.SelectSingleNode("//Version")
    if (-not $node -or [string]::IsNullOrWhiteSpace($node.InnerText)) {
        throw "No <Version> element in $ProjectPath"
    }
    return $node.InnerText.Trim()
}

function Resolve-FirstNonEmpty([string[]]$Values) {
    foreach ($value in $Values) {
        if (-not [string]::IsNullOrWhiteSpace($value)) { return $value.Trim() }
    }
    return ""
}

function Find-SignTool {
    $cmd = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $roots = @(
        "${env:ProgramFiles(x86)}\Windows Kits\10\bin",
        "$env:ProgramFiles\Windows Kits\10\bin"
    )
    foreach ($root in $roots) {
        if (-not (Test-Path $root)) { continue }
        $hit = Get-ChildItem $root -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match '\\x64\\signtool.exe$' } |
            Sort-Object FullName -Descending |
            Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    return $null
}

if ([string]::IsNullOrWhiteSpace($Version)) {
    $Version = Get-CsprojVersion $Proj
    Write-Host "Version: $Version (QuickScribe.Overlay.csproj)" -ForegroundColor Cyan
} else {
    $Version = $Version.Trim()
    Write-Host "Version: $Version (-Version override, stamped into the assembly)" -ForegroundColor Cyan
}

$SignThumbprint = Resolve-FirstNonEmpty @($SignThumbprint, [Environment]::GetEnvironmentVariable("QUICKSCRIBE_SIGN_THUMBPRINT"))
$AzureSignDlib = Resolve-FirstNonEmpty @($AzureSignDlib, [Environment]::GetEnvironmentVariable("QUICKSCRIBE_AZURE_SIGN_DLIB"))
$AzureSignMetadata = Resolve-FirstNonEmpty @($AzureSignMetadata, [Environment]::GetEnvironmentVariable("QUICKSCRIBE_AZURE_SIGN_METADATA"))
$TimestampUrl = Resolve-FirstNonEmpty @($TimestampUrl, [Environment]::GetEnvironmentVariable("QUICKSCRIBE_TIMESTAMP_URL"))

$SignMode = "none"
if (-not [string]::IsNullOrWhiteSpace($SignThumbprint)) {
    $SignMode = "thumbprint"
} elseif (-not [string]::IsNullOrWhiteSpace($AzureSignDlib) -or -not [string]::IsNullOrWhiteSpace($AzureSignMetadata)) {
    if ([string]::IsNullOrWhiteSpace($AzureSignDlib) -or [string]::IsNullOrWhiteSpace($AzureSignMetadata)) {
        throw "Azure Trusted Signing needs both the dlib path and the metadata json (parameters or QUICKSCRIBE_AZURE_SIGN_DLIB and QUICKSCRIBE_AZURE_SIGN_METADATA)."
    }
    $SignMode = "azure"
}

if ([string]::IsNullOrWhiteSpace($TimestampUrl)) {
    $TimestampUrl = $(if ($SignMode -eq "azure") { "http://timestamp.acs.microsoft.com" } else { "http://timestamp.digicert.com" })
}

$SignTool = $null
if ($SignMode -eq "none") {
    Write-Host "==> Signing skipped: no certificate thumbprint or Azure Trusted Signing config." -ForegroundColor Yellow
} else {
    $SignTool = Find-SignTool
    if (-not $SignTool) { throw "signtool.exe not found. Install the Windows SDK signing tools." }
    Write-Host "==> Code signing enabled ($SignMode), timestamp $TimestampUrl" -ForegroundColor Cyan
}

function Invoke-AuthenticodeSign([string]$FilePath) {
    if ($SignMode -eq "thumbprint") {
        & $SignTool sign /fd SHA256 /tr $TimestampUrl /td SHA256 /sha1 $SignThumbprint $FilePath
    } else {
        & $SignTool sign /fd SHA256 /tr $TimestampUrl /td SHA256 /dlib $AzureSignDlib /dmdf $AzureSignMetadata $FilePath
    }
    if ($LASTEXITCODE -ne 0) { throw "signtool sign failed ($LASTEXITCODE): $FilePath" }
}

function Invoke-AuthenticodeVerify([string]$FilePath) {
    & $SignTool verify /pa $FilePath
    if ($LASTEXITCODE -ne 0) { throw "signtool verify /pa failed ($LASTEXITCODE): $FilePath" }
}

Write-Host "==> Building icons from the site favicon..." -ForegroundColor Cyan
Add-Type -AssemblyName System.Drawing
$faviconPath = Join-Path (Split-Path $HelperRoot -Parent) "static\images\favicon.png"
if (-not (Test-Path $faviconPath)) { throw "Favicon not found: $faviconPath" }
$src = [System.Drawing.Image]::FromFile($faviconPath)
try {
    function Save-PngBytes([int]$Size) {
        $bmp = New-Object System.Drawing.Bitmap $Size, $Size
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality
        $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
        $g.Clear([System.Drawing.Color]::Transparent)
        $g.DrawImage($src, 0, 0, $Size, $Size)
        $g.Dispose()
        $ms = New-Object System.IO.MemoryStream
        $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
        $bmp.Dispose()
        $bytes = $ms.ToArray()
        $ms.Dispose()
        return ,$bytes
    }

    $iconSizes = @(16, 32, 48, 256)
    $pngs = New-Object System.Collections.Generic.List[byte[]]
    foreach ($size in $iconSizes) { [void]$pngs.Add((Save-PngBytes $size)) }
    $icoPath = Join-Path $HelperRoot "QuickScribe.Overlay\Assets\favicon.ico"
    $fs = [System.IO.File]::Create($icoPath)
    $bw = New-Object System.IO.BinaryWriter $fs
    $bw.Write([uint16]0)
    $bw.Write([uint16]1)
    $bw.Write([uint16]$pngs.Count)
    $imageOffset = 6 + (16 * $pngs.Count)
    for ($i = 0; $i -lt $pngs.Count; $i++) {
        $dim = [byte]$(if ($iconSizes[$i] -ge 256) { 0 } else { $iconSizes[$i] })
        $bw.Write($dim)
        $bw.Write($dim)
        $bw.Write([byte]0)
        $bw.Write([byte]0)
        $bw.Write([uint16]1)
        $bw.Write([uint16]32)
        $bw.Write([uint32]$pngs[$i].Length)
        $bw.Write([uint32]$imageOffset)
        $imageOffset += $pngs[$i].Length
    }
    foreach ($png in $pngs) { $bw.Write($png) }
    $bw.Dispose()
    $fs.Dispose()

    $wizard = New-Object System.Drawing.Bitmap 240, 459
    $wg = [System.Drawing.Graphics]::FromImage($wizard)
    $wg.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality
    $wg.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $wg.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
    $wg.Clear([System.Drawing.Color]::White)
    $logo = 168
    $wg.DrawImage($src, [single]((240 - $logo) / 2), [single]((459 - $logo) / 2), [single]$logo, [single]$logo)
    $wg.Dispose()
    $wizardPath = Join-Path $PSScriptRoot "wizard-logo.png"
    $wizard.Save($wizardPath, [System.Drawing.Imaging.ImageFormat]::Png)
    $wizard.Dispose()
} finally {
    $src.Dispose()
}

Write-Host "==> Publishing self-contained win-x64 (v$Version)..." -ForegroundColor Cyan
if (Test-Path $PublishDir) { Remove-Item $PublishDir -Recurse -Force }
New-Item -ItemType Directory -Path $PublishDir | Out-Null
New-Item -ItemType Directory -Path $DistDir -Force | Out-Null

dotnet publish $Proj `
    -c Release `
    -r win-x64 `
    --self-contained true `
    -p:PublishSingleFile=true `
    -p:IncludeNativeLibrariesForSelfExtract=true `
    -p:EnableCompressionInSingleFile=true `
    -p:DebugType=None `
    -p:DebugSymbols=false `
    -p:Version=$Version `
    -p:AssemblyVersion="$Version.0" `
    -p:FileVersion="$Version.0" `
    -o $PublishDir

if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed" }

$exe = Join-Path $PublishDir "QuickScribe.Overlay.exe"
if (-not (Test-Path $exe)) { throw "Published exe missing: $exe" }

if ($SignMode -ne "none") {
    Write-Host "==> Signing $exe" -ForegroundColor Cyan
    Invoke-AuthenticodeSign $exe
}

$portableZip = Join-Path $DistDir "QuickScribeMedicalHelper-Portable-$Version.zip"
if (Test-Path $portableZip) { Remove-Item $portableZip -Force }
Write-Host "==> Portable zip: $portableZip" -ForegroundColor Cyan
Compress-Archive -Path (Join-Path $PublishDir "*") -DestinationPath $portableZip -Force

# Patch Inno version line for this build
$issPath = Join-Path $PSScriptRoot "QuickScribeOverlay.iss"
$iss = Get-Content $issPath -Raw
$iss = [regex]::Replace($iss, '#define MyAppVersion ".*?"', "#define MyAppVersion `"$Version`"")
Set-Content -Path $issPath -Value $iss -Encoding UTF8

function Find-ISCC {
    $candidates = @(
        "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "${env:LOCALAPPDATA}\Programs\Inno Setup 7\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 7\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 7\ISCC.exe"
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { return $c }
    }
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

$setupExe = $null
if (-not $SkipInno) {
    $iscc = Find-ISCC
    if (-not $iscc) {
        Write-Host "==> Inno Setup not found - trying winget install..." -ForegroundColor Yellow
        try {
            winget install --id JRSoftware.InnoSetup -e --accept-package-agreements --accept-source-agreements
        } catch {
            Write-Host "winget install failed: $_" -ForegroundColor Yellow
        }
        $iscc = Find-ISCC
    }

    if ($iscc) {
        Write-Host "==> Building Setup.exe with $iscc" -ForegroundColor Cyan
        Push-Location $PSScriptRoot
        try {
            & $iscc $issPath
            if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }
        } finally {
            Pop-Location
        }
        $setupExe = Join-Path $DistDir "QuickScribeMedicalHelper-Setup-$Version.exe"
        if (-not (Test-Path $setupExe)) {
            $setupExe = Get-ChildItem $DistDir -Filter "QuickScribeMedicalHelper-Setup-*.exe" |
                Sort-Object LastWriteTime -Descending |
                Select-Object -First 1 -ExpandProperty FullName
        }
        if ($SignMode -ne "none") {
            if (-not $setupExe -or -not (Test-Path $setupExe)) { throw "Setup.exe missing, cannot sign" }
            Write-Host "==> Signing $setupExe" -ForegroundColor Cyan
            Invoke-AuthenticodeSign $setupExe
        }
    } else {
        Write-Host "==> Inno Setup unavailable - portable zip only." -ForegroundColor Yellow
        Write-Host "    Install Inno Setup 6, then re-run: .\windows-helper\installer\build.ps1" -ForegroundColor Yellow
    }
}

if ($SignMode -ne "none") {
    Write-Host "==> Verifying signatures" -ForegroundColor Cyan
    Invoke-AuthenticodeVerify $exe
    if (-not $SkipInno) {
        if (-not $setupExe -or -not (Test-Path $setupExe)) { throw "Setup.exe missing, cannot verify" }
        Invoke-AuthenticodeVerify $setupExe
    }
}

Write-Host ""
Write-Host "Done." -ForegroundColor Green
Write-Host "  Portable: $portableZip"
if ($setupExe -and (Test-Path $setupExe)) {
    $setupHash = Get-FileHash -Algorithm SHA256 -LiteralPath $setupExe
    Write-Host "  Setup:    $setupExe"
    Write-Host "  SHA-256:  $($setupHash.Hash)"
    Write-Host ""
    Write-Host "Copy Setup.exe to another PC and double-click (no admin, no .NET install)."
} else {
    Write-Host ""
    Write-Host "Copy the zip, extract, run QuickScribe.Overlay.exe - or install Inno and rebuild for Setup.exe."
}
