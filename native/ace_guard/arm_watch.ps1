# Wait for the game's shipping process and inject the ACE guard immediately.
param(
    [int] $TimeoutSeconds = 90,
    [string] $GuardDll = (Join-Path $PSScriptRoot 'build\ace_guard.dll'),
    [string] $Injector = (Join-Path $PSScriptRoot '..\inject\build\bin\aurainject.exe'),
    [string] $GuardLog = (Join-Path $env:PUBLIC 'aura_ace_guard.log'),
    [string] $WatchLog = (Join-Path $PSScriptRoot 'watch.log')
)

$ErrorActionPreference = 'Stop'
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { throw 'Run this watcher from an elevated PowerShell.' }
if (-not (Test-Path -LiteralPath $GuardDll)) { throw "Guard DLL not found: $GuardDll" }
if (-not (Test-Path -LiteralPath $Injector)) { throw "Injector not found: $Injector" }

function Write-Watch([string] $Message) {
    $line = "[{0}] {1}" -f (Get-Date).ToString('HH:mm:ss.fff'), $Message
    Add-Content -LiteralPath $WatchLog -Value $line -Encoding UTF8
    Write-Output $line
}

Write-Watch "watch armed, timeout=$TimeoutSeconds guard=$GuardDll"
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
while ((Get-Date) -lt $deadline) {
    $process = Get-Process -Name 'SilverPalaceClient-Win64-Shipping' -ErrorAction SilentlyContinue |
        Sort-Object StartTime | Select-Object -First 1
    if ($process) {
        Write-Watch "shipping process appeared: pid=$($process.Id)"
        $injectOutput = & $Injector inject --pid $process.Id --dll $GuardDll 2>&1
        foreach ($line in $injectOutput) { Write-Watch ("injector: " + [string]$line) }

        $guardReady = $false
        for ($i = 0; $i -lt 120; $i++) {
            if ((Test-Path -LiteralPath $GuardLog) -and
                (Select-String -LiteralPath $GuardLog -Pattern 'hook installed' -Quiet)) {
                $guardReady = $true
                break
            }
            Start-Sleep -Milliseconds 25
        }
        Write-Watch "guard hook ready=$guardReady pid=$($process.Id)"
        break
    }
    Start-Sleep -Milliseconds 20
}

if ((Get-Date) -ge $deadline) {
    Write-Watch 'timeout waiting for SilverPalaceClient-Win64-Shipping.exe'
    exit 2
}
