param(
    [ValidateSet('status', 'install', 'restore')]
    [string] $Action = 'status',
    [string] $GameRoot = 'D:\game\SilverPalaceLauncherCN\Silver Palace',
    [string] $StubPath = (Join-Path $PSScriptRoot 'build\ACE-Base64.dll'),
    [string] $BackupDir = (Join-Path $PSScriptRoot 'backup')
)

$ErrorActionPreference = 'Stop'

function Get-Sha256([string] $Path) {
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
}

function Test-IsAdmin {
    ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-RunningGame {
    Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match '^SilverPalace' }
}

$aceDir = Join-Path $GameRoot 'SilverPalace\Binaries\Win64\AntiCheatExpert'
$target = Join-Path $aceDir 'ACE-Base64.dll'
$backup = Join-Path $BackupDir 'ACE-Base64.original.dll'
$stateFile = Join-Path $BackupDir 'state.json'

if (-not (Test-Path -LiteralPath $aceDir)) {
    throw "ACE folder not found: $aceDir"
}

$targetExists = Test-Path -LiteralPath $target
$running = @(Get-RunningGame)

switch ($Action) {
    'status' {
        Write-Output "Admin: $(Test-IsAdmin)"
        Write-Output "GameRoot: $GameRoot"
        Write-Output "Target: $target"
        Write-Output "Target exists: $targetExists"
        if ($targetExists) {
            $size = (Get-Item -LiteralPath $target).Length
            $hash = Get-Sha256 $target
            Write-Output "Target size: $size"
            Write-Output "Target SHA256: $hash"
        }
        Write-Output "Backup exists: $(Test-Path -LiteralPath $backup)"
        if (Test-Path -LiteralPath $backup) {
            Write-Output "Backup SHA256: $(Get-Sha256 $backup)"
        }
        if (Test-Path -LiteralPath $stateFile) {
            Write-Output 'State:'
            Get-Content -LiteralPath $stateFile -Raw
        }
        if ($running.Count -gt 0) {
            Write-Output 'Running game processes:'
            $running | Select-Object Id, ProcessName, StartTime | Format-Table -AutoSize
        } else {
            Write-Output 'Running game processes: none'
        }
        $svc = Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\ACE-ADVT' -ErrorAction SilentlyContinue
        if ($svc) {
            Write-Output "ACE-ADVT registry Start: $($svc.Start)"
        }
    }
    'install' {
        if (-not (Test-IsAdmin)) { throw 'Run install from an elevated PowerShell.' }
        if ($running.Count -gt 0) { throw 'Close the game and launcher first.' }
        if (-not $targetExists) { throw "Original ACE module not found: $target" }
        if (-not (Test-Path -LiteralPath $StubPath)) { throw "Stub not built: $StubPath" }

        $stubHash = Get-Sha256 $StubPath
        $targetHash = Get-Sha256 $target

        if (Test-Path -LiteralPath $backup) {
            $backupHash = Get-Sha256 $backup
        } else {
            New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
            Copy-Item -LiteralPath $target -Destination $backup -Force
            $backupHash = Get-Sha256 $backup
            if ($backupHash -ne $targetHash) { throw 'Backup verification failed.' }
            Write-Output "Original backed up: $backup"
        }

        if ($targetHash -eq $stubHash) {
            Write-Output 'Stub is already installed (unpadded).'
            return
        }
        if (Test-Path -LiteralPath $stateFile) {
            $oldState = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
            if ($oldState.InstalledSHA256 -and $targetHash -eq $oldState.InstalledSHA256) {
                Write-Output 'Stub is already installed.'
                return
            }
        }
        if ($targetHash -ne $backupHash) {
            throw 'Target is neither the saved original nor the installed stub; refusing to overwrite.'
        }

        $originalLength = (Get-Item -LiteralPath $backup).Length
        $temp = Join-Path $aceDir 'ACE-Base64.dll.stubtmp'
        Copy-Item -LiteralPath $StubPath -Destination $temp -Force
        if ((Get-Item -LiteralPath $temp).Length -lt $originalLength) {
            $stream = [System.IO.File]::Open($temp, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
            try { $stream.SetLength($originalLength) } finally { $stream.Dispose() }
        }

        $item = Get-Item -LiteralPath $target
        if ($item.IsReadOnly) { $item.IsReadOnly = $false }
        Copy-Item -LiteralPath $temp -Destination $target -Force
        Remove-Item -LiteralPath $temp -Force

        $installedHash = Get-Sha256 $target
        $state = [ordered]@{
            Installed       = $true
            InstalledAt     = (Get-Date).ToString('o')
            Backup          = $backup
            OriginalSHA256  = $backupHash
            OriginalLength  = $originalLength
            StubSHA256      = $stubHash
            InstalledSHA256 = $installedHash
            InstalledLength = (Get-Item -LiteralPath $target).Length
        }
        $state | ConvertTo-Json | Set-Content -LiteralPath $stateFile -Encoding UTF8
        Write-Output "Stub installed: $target"
        Write-Output "Installed SHA256: $installedHash"
        Write-Output "Installed length: $($state.InstalledLength)"
        Write-Output 'Start the game now; replace with restore on any launcher error.'
    }
    'restore' {
        if (-not (Test-IsAdmin)) { throw 'Run restore from an elevated PowerShell.' }
        if ($running.Count -gt 0) { throw 'Close the game and launcher first.' }
        if (-not (Test-Path -LiteralPath $backup)) { throw "Backup not found: $backup" }
        $backupHash = Get-Sha256 $backup
        $item = Get-Item -LiteralPath $target -ErrorAction SilentlyContinue
        if ($item -and $item.IsReadOnly) { $item.IsReadOnly = $false }
        Copy-Item -LiteralPath $backup -Destination $target -Force
        $restoredHash = Get-Sha256 $target
        if ($restoredHash -ne $backupHash) { throw 'Restore verification failed.' }
        if (Test-Path -LiteralPath $stateFile) {
            $old = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
            $newState = [ordered]@{
                Installed       = $false
                InstalledAt     = $old.InstalledAt
                RestoredAt      = (Get-Date).ToString('o')
                Backup          = $old.Backup
                OriginalSHA256  = $old.OriginalSHA256
                OriginalLength  = $old.OriginalLength
                StubSHA256      = $old.StubSHA256
                InstalledSHA256 = $old.InstalledSHA256
                InstalledLength = $old.InstalledLength
            }
            $newState | ConvertTo-Json | Set-Content -LiteralPath $stateFile -Encoding UTF8
        }
        Write-Output "Original restored: $target"
        Write-Output "SHA256: $restoredHash"
    }
}
