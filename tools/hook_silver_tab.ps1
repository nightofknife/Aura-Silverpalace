#requires -Version 5.1
<#
一键绑定白银之城 SimulateClickTab Hook。
默认行为：请求管理员权限，自动构建缺失的 DLL，注入唯一游戏客户端，并持续驻留；
游戏重启后自动重新注入。脚本退出不会卸载 DLL，它随游戏进程退出。

示例：
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\hook_silver_tab.ps1
  .\hook_silver_tab.cmd

隔离夹具（非管理员测试）：
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\hook_silver_tab.ps1 `
    -SkipElevation -TargetPid 12345 -Once
#>
[CmdletBinding()]
param(
    [string] $Dll = '',
    [int] $TargetPid = 0,
    [double] $Interval = 2.0,
    [double] $StatusInterval = 5.0,
    [int] $TimeoutMs = 1500,
    [double] $Duration = 0.0,
    [switch] $Once,
    [switch] $NoBuild,
    [switch] $Rebuild,
    [switch] $SkipElevation
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$DefaultDll = Join-Path $Root 'native\tab_hook\build\auratab.dll'
$BuildScript = Join-Path $Root 'native\tab_hook\build.ps1'
$AttachScript = Join-Path $Root 'tools\silver_tab_attach.py'

function Test-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Quote-Argument([string] $Value) {
    if ($Value -match '[\s"]') {
        return '"' + ($Value -replace '"', '\"') + '"'
    }
    return $Value
}

function Find-Python {
    $venv = Join-Path $Root '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venv) { return $venv }
    $command = Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    throw '找不到 Python。先在仓库根目录创建 .venv 并安装 requirements\runtime.txt。'
}

$administrator = Test-Administrator
if (-not $administrator -and -not $SkipElevation) {
    $forward = @()
    if ($Dll) {
        $resolvedDll = if ([IO.Path]::IsPathRooted($Dll)) { $Dll } else { Join-Path $Root $Dll }
        $forward += @('-Dll', (Quote-Argument $resolvedDll))
    }
    if ($TargetPid -gt 0) { $forward += @('-TargetPid', "$TargetPid") }
    $forward += @('-Interval', "$Interval", '-StatusInterval', "$StatusInterval",
                  '-TimeoutMs', "$TimeoutMs", '-Duration', "$Duration")
    if ($Once) { $forward += '-Once' }
    if ($NoBuild) { $forward += '-NoBuild' }
    if ($Rebuild) { $forward += '-Rebuild' }

    $arguments = @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-NoExit',
        '-File', (Quote-Argument $PSCommandPath)
    ) + $forward
    try {
        Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $arguments `
            -WorkingDirectory $Root | Out-Null
    } catch {
        Write-Host "管理员权限启动被取消：$($_.Exception.Message)" -ForegroundColor Red
        exit 1
    }
    exit 0
}

$Host.UI.RawUI.WindowTitle = 'Aura 白银之城 Hook'
try {
    [Console]::InputEncoding = [Text.Encoding]::UTF8
    [Console]::OutputEncoding = [Text.Encoding]::UTF8
} catch {
    # ISE 或重定向环境可能没有可设置的 RawUI；不影响绑定。
}
$env:PYTHONIOENCODING = 'utf-8'

if ($Dll) {
    $dllPath = if ([IO.Path]::IsPathRooted($Dll)) { $Dll } else { Join-Path $Root $Dll }
} else {
    $dllPath = $DefaultDll
}
if ($Rebuild -or (-not (Test-Path -LiteralPath $DefaultDll) -and -not $NoBuild -and -not $Dll)) {
    Write-Host '正在构建 auratab.dll ...'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $BuildScript
    if ($LASTEXITCODE -ne 0) { throw "原生 Hook 构建失败，退出码 $LASTEXITCODE" }
}
if (-not (Test-Path -LiteralPath $dllPath)) {
    throw "找不到 Hook DLL：$dllPath。去掉 -NoBuild 先构建，或检查 -Dll。"
}

$python = Find-Python
$pythonArgs = @(
    $AttachScript,
    '--dll', $dllPath,
    '--interval', "$Interval",
    '--status-interval', "$StatusInterval",
    '--timeout-ms', "$TimeoutMs",
    '--duration', "$Duration"
)
if ($TargetPid -gt 0) { $pythonArgs += @('--pid', "$TargetPid") }
if ($Once) { $pythonArgs += '--once' }

Write-Host "Python : $python"
Write-Host "DLL    : $dllPath"
Write-Host "游戏进程: $(if ($TargetPid -gt 0) { $TargetPid } else { '自动寻找唯一客户端' })"
Write-Host '日志写入 logs\silver_tab_hook\。按 Ctrl+C 停止绑定器；DLL 仍留在游戏进程内。'
& $python @pythonArgs
exit $LASTEXITCODE
