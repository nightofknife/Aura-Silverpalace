# Build the runtime ace guard and place a copy of the stub beside it.
param(
    [string] $Configuration = 'Release'
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$out = Join-Path $root 'build'
New-Item -ItemType Directory -Force -Path $out | Out-Null

function Newest-Directory([string] $parent, [string] $pattern) {
    if (-not (Test-Path $parent)) { return $null }
    Get-ChildItem $parent -Directory -Filter $pattern -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | Select-Object -First 1
}

$vs = 'C:\Program Files\Microsoft Visual Studio\2022\Community'
$msvc = Newest-Directory (Join-Path $vs 'VC\Tools\MSVC') '*'
if (-not $msvc) { throw 'MSVC toolset not found' }
$clBin = Join-Path $msvc.FullName 'bin\Hostx64\x64'

$sdk = $null
foreach ($candidate in @('D:\Windows Kits\10', 'C:\Program Files (x86)\Windows Kits\10')) {
    if (Test-Path (Join-Path $candidate 'Include')) { $sdk = $candidate; break }
}
if (-not $sdk) { throw 'Windows SDK not found' }
$sdkVersion = (Newest-Directory (Join-Path $sdk 'Include') '10.*').Name
$sdkInc = Join-Path $sdk "Include\$sdkVersion"
$sdkLib = Join-Path $sdk "Lib\$sdkVersion"

$env:PATH = "$clBin;C:\Windows\System32;C:\Windows"
$env:INCLUDE = (@(
    (Join-Path $msvc.FullName 'include'),
    (Join-Path $sdkInc 'ucrt'), (Join-Path $sdkInc 'um'), (Join-Path $sdkInc 'shared')
) -join ';')
$env:LIB = (@(
    (Join-Path $msvc.FullName 'lib\x64'),
    (Join-Path $sdkLib 'ucrt\x64'), (Join-Path $sdkLib 'um\x64')
) -join ';')

$common = @(
    '/nologo', '/O2', '/MT', '/LD', '/GS-', '/EHsc', '/std:c++17', '/utf-8', '/W4',
    '/DUNICODE', '/D_UNICODE', '/DNOMINMAX', '/DWIN32_LEAN_AND_MEAN',
    '/D_WIN32_WINNT=0x0A00', '/D_CRT_SECURE_NO_WARNINGS'
)

Write-Host "msvc    $($msvc.FullName)"
Write-Host "sdk     $sdkVersion"
Write-Host "out     $out"

& (Join-Path $clBin 'cl.exe') @common @(
    (Join-Path $root 'ace_guard.cpp'),
    "/Fo$out\ace_guard.obj", "/Fe$out\ace_guard.dll",
    '/link', '/MACHINE:X64', 'kernel32.lib'
)
if ($LASTEXITCODE -ne 0) { throw "guard build failed: $LASTEXITCODE" }

$stub = Join-Path $root '..\ace_stub\build\ACE-Base64.dll'
if (-not (Test-Path -LiteralPath $stub)) {
    $stub = Join-Path $root 'ACE-Base64.dll'
}
if (-not (Test-Path -LiteralPath $stub)) { throw 'ACE-Base64.dll stub not found' }
Copy-Item -LiteralPath $stub -Destination (Join-Path $out 'ACE-Base64.dll') -Force

Get-ChildItem -LiteralPath $out -Filter 'ace_guard.*' | Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize
Get-FileHash -LiteralPath (Join-Path $out 'ace_guard.dll') -Algorithm SHA256 | Format-List
Get-FileHash -LiteralPath (Join-Path $out 'ACE-Base64.dll') -Algorithm SHA256 | Format-List
