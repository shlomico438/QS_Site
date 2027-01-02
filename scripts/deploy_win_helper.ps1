# Build the Windows medical helper installer and upload it to R2.
# Credentials are read from .env. Secret values are never printed.
#
#   deploy_win_helper.bat
#   deploy_win_helper.bat 0.1.18
#   powershell -File scripts\deploy_win_helper.ps1 -DryRun
param(
    [string]$Version = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Proj = Join-Path $Root "windows-helper\QuickScribe.Overlay\QuickScribe.Overlay.csproj"
$Tests = Join-Path $Root "windows-helper\QuickScribe.Typing.Tests\QuickScribe.Typing.Tests.csproj"
$BuildScript = Join-Path $Root "windows-helper\installer\build.ps1"
$EnvFile = Join-Path $Root ".env"
$VersionUrl = "https://www.getquickscribe.com/download/medical-helper/version"
$DownloadUrl = "https://www.getquickscribe.com/download/medical-helper"

function Get-CsprojVersion([string]$ProjectPath) {
    [xml]$xml = Get-Content -LiteralPath $ProjectPath -Raw
    $node = $xml.SelectSingleNode("//Version")
    if (-not $node -or [string]::IsNullOrWhiteSpace($node.InnerText)) {
        throw "No <Version> element in $ProjectPath"
    }
    return $node.InnerText.Trim()
}

function Assert-HelperVersion([string]$Value) {
    if ($Value -notmatch '^\d+\.\d+\.\d+$') {
        throw "Version must look like 0.1.18"
    }
}

function Compare-HelperVersion([string]$Left, [string]$Right) {
    return ([version]"$Left.0").CompareTo([version]"$Right.0")
}

function Get-NextPatch([string]$Value) {
    $parts = $Value.Split('.')
    $parts[2] = ([int]$parts[2] + 1).ToString()
    return ($parts -join '.')
}

function Set-CsprojVersion([string]$ProjectPath, [string]$NewVersion) {
    $text = [System.IO.File]::ReadAllText($ProjectPath)
    $text = [regex]::Replace($text, '<Version>.*?</Version>', "<Version>$NewVersion</Version>")
    $text = [regex]::Replace($text, '<AssemblyVersion>.*?</AssemblyVersion>', "<AssemblyVersion>$NewVersion.0</AssemblyVersion>")
    $text = [regex]::Replace($text, '<FileVersion>.*?</FileVersion>', "<FileVersion>$NewVersion.0</FileVersion>")
    $utf8 = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($ProjectPath, $text, $utf8)
}

function Read-DotEnv([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) {
        throw ".env was not found"
    }
    $map = @{}
    Get-Content -LiteralPath $Path | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith('#') -or $line -notmatch '=') { return }
        $key, $value = $line.Split('=', 2)
        $map[$key.Trim()] = $value.Trim().Trim('"').Trim("'")
    }
    return $map
}

function Get-R2Settings {
    $map = Read-DotEnv $EnvFile
    $bucket = [string]$map['S3_BUCKET']
    $endpoint = [string]$map['S3_ENDPOINT_URL']
    if ([string]::IsNullOrWhiteSpace($endpoint)) {
        $endpoint = [string]$map['R2_ENDPOINT_URL']
    }
    $endpoint = $endpoint.Trim().TrimEnd('/')
    if ($bucket -and $endpoint.EndsWith('/' + $bucket)) {
        $endpoint = $endpoint.Substring(0, $endpoint.Length - $bucket.Length - 1)
    }
    $access = [string]$map['R2_ACCESS_KEY_ID']
    $secret = [string]$map['R2_SECRET_ACCESS_KEY']
    $region = [string]$map['R2_REGION']
    if ([string]::IsNullOrWhiteSpace($region)) { $region = 'auto' }
    if ([string]::IsNullOrWhiteSpace($bucket) -or [string]::IsNullOrWhiteSpace($endpoint) -or [string]::IsNullOrWhiteSpace($access) -or [string]::IsNullOrWhiteSpace($secret)) {
        throw "R2 settings are missing from .env"
    }
    return @{
        Bucket = $bucket.Trim()
        Endpoint = $endpoint
        AccessKey = $access
        SecretKey = $secret
        Region = $region.Trim()
    }
}

