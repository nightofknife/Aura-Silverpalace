# Build the injected tab hook and the independent Lua 5.4 fixture.
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File native\tab_hook\build.ps1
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

$env:PATH = "$clBin;C:\Windows\System32;C:\Windows"
$env:INCLUDE = (@(
    (Join-Path $msvcDir 'include'),
    (Join-Path $sdkInc 'ucrt'), (Join-Path $sdkInc 'um'), (Join-Path $sdkInc 'shared')
) -join ';')
$env:LIB = (@(
    (Join-Path $msvcDir 'lib\x64'),
    (Join-Path $sdkLib 'ucrt\x64'), (Join-Path $sdkLib 'um\x64')
) -join ';')

$luaDir = Join-Path $root 'third_party\lua'
$luaSources = Get-ChildItem $luaDir -Filter '*.c' | ForEach-Object { $_.FullName }
if (-not $luaSources) { throw "Lua sources not found under $luaDir" }

$common = @(
    '/nologo', '/O2', '/MT', '/DUNICODE', '/D_UNICODE', '/DNOMINMAX',
    '/DWIN32_LEAN_AND_MEAN', '/D_WIN32_WINNT=0x0A00', '/D_CRT_SECURE_NO_WARNINGS'
)

Write-Host "msvc    $msvcDir"
Write-Host "sdk     $sdkVersion"
Write-Host "out     $out"

# Bridge DLL: links only the Windows SDK, no Lua import library.
$bridgeArgs = $common + @(
    '/LD', '/EHsc', '/std:c++20', '/utf-8', '/W4', '/I', (Join-Path $root 'src'),
    (Join-Path $root 'src\auratab.cpp'),
    "/Fo$out\auratab.obj", "/Fe$out\auratab.dll"
)
Write-Host '== auratab.dll'
& (Join-Path $clBin 'cl.exe') @bridgeArgs
if ($LASTEXITCODE -ne 0) { throw "bridge build failed: $LASTEXITCODE" }

# Fixture: embed Lua 5.4.6 and export the four API functions the bridge resolves.
$luaObjDir = Join-Path $out 'lua-obj'
New-Item -ItemType Directory -Force -Path $luaObjDir | Out-Null
$luaObjects = @()
foreach ($source in $luaSources) {
    $name = [System.IO.Path]::GetFileNameWithoutExtension($source)
    $obj = Join-Path $luaObjDir "$name.obj"
    & (Join-Path $clBin 'cl.exe') @common @(
        '/TC', '/W3', '/I', $luaDir, '/c', $source, "/Fo$obj"
    )
    if ($LASTEXITCODE -ne 0) { throw "Lua build failed for $name" }
    $luaObjects += $obj
}

$fixtureObj = Join-Path $out 'fixture.obj'
$fixtureArgs = $common + @(
    '/EHsc', '/std:c++20', '/utf-8', '/W4', '/I', $luaDir,
    '/c', (Join-Path $root 'tests\fixture.cpp'), "/Fo$fixtureObj"
)
Write-Host '== fixture objects'
& (Join-Path $clBin 'cl.exe') @fixtureArgs
if ($LASTEXITCODE -ne 0) { throw "fixture compile failed: $LASTEXITCODE" }

$fixtureLink = @(
    '/nologo', '/SUBSYSTEM:CONSOLE', "/OUT:$out\silver_tab_fixture.exe",
    "/DEF:$root\tests\fixture.def", $fixtureObj
) + $luaObjects
Write-Host '== silver_tab_fixture.exe'
& (Join-Path $clBin 'link.exe') @fixtureLink
if ($LASTEXITCODE -ne 0) { throw "fixture link failed: $LASTEXITCODE" }

# Same fixture without Lua exports: exercises the bridge's pattern-resolution path.
$patternLink = @(
    '/nologo', '/SUBSYSTEM:CONSOLE', "/OUT:$out\silver_tab_fixture_pattern.exe", $fixtureObj
) + $luaObjects
Write-Host '== silver_tab_fixture_pattern.exe'
& (Join-Path $clBin 'link.exe') @patternLink
if ($LASTEXITCODE -ne 0) { throw "pattern fixture link failed: $LASTEXITCODE" }

Get-ChildItem $out -Include '*.exe', '*.dll' -File |
    Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize
