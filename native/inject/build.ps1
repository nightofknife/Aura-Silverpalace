# Build native/inject without MSBuild and without vcvars.
#
# Two environment problems make the usual route unusable in this session:
#   * the inherited PATH is ~9.7k characters, past the limit cmd.exe uses for
#     name lookup, so every bare command inside cmd fails ("chcp is not
#     recognized") and vcvars64.bat aborts without setting INCLUDE;
#   * HKLM Command Processor has AutoRun=chcp 65001>null, which misbehaves in
#     the same way.
# So the toolchain paths are resolved here and cl.exe is called directly.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File native\inject\build.ps1
param(
    [string] $Configuration = 'Release'
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$out = Join-Path $root 'build\bin'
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

# A short PATH keeps cmd-free operation predictable and still lets cl spawn link.
$env:PATH = "$clBin;C:\Windows\System32;C:\Windows"
$env:INCLUDE = (@(
    (Join-Path $msvcDir 'include'),
    (Join-Path $sdkInc 'ucrt'), (Join-Path $sdkInc 'um'),
    (Join-Path $sdkInc 'shared'), (Join-Path $sdkInc 'winrt')
) -join ';')
$env:LIB = (@(
    (Join-Path $msvcDir 'lib\x64'),
    (Join-Path $sdkLib 'ucrt\x64'), (Join-Path $sdkLib 'um\x64')
) -join ';')

Write-Host "msvc    $msvcDir"
Write-Host "sdk     $sdkVersion"
Write-Host "out     $out"

$common = @(
    '/nologo', '/W4', '/EHsc', '/std:c++20', '/utf-8', '/O2', '/MT',
    '/DUNICODE', '/D_UNICODE', '/DNOMINMAX', '/DWIN32_LEAN_AND_MEAN', '/D_WIN32_WINNT=0x0A00',
    "/I$root\include", "/I$root\src"
)

$loaderSources = @('main.cpp', 'privilege.cpp', 'injector.cpp', 'target.cpp') |
    ForEach-Object { Join-Path $root "src\$_" }

$steps = @(
    @{ name = 'aurainject.exe'; args = $common + $loaderSources + @(
            "/Fo$out\", "/Fe$out\aurainject.exe", '/link',
            "/MANIFESTUAC:level='requireAdministrator'", 'advapi32.lib', 'user32.lib') },
    @{ name = 'auradump.dll'; args = $common + @(
            '/LD', (Join-Path $root 'src\auradump.cpp'),
            "/Fo$out\", "/Fe$out\auradump.dll", '/link', 'user32.lib', 'advapi32.lib') }
)

foreach ($step in $steps) {
    Write-Host "== $($step.name)"
    & (Join-Path $clBin 'cl.exe') @($step.args)
    if ($LASTEXITCODE -ne 0) { throw "cl failed with $LASTEXITCODE for $($step.name)" }
}

Get-ChildItem $out -Include '*.exe', '*.dll' -File | Select-Object Name, Length, LastWriteTime |
    Format-Table -AutoSize