function Get-LatestUploadedVersion($Settings) {
    $env:AWS_ACCESS_KEY_ID = $Settings.AccessKey
    $env:AWS_SECRET_ACCESS_KEY = $Settings.SecretKey
    $env:AWS_DEFAULT_REGION = $Settings.Region
    $env:AWS_SESSION_TOKEN = $null
    Remove-Item Env:AWS_PROFILE -ErrorAction SilentlyContinue

    $json = aws s3api list-objects-v2 `
        --bucket $Settings.Bucket `
        --prefix "download/QuickScribeMedicalHelper-Setup-" `
        --endpoint-url $Settings.Endpoint `
        --output json
    if ($LASTEXITCODE -ne 0) {
        throw "Could not list helper installers in R2"
    }
    $parsed = $json | ConvertFrom-Json
    $best = $null
    foreach ($item in @($parsed.Contents)) {
        $key = [string]$item.Key
        if ($key -match '^download/QuickScribeMedicalHelper-Setup-(\d+\.\d+\.\d+)\.exe$') {
            $found = $Matches[1]
            if (-not $best -or (Compare-HelperVersion $found $best) -gt 0) {
                $best = $found
            }
        }
    }
    return $best
}

if (-not (Test-Path -LiteralPath $Proj)) { throw "Project not found: $Proj" }
if (-not (Get-Command aws -ErrorAction SilentlyContinue)) { throw "aws.exe was not found" }
if (-not (Get-Command dotnet -ErrorAction SilentlyContinue)) { throw "dotnet was not found" }

$csprojVersion = Get-CsprojVersion $Proj
Assert-HelperVersion $csprojVersion
$settings = Get-R2Settings
$liveVersion = Get-LatestUploadedVersion $settings
if (-not $liveVersion) { $liveVersion = "0.0.0" }

if (-not [string]::IsNullOrWhiteSpace($Version)) {
    $Version = $Version.Trim()
    Assert-HelperVersion $Version
    if ((Compare-HelperVersion $Version $liveVersion) -lt 0) {
        throw "Version $Version is older than the live helper $liveVersion"
    }
} elseif ((Compare-HelperVersion $csprojVersion $liveVersion) -gt 0) {
    $Version = $csprojVersion
} else {
    $newer = $csprojVersion
    if ((Compare-HelperVersion $liveVersion $newer) -gt 0) { $newer = $liveVersion }
    $Version = Get-NextPatch $newer
}

Write-Host "Project version: $csprojVersion"
Write-Host "Live version:    $liveVersion"
Write-Host "Deploy version:  $Version"
Write-Host "Download:        $DownloadUrl"

if ($DryRun) {
    Write-Host "Dry run only. No build and no upload."
    exit 0
}

if ($Version -ne $csprojVersion) {
    Write-Host "Updating QuickScribe.Overlay.csproj to $Version"
    Set-CsprojVersion $Proj $Version
}

Write-Host "Stopping a running helper, if any..."
Get-Process QuickScribe.Overlay -ErrorAction SilentlyContinue | Stop-Process -Force

Write-Host "Running typing tests..."
dotnet test $Tests --nologo
if ($LASTEXITCODE -ne 0) { throw "Typing tests failed" }

Write-Host "Building the installer..."
powershell -NoProfile -ExecutionPolicy Bypass -File $BuildScript
if ($LASTEXITCODE -ne 0) { throw "Installer build failed" }

$setup = Join-Path $Root "windows-helper\installer\dist\QuickScribeMedicalHelper-Setup-$Version.exe"
if (-not (Test-Path -LiteralPath $setup)) {
    throw "Setup file missing: $setup"
}

$key = "download/QuickScribeMedicalHelper-Setup-$Version.exe"
Write-Host "Uploading $key ..."
aws s3 cp $setup "s3://$($settings.Bucket)/$key" `
    --endpoint-url $settings.Endpoint `
    --content-type "application/octet-stream" `
    --only-show-errors
if ($LASTEXITCODE -ne 0) { throw "R2 upload failed" }

$head = aws s3api head-object `
    --bucket $settings.Bucket `
    --key $key `
    --endpoint-url $settings.Endpoint `
    --output json
if ($LASTEXITCODE -ne 0) { throw "Uploaded installer was not found in R2" }
$remote = $head | ConvertFrom-Json
$localSize = (Get-Item -LiteralPath $setup).Length
if ([int64]$remote.ContentLength -ne [int64]$localSize) {
    throw "Uploaded size $($remote.ContentLength) does not match local size $localSize"
}

$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $setup).Hash
Write-Host "Uploaded $key ($localSize bytes)"
Write-Host "SHA-256: $hash"

$seen = $null
for ($i = 0; $i -lt 8; $i++) {
    try {
        $remoteVersion = Invoke-RestMethod -Uri $VersionUrl -TimeoutSec 15
        $seen = [string]$remoteVersion.version
        if ($seen -eq $Version) { break }
    } catch {
        $seen = $null
    }
    Start-Sleep -Seconds 10
}
if ($seen -eq $Version) {
    Write-Host "Live download now reports $Version"
} else {
    Write-Host "Upload finished. The site version check can take about a minute to show $Version."
}

Write-Host "Doctors can install from $DownloadUrl"
Write-Host "Installed helpers offer the update when they see a newer version."
