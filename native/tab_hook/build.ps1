# Build the resident tab host, the default/alternate payloads and Lua fixtures.
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File native\tab_hook\build.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File native\tab_hook\build.ps1 `
#       -PayloadOut native\tab_hook\build\payloads\auratab_payload_<stamp>.dll -PayloadTag dev
param(
    [string] $Configuration = 'Release',
    [string] $PayloadTag = 'dev',
    [string] $PayloadOut = ''
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$out = Join-Path $root 'build'
$src = Join-Path $root 'src'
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

$common = @(
    '/nologo', '/O2', '/MT', '/DUNICODE', '/D_UNICODE', '/DNOMINMAX',
    '/DWIN32_LEAN_AND_MEAN', '/D_WIN32_WINNT=0x0A00', '/D_CRT_SECURE_NO_WARNINGS'
)
$cl = Join-Path $clBin 'cl.exe'
$link = Join-Path $clBin 'link.exe'

function Build-Payload([string] $Tag, [string] $Target) {
    if ($Tag -notmatch '^[A-Za-z0-9_]+$') { throw "payload tag must be alphanumeric: $Tag" }
    $targetDir = Split-Path -Parent $Target
    if ($targetDir) { New-Item -ItemType Directory -Force -Path $targetDir | Out-Null }
    $objDir = Join-Path $out 'payload-obj'
    New-Item -ItemType Directory -Force -Path $objDir | Out-Null
    $obj = Join-Path $objDir ("auratab_payload_{0}.obj" -f $Tag)
    $args = $common + @(
        '/LD', '/EHsc', '/std:c++20', '/utf-8', '/W4', '/I', $src,
        "/DAURA_PAYLOAD_TAG=$Tag",
        (Join-Path $src 'auratab_payload.cpp'),
        "/Fo$obj", "/Fe$Target", '/link', 'kernel32.lib'
    )
    Write-Host "== payload $Target (tag=$Tag)"
    & $cl @args
    if ($LASTEXITCODE -ne 0) { throw "payload build failed: $LASTEXITCODE" }
}

if ($PayloadOut) {
    $target = $PayloadOut
    if (-not [IO.Path]::IsPathRooted($target)) {
        $target = Join-Path (Get-Location).Path $target
    }
    Build-Payload $PayloadTag $target
    Get-Item $target | Select-Object FullName, Length, LastWriteTime | Format-List
    exit 0
}

Write-Host "msvc    $msvcDir"
Write-Host "sdk     $sdkVersion"
Write-Host "out     $out"

# Resident host: owns the pipe, Lua hook, queue and payload loader.
$hostObjDir = Join-Path $out 'host-obj'
New-Item -ItemType Directory -Force -Path $hostObjDir | Out-Null
$hostSources = @('auratab.cpp', 'lua_bridge_core.cpp', 'payload_loader.cpp')
$hostObjects = @()
foreach ($source in $hostSources) {
    $obj = Join-Path $hostObjDir ([IO.Path]::GetFileNameWithoutExtension($source) + '.obj')
    $compileArgs = $common + @(
        '/EHsc', '/std:c++20', '/utf-8', '/W4', '/I', $src,
        '/c', (Join-Path $src $source), "/Fo$obj"
    )
    Write-Host "== host source $source"
    & $cl @compileArgs
    if ($LASTEXITCODE -ne 0) { throw "host compile failed for ${source}: $LASTEXITCODE" }
    $hostObjects += $obj
}
$hostDll = Join-Path $out 'auratab.dll'
Write-Host '== auratab.dll'
$hostLink = @('/nologo', '/DLL', '/MACHINE:X64', "/OUT:$hostDll") + $hostObjects + @('kernel32.lib')
& $link @hostLink
if ($LASTEXITCODE -ne 0) { throw "host link failed: $LASTEXITCODE" }

Build-Payload 'dev' (Join-Path $out 'auratab_payload.dll')
Build-Payload 'alt' (Join-Path $out 'auratab_payload_alt.dll')

# Test-only payload that verifies the host ABI v2 game-thread callback.
$abiProbeObj = Join-Path $out 'payload-obj\native_callback_probe.obj'
$abiProbeDll = Join-Path $out 'auratab_abi2_probe.dll'
Write-Host "== payload $abiProbeDll (abi2 probe)"
& $cl @common @(
    '/LD', '/EHsc', '/std:c++20', '/utf-8', '/W4', '/I', $src,
    (Join-Path $root 'tests\native_callback_payload.cpp'),
    "/Fo$abiProbeObj", "/Fe$abiProbeDll", '/link', 'kernel32.lib'
)
if ($LASTEXITCODE -ne 0) { throw "ABI v2 probe payload build failed: $LASTEXITCODE" }

# Lua fixture: embeds Lua 5.4.6 and exports the four API functions the bridge resolves.
$luaDir = Join-Path $root 'third_party\lua'
$luaSources = Get-ChildItem $luaDir -Filter '*.c' | ForEach-Object { $_.FullName }
if (-not $luaSources) { throw "Lua sources not found under $luaDir" }
$luaObjDir = Join-Path $out 'lua-obj'
New-Item -ItemType Directory -Force -Path $luaObjDir | Out-Null
$luaObjects = @()
foreach ($source in $luaSources) {
    $name = [System.IO.Path]::GetFileNameWithoutExtension($source)
    $obj = Join-Path $luaObjDir "$name.obj"
    & $cl @common @(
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
& $cl @fixtureArgs
if ($LASTEXITCODE -ne 0) { throw "fixture compile failed: $LASTEXITCODE" }

$fixtureLink = @(
    '/nologo', '/SUBSYSTEM:CONSOLE', "/OUT:$out\silver_tab_fixture.exe",
    "/DEF:$root\tests\fixture.def", $fixtureObj
) + $luaObjects
Write-Host '== silver_tab_fixture.exe'
& $link @fixtureLink
if ($LASTEXITCODE -ne 0) { throw "fixture link failed: $LASTEXITCODE" }

# Same fixture without Lua exports: exercises the bridge's pattern-resolution path.
$patternLink = @(
    '/nologo', '/SUBSYSTEM:CONSOLE', "/OUT:$out\silver_tab_fixture_pattern.exe", $fixtureObj
) + $luaObjects
Write-Host '== silver_tab_fixture_pattern.exe'
& $link @patternLink
if ($LASTEXITCODE -ne 0) { throw "pattern fixture link failed: $LASTEXITCODE" }

Get-ChildItem $out -File |
    Where-Object { $_.Extension -in '.exe', '.dll' } |
    Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize
