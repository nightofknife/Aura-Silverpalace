[CmdletBinding()]
param(
    [string] $ViGEmClient,
    [string] $ReplayDirectory
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$source = $PSScriptRoot
$build = Join-Path $source 'build'
$output = [IO.Path]::GetFullPath((Join-Path $source '..\..\dist\silver_city'))
$client = ''
if ($ViGEmClient) {
    $client = (Resolve-Path -LiteralPath $ViGEmClient).Path
}

function Invoke-NativeBuildStep {
    param([string] $Executable, [string[]] $Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable exited with code $LASTEXITCODE" }
}

Invoke-NativeBuildStep cmake @('-S',$source,'-B',$build,'-G','Visual Studio 17 2022','-A','x64',
    '-DBUILD_TESTING=ON',"-DASP_VIGEM_CLIENT:FILEPATH=$client")
Invoke-NativeBuildStep cmake @('--build',$build,'--config','Release','--parallel','4')
Invoke-NativeBuildStep ctest @('--test-dir',$build,'-C','Release','--output-on-failure')
if ($ReplayDirectory) {
    Invoke-NativeBuildStep (Join-Path $build 'Release\asp_tests.exe') @('--replay',
        (Resolve-Path -LiteralPath $ReplayDirectory).Path)
}
$cache = Get-Content -LiteralPath (Join-Path $build 'CMakeCache.txt')
$version = ($cache | Where-Object { $_ -like 'CMAKE_PROJECT_VERSION:STATIC=*' }) -replace '^.*=',''
if ($version -notmatch '^\d+\.\d+\.\d+$') { throw 'Missing CMake project version' }
$flavor = if ($client) { 'sdk' } else { 'core' }
$package = Join-Path $output $flavor
Invoke-NativeBuildStep cmake @('--install',$build,'--config','Release','--prefix',$package)

# Package only explicitly installed files. A local capture or an earlier
# experiment in the output directory must never land in the archive.
$manifest = Join-Path $build 'install_manifest.txt'
$files = foreach ($entry in Get-Content -LiteralPath $manifest -Encoding UTF8) {
    $full = [IO.Path]::GetFullPath($entry)
    if (-not $full.StartsWith(($package + '\'),[StringComparison]::OrdinalIgnoreCase)) {
        throw "Unexpected install path $full"
    }
    $full.Substring($package.Length + 1).Replace('\','/')
}
$archive = Join-Path $output "AuraSilverPalace-$version-win-x64-$flavor.zip"
Push-Location -LiteralPath $package
try {
    Invoke-NativeBuildStep cmake (@('-E','tar','cf',$archive,'--format=zip','--') + $files)
} finally {
    Pop-Location
}
$hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
[IO.File]::WriteAllText("$archive.sha256", "$hash  $([IO.Path]::GetFileName($archive))" + [Environment]::NewLine)
Write-Output "$archive  SHA256 $hash"
