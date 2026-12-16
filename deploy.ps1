<#
.SYNOPSIS
  Build the jukebox and install it on the Raspberry Pi over SSH.

.EXAMPLE
  .\deploy.ps1 -Target you@jukebox.local -Setup     # first time: set up the Pi, install, protect
  .\deploy.ps1                                       # later: push new songs/recordings/config
  .\deploy.ps1 -Maintenance                          # install and leave protection OFF (e.g. to pair Bluetooth)
  .\deploy.ps1 -Protect                              # just turn read-only protection back on

.NOTES
  Needs SSH key login to the Pi (set a public key in Raspberry Pi Imager, or see README).
  The target is remembered in .deploy-target after the first run.
#>
param(
    [string]$Target,
    [switch]$Setup,
    [switch]$Maintenance,
    [switch]$Protect,
    [switch]$SkipBuild
)

$ErrorActionPreference = 'Continue'
Set-Location $PSScriptRoot
$targetFile = Join-Path $PSScriptRoot '.deploy-target'

if (-not $Target) {
    if (Test-Path $targetFile) { $Target = (Get-Content $targetFile -Raw).Trim() }
    else { throw "Give -Target user@host the first time, e.g. -Target you@jukebox.local" }
}
Set-Content -Path $targetFile -Value $Target -Encoding ascii

function Invoke-Pi([string]$Command) {
    & ssh -o ConnectTimeout=10 $Target $Command
    if ($LASTEXITCODE -ne 0) { throw "on the Pi, this failed (exit $LASTEXITCODE): $Command" }
}

function Get-Protection {
    $fs = & ssh -o ConnectTimeout=10 $Target 'findmnt -no FSTYPE /'
    if ($LASTEXITCODE -ne 0) { throw "can't reach $Target over ssh" }
    if ("$fs".Trim() -eq 'overlay') { 'on' } else { 'off' }
}

function Wait-Pi {
    Write-Host "waiting for the Pi to reboot..." -NoNewline
    Start-Sleep -Seconds 15
    $deadline = (Get-Date).AddMinutes(6)
    while ((Get-Date) -lt $deadline) {
        & ssh -o BatchMode=yes -o ConnectTimeout=5 $Target true 2>$null
        if ($LASTEXITCODE -eq 0) { Write-Host " back."; return }
        Write-Host "." -NoNewline
        Start-Sleep -Seconds 5
    }
    throw "the Pi didn't come back within 6 minutes"
}

function Enable-Protection {
    Write-Host "== turning read-only protection ON (reboots)"
    Invoke-Pi 'sudo jukebox-protect on'
    Wait-Pi
    Write-Host "protection: $(Get-Protection)"
}

if ($Protect) { Enable-Protection; return }

if (-not $SkipBuild) {
    Write-Host "== building"
    python tools/build.py
    if ($LASTEXITCODE -ne 0) { throw "build failed" }
}

Write-Host "== checking $Target"
if ((Get-Protection) -eq 'on') {
    Write-Host "== turning read-only protection OFF for the update (reboots)"
    Invoke-Pi 'sudo jukebox-protect off'
    Wait-Pi
}

Write-Host "== uploading"
& scp -o ConnectTimeout=10 dist/jukebox.tar.gz "${Target}:/tmp/jukebox.tar.gz"
if ($LASTEXITCODE -ne 0) { throw "upload failed" }

if ($Setup) {
    Write-Host "== one-time Pi setup (installs packages; takes a few minutes)"
    Invoke-Pi 'rm -rf /tmp/jukebox-pkg && mkdir /tmp/jukebox-pkg && tar -xzf /tmp/jukebox.tar.gz -C /tmp/jukebox-pkg && sudo bash /tmp/jukebox-pkg/pi/setup.sh'
}

Write-Host "== installing"
Invoke-Pi 'sudo /usr/local/bin/jukebox-install /tmp/jukebox.tar.gz && rm -f /tmp/jukebox.tar.gz'

if ($Maintenance) {
    if ($Setup) {
        Write-Host "== rebooting once so the new setup takes effect"
        Invoke-Pi 'sudo sh -c "nohup sh -c ''sleep 2; systemctl reboot'' >/dev/null 2>&1 &"'
        Wait-Pi
    }
    Write-Host "Done. Protection is left OFF. When finished: .\deploy.ps1 -Protect"
} else {
    Enable-Protection
    Write-Host "Done."
}
