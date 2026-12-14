# Start the official launcher, wait for the game process, and inject the ACE guard
# before ACE-Base64.dll is loaded. Run from an elevated PowerShell.
param(
    [int] $TimeoutSeconds = 600,
    [string] $GameRoot = 'D:\game\SilverPalaceLauncherCN',
    [string] $TabHookDll = '',
    [switch] $SkipTabHook
)

$ErrorActionPreference = 'Stop'
$guardDir = $PSScriptRoot
$workspaceRoot = Split-Path -Parent (Split-Path -Parent $guardDir)
$guardDll = Join-Path $guardDir 'build\ace_guard.dll'
$injector = Join-Path $workspaceRoot 'native\inject\build\bin\aurainject.exe'
if ($TabHookDll) {
    $tabHook = $TabHookDll
} else {
    $tabHook = Join-Path $workspaceRoot 'native\tab_hook\build\auratab.dll'
}
$launcher = Join-Path $GameRoot 'Launcher.exe'
$guardLog = Join-Path $env:PUBLIC 'aura_ace_guard.log'
$stubLog = Join-Path $env:PUBLIC 'aura_ace_stub.log'
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    $argLine = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -TimeoutSeconds {1}' -f $PSCommandPath, $TimeoutSeconds
    $windowsPowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    if (-not (Test-Path -LiteralPath $windowsPowerShell)) { $windowsPowerShell = 'powershell.exe' }
    Start-Process -FilePath $windowsPowerShell -Verb RunAs -ArgumentList $argLine
    exit 0
}

if (-not (Test-Path -LiteralPath $guardDll)) { throw "Guard DLL not found: $guardDll" }
if (-not (Test-Path -LiteralPath $injector)) { throw "Injector not found: $injector" }
if (-not $SkipTabHook -and -not (Test-Path -LiteralPath $tabHook)) { throw "Tab hook DLL not found: $tabHook" }
if (-not (Test-Path -LiteralPath $launcher)) { throw "Launcher not found: $launcher" }

$existingGame = Get-Process -Name 'SilverPalaceClient-Win64-Shipping' -ErrorAction SilentlyContinue
if ($existingGame) {
    Write-Host 'The game is already running. Close it and run this again so the guard can be injected before ACE loads.'
    Start-Sleep -Seconds 4
    exit 1
}

Remove-Item -LiteralPath $guardLog,$stubLog -Force -ErrorAction SilentlyContinue

$launcherProcess = Get-Process -Name 'SilverPalaceLauncherCN' -ErrorAction SilentlyContinue |
    Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if (-not $launcherProcess) {
    Write-Host 'Opening the official launcher...'
    Start-Process -FilePath $launcher -WorkingDirectory $GameRoot
}
else {
    Write-Host 'Using the already running launcher.'
}

Write-Host 'ACE guard is armed. Click the Start Game button in the launcher now.'
Write-Host ("Waiting up to {0} seconds for SilverPalaceClient-Win64-Shipping.exe..." -f $TimeoutSeconds)

$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
$game = $null
while ((Get-Date) -lt $deadline) {
    $game = Get-Process -Name 'SilverPalaceClient-Win64-Shipping' -ErrorAction SilentlyContinue |
        Sort-Object StartTime | Select-Object -First 1
    if ($game) { break }
    Start-Sleep -Milliseconds 20
}

if (-not $game) {
    Write-Host 'Timed out waiting for the game process. Run this again and click Start Game sooner.'
    Start-Sleep -Seconds 4
    exit 2
}

Write-Host ("Game process detected: PID {0}. Injecting guard..." -f $game.Id)
$injectOutput = & $injector inject --pid $game.Id --dll $guardDll 2>&1

# Wait for the guard hook before starting the tab bridge. Injecting the bridge
# concurrently can add transient loader threads while the guard is suspending
# the process to patch LoadLibraryExW, which makes the hook installation fail.
$guardReady = $false
$guardFailed = $false
for ($i = 0; $i -lt 160; $i++) {
    if (Test-Path -LiteralPath $guardLog) {
        if (Select-String -LiteralPath $guardLog -Pattern ("pid={0}.*hook installed" -f $game.Id) -Quiet) {
            $guardReady = $true
            break
        }
        if (Select-String -LiteralPath $guardLog -Pattern ("pid={0}.*hook install failed" -f $game.Id) -Quiet) {
            $guardFailed = $true
            break
        }
    }
    Start-Sleep -Milliseconds 25
}

if (-not $guardReady) {
    Write-Host 'Guard hook was not confirmed. Tab bridge injection was skipped.'
    if ($guardFailed) {
        Write-Host 'The guard reported a hook installation failure.'
    } else {
        Write-Host 'Timed out waiting for the guard hook confirmation.'
    }
    if (Test-Path -LiteralPath $guardLog) {
        Write-Host 'Guard log:'
        Get-Content -LiteralPath $guardLog -Tail 8 -ErrorAction SilentlyContinue |
            ForEach-Object { Write-Host ("  " + [string]$_) }
    }
    Write-Host 'Injector output:'
    $injectOutput | ForEach-Object { Write-Host ("  " + [string]$_) }
    Start-Sleep -Seconds 4
    exit 3
}

Write-Host ("ACE guard hook installed for PID {0}; injecting tab bridge before ACE loads." -f $game.Id)
if (-not $SkipTabHook) {
    Write-Host ("Injecting tab bridge: {0}" -f $tabHook)
    $tabInjectOutput = & $injector inject --pid $game.Id --dll $tabHook 2>&1
    $tabInjectExit = $LASTEXITCODE
    Write-Host ("Tab bridge injection exit code: {0}" -f $tabInjectExit)
    if ($tabInjectOutput) {
        $tabInjectOutput | ForEach-Object { Write-Host ("  " + [string]$_) }
    }
}

Write-Host ("ACE guard active for PID {0}. The game is loading with the stub module." -f $game.Id)
Write-Host "Logs: $guardLog"
Write-Host "       $stubLog"
Start-Sleep -Seconds 2
exit 0
