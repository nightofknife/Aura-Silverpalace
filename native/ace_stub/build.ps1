# Build the local ACE-Base64.dll test stub.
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
$msvcRoot = Join-Path $vs 'VC\Tools\MSVC'
$msvc = Newest-Directory $msvcRoot '*'
if (-not $msvc) { throw "MSVC toolset not found under $msvcRoot" }
$msvcDir = $msvc.FullName
$clBin = Join-Path $msvcDir 'bin\Hostx64\x64'
if (-not (Test-Path (Join-Path $clBin 'cl.exe'))) { throw "cl.exe not found in $clBin" }

$sdkCandidates = @('D:\Windows Kits\10', 'C:\Program Files (x86)\Windows Kits\10')
$sdk = $null
foreach ($candidate in $sdkCandidates) {
    if (Test-Path (Join-Path $candidate 'Include')) { $sdk = $candidate; break }
}
if (-not $sdk) { throw 'Windows SDK not found' }
$sdkVersion = (Newest-Directory (Join-Path $sdk 'Include') '10.*').Name
$sdkInc = Join-Path $sdk "Include\$sdkVersion"
$sdkLib = Join-Path $sdk "Lib\$sdkVersion"
$rc = Join-Path $sdk "bin\$sdkVersion\x64\rc.exe"
if (-not (Test-Path $rc)) { throw "rc.exe not found: $rc" }

$env:PATH = "$clBin;C:\Windows\System32;C:\Windows"
$env:INCLUDE = (@(
    (Join-Path $msvcDir 'include'),
    (Join-Path $sdkInc 'ucrt'), (Join-Path $sdkInc 'um'), (Join-Path $sdkInc 'shared')
) -join ';')
$env:LIB = (@(
    (Join-Path $msvcDir 'lib\x64'),
    (Join-Path $sdkLib 'ucrt\x64'), (Join-Path $sdkLib 'um\x64')
) -join ';')

$common = @(
    '/nologo', '/O2', '/MT', '/GS-', '/EHsc', '/std:c++17', '/utf-8', '/W4',
    '/DUNICODE', '/D_UNICODE', '/DNOMINMAX', '/DWIN32_LEAN_AND_MEAN',
    '/D_WIN32_WINNT=0x0A00', '/D_CRT_SECURE_NO_WARNINGS'
)

Write-Host "msvc    $msvcDir"
Write-Host "sdk     $sdkVersion"
Write-Host "out     $out"

$res = Join-Path $out 'ace_stub.res'
$obj = Join-Path $out 'ace_stub.obj'
$dll = Join-Path $out 'ACE-Base64.dll'

& $rc /nologo /fo $res (Join-Path $root 'ace_stub.rc')
if ($LASTEXITCODE -ne 0) { throw "resource compile failed: $LASTEXITCODE" }

& (Join-Path $clBin 'cl.exe') @common @(
    '/c', (Join-Path $root 'ace_stub.cpp'), "/Fo$obj"
)
if ($LASTEXITCODE -ne 0) { throw "compile failed: $LASTEXITCODE" }

$def = Join-Path $root 'ace_stub.def'
& (Join-Path $clBin 'link.exe') @(
    '/nologo', '/DLL', '/MACHINE:X64', "/DEF:$def",
    "/OUT:$dll", $obj, $res, 'kernel32.lib'
)
if ($LASTEXITCODE -ne 0) { throw "link failed: $LASTEXITCODE" }

Get-Item -LiteralPath $dll | Select-Object FullName, Length, LastWriteTime | Format-List
Get-FileHash -LiteralPath $dll -Algorithm SHA256 | Format-List
