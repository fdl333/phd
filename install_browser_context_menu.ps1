$ErrorActionPreference = "Stop"

$projectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$exeCandidates = @(
    (Join-Path $projectDir "dist\PH Downloader\PH Downloader.exe"),
    (Join-Path $projectDir "PH Downloader\PH Downloader.exe"),
    (Join-Path $projectDir "PH Downloader.exe")
)
$exePath = $exeCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
$hostCandidates = @(
    (Join-Path $projectDir "dist\PH Downloader\PHDownloaderHost.exe"),
    (Join-Path $projectDir "PH Downloader\PHDownloaderHost.exe"),
    (Join-Path $projectDir "PHDownloaderHost.exe")
)
$hostPath = $hostCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
$extensionPath = Join-Path $projectDir "browser-extension"
$nativeHostName = "com.phdownloader.host"
$extensionId = "cbdfjamideogbnajdlffnpjbjfiolnmo"
$nativeManifestPath = Join-Path $projectDir "phdownloader_native_host.json"

if (-not $exePath) {
    throw "Build or extract the app first. Could not find PH Downloader.exe."
}

if (-not $hostPath) {
    throw "Build or extract the app first. Could not find PHDownloaderHost.exe."
}

if (-not (Test-Path -LiteralPath $extensionPath)) {
    throw "Extension folder not found: $extensionPath"
}

$protocolKey = "HKCU:\Software\Classes\phdownloader"
$commandKey = Join-Path $protocolKey "shell\open\command"
$command = '"' + $exePath + '" "%1"'

New-Item -Path $protocolKey -Force | Out-Null
Set-Item -Path $protocolKey -Value "URL:PH Downloader Protocol"
New-ItemProperty -Path $protocolKey -Name "URL Protocol" -Value "" -PropertyType String -Force | Out-Null
New-Item -Path $commandKey -Force | Out-Null
Set-Item -Path $commandKey -Value $command

$nativeManifest = [ordered]@{
    name = $nativeHostName
    description = "PH Downloader native messaging host"
    path = $hostPath
    type = "stdio"
    allowed_origins = @("chrome-extension://$extensionId/")
}
$nativeManifestJson = $nativeManifest | ConvertTo-Json -Depth 4
[System.IO.File]::WriteAllText($nativeManifestPath, $nativeManifestJson, [System.Text.UTF8Encoding]::new($false))

$nativeHostKeys = @(
    "HKCU:\Software\Google\Chrome\NativeMessagingHosts\$nativeHostName",
    "HKCU:\Software\Chromium\NativeMessagingHosts\$nativeHostName",
    "HKCU:\Software\Opera Software\NativeMessagingHosts\$nativeHostName",
    "HKCU:\Software\Opera Software\Opera Stable\NativeMessagingHosts\$nativeHostName"
)

foreach ($key in $nativeHostKeys) {
    New-Item -Path $key -Force | Out-Null
    Set-Item -Path $key -Value $nativeManifestPath
}

Write-Host "Registered phdownloader:// protocol:"
Write-Host "  $command"
Write-Host ""
Write-Host "Registered native messaging host:"
Write-Host "  $nativeManifestPath"
Write-Host ""
Write-Host "Load this unpacked extension folder in Chrome and Opera:"
Write-Host "  $extensionPath"
Write-Host ""
Write-Host "Chrome: chrome://extensions -> Developer mode -> Load unpacked"
Write-Host "Opera:  opera://extensions  -> Developer mode -> Load unpacked"
