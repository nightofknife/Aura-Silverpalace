[CmdletBinding()]
param(
    [string]$Destination,
    [string]$BuildDirectory,
    [string]$RecastSource,
    [string]$Python,
    [int]$Jobs = 6,
    [string]$MotionReview,
    [string]$StreetBundle,
    [string]$SecondaryLayer
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot/../..").Path
if (!$Destination) { $Destination = "$root/dist/silver_city/native-planner" }
if (!$BuildDirectory) { $BuildDirectory = "$PSScriptRoot/build" }
if (!$Python) { $Python = "$root/.venv/Scripts/python.exe" }
if (!(Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Pass -Python with the path to Python and NumPy.' }
if ($Jobs -lt 1 -or $Jobs -gt 16) { throw 'Jobs must be in the range 1..16' }
$Destination = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Destination)
$BuildDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($BuildDirectory)
$map = Join-Path $Destination 'map'
if (Test-Path -LiteralPath $map) { throw 'Choose an independent destination for the navigation bundle.' }
if ($StreetBundle) {
    $StreetBundle = (Resolve-Path -LiteralPath $StreetBundle).Path
    if (!(Test-Path -LiteralPath (Join-Path $StreetBundle 'map/streets.bin'))) { throw 'Missing R3.1 street bundle' }
    if ($MotionReview) { throw 'A frozen street bundle already includes its original street inputs.' }
}
if ($SecondaryLayer) {
    $SecondaryLayer = (Resolve-Path -LiteralPath $SecondaryLayer).Path
    if (!(Test-Path -LiteralPath (Join-Path (Split-Path $SecondaryLayer) 'connections.json'))) {
        throw 'The audited secondary layer needs the matching connections.json'
    }
}
if ($MotionReview) {
    $MotionReview = (Resolve-Path -LiteralPath $MotionReview).Path
    $reviewCopy = Join-Path $Destination 'review.txt'
    if ($MotionReview -ne $reviewCopy -and (Test-Path -LiteralPath $reviewCopy)) {
        throw 'Destination already contains a motion review.'
    }
}
$cmakeOptions = @('-S', $PSScriptRoot, '-B', $BuildDirectory, '-G', 'Visual Studio 17 2022', '-A', 'x64')
if ($RecastSource) {
    $dir = (Resolve-Path -LiteralPath $RecastSource).Path
    $cmakeOptions += "-DSC_RECAST_SOURCE=$dir"
}
cmake @cmakeOptions
if ($LASTEXITCODE) { throw 'CMake configure failed' }
cmake --build $BuildDirectory --config Release -j 4
if ($LASTEXITCODE) { throw 'Building native planner failed' }
ctest --test-dir $BuildDirectory -C Release --output-on-failure
if ($LASTEXITCODE) { throw 'Planner tests failed' }
cmake --install $BuildDirectory --config Release --prefix $Destination
if ($LASTEXITCODE) { throw 'Planner install failed' }
$timer = [Diagnostics.Stopwatch]::StartNew()
if ($StreetBundle) {
    [IO.Directory]::CreateDirectory($map) | Out-Null
    $baseFiles = Get-ChildItem -LiteralPath (Join-Path $StreetBundle 'map') -File
    foreach ($source in $baseFiles) {
        if ($source.Name -notlike 'network*') {
            Copy-Item -LiteralPath $source.FullName -Destination $map
        }
    }
    $exportTime = 0.
    $baseBake = 0.
    $streetBake = 0.
} else {
    node --max-old-space-size=5500 "$PSScriptRoot/tools/export.mjs" $map
    if ($LASTEXITCODE) { throw 'V9 navigation export failed' }
    $exportTime = $timer.Elapsed.TotalSeconds
    & (Join-Path $Destination 'sc_bake.exe') $map $Jobs
    if ($LASTEXITCODE) { throw 'Road graph bake failed' }
    $baseBake = $timer.Elapsed.TotalSeconds - $exportTime
    & $Python -B "$PSScriptRoot/tools/road_input.py" $map
    if ($LASTEXITCODE) { throw 'Street input export failed' }
    $streetArgs = @($map, $Jobs)
    if ($MotionReview) {
        if ($MotionReview -ne $reviewCopy) { [IO.File]::Copy($MotionReview, $reviewCopy) }
        $streetArgs += $reviewCopy
    }
    & (Join-Path $Destination 'sc_streets.exe') @streetArgs
    if ($LASTEXITCODE) { throw 'Pedestrian graph bake failed' }
    $streetBake = $timer.Elapsed.TotalSeconds - $exportTime - $baseBake
}
if ($SecondaryLayer) {
    $networkStart = $timer.Elapsed.TotalSeconds
    $raw = Join-Path $BuildDirectory ('network-' + [guid]::NewGuid().ToString('N') + '.bin')
    try {
        & $Python -B "$PSScriptRoot/tools/network_input.py" $map $SecondaryLayer $raw
        if ($LASTEXITCODE) { throw 'Secondary connection indexing failed' }
        & (Join-Path $Destination 'sc_network.exe') $map $raw (Join-Path $map 'network.bin')
        if ($LASTEXITCODE) { throw 'Joined network bake failed' }
    } finally {
        if (Test-Path -LiteralPath $raw -PathType Leaf) { Remove-Item -LiteralPath $raw }
    }
}
$timer.Stop()
$files = @('silver_navigation.dll', 'sc_network.exe', 'License.txt', 'sc_bake.exe', 'sc_streets.exe', 'bindings.py', 'routing.py', 'silver_nav.h',
           'map/world.bin', 'map/graph.bin', 'map/inputs.json', 'map/streets.bin', 'map/streets.txt',
           'map/streets.json', 'map/street-junctions.csv', 'map/street-checks.csv', 'map/street-gaps.csv',
           'map/street-sides.csv', 'map/street-exposure.csv', 'map/street-summary.json')
if ($MotionReview) { $files += 'review.txt' }
$manifest = [ordered]@{ export_s=$exportTime; bake_s=$baseBake; street_bake_s=$streetBake; jobs=$Jobs; files=@{} }
if ($StreetBundle) { $manifest['reused_streets'] = $true }
if ($SecondaryLayer) {
    $files += 'map/network.bin'
    $manifest['network_bake_s'] = $timer.Elapsed.TotalSeconds - $networkStart
    $manifest['secondary_sha256'] = (Get-FileHash -LiteralPath $SecondaryLayer).Hash.ToLowerInvariant()
    $ties = Join-Path (Split-Path $SecondaryLayer) 'connections.json'
    $manifest['connections_sha256'] = (Get-FileHash -LiteralPath $ties).Hash.ToLowerInvariant()
}
foreach ($file in $files) {
    $path = Join-Path $Destination $file
    $manifest.files[$file] = @{ bytes=(Get-Item -LiteralPath $path).Length; sha256=(Get-FileHash -LiteralPath $path).Hash.ToLowerInvariant() }
}
$manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $Destination 'bundle.json') -Encoding utf8
Write-Output "Built offline planner at $Destination"
