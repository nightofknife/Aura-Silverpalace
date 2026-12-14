[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$GameRoot,
    [string]$KeyBundle,
    [string]$Retoc = 'retoc.exe',
    [string]$Repak = 'repak.exe',
    [string]$Python = 'python.exe',
    [string]$AssetRoot = (Join-Path $PSScriptRoot '../data/extracted/pc-1.0.0.25'),
    [string]$NavigationRoot,
    [switch]$ReuseExtracted,
    [switch]$SkipBenchmark
)

$ErrorActionPreference = 'Stop'

function Find-Application([string]$Tool) {
    return (Get-Command $Tool -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
}

function Invoke-Step([string]$Title, [string]$Executable, [string[]]$Arguments) {
    Write-Host "`n$Title"
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Title 失败，退出码 $LASTEXITCODE。"
    }
}

$game = (Resolve-Path -LiteralPath $GameRoot).Path
$globalToc = Join-Path $game 'SilverPalace/Content/Paks/global.utoc'
if (!(Test-Path -LiteralPath $globalToc -PathType Leaf)) {
    $directToc = Join-Path $game 'Content/Paks/global.utoc'
    if ((Split-Path $game -Leaf) -ne 'SilverPalace' -or !(Test-Path -LiteralPath $directToc -PathType Leaf)) {
        throw 'GameRoot 下缺少 SilverPalace/Content/Paks/global.utoc。也可直接传入 SilverPalace 游戏目录。'
    }
    $globalToc = $directToc
    $game = Split-Path $game -Parent
}

$pythonExe = Find-Application $Python
$retocExe = Find-Application $Retoc
$nodeExe = Find-Application 'node.exe'
$npmExe = Find-Application 'npm.cmd'
$assetRootPath = [IO.Path]::GetFullPath($AssetRoot)
$navRootPath = if ($NavigationRoot) { [IO.Path]::GetFullPath($NavigationRoot) } else { Join-Path $assetRootPath 'navigation' }
$work = Join-Path $navRootPath '.work'
$viewer = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../map-viewer')).Path
$pythonScripts = Join-Path $PSScriptRoot 'python'
$jsScripts = Join-Path $viewer 'scripts'

if ($ReuseExtracted) {
    foreach ($file in @('asset-index.csv', 'pak-supplement/SilverPalace/Content/TableData/Binary/Client/p_ductinstanceobject.data')) {
        if (!(Test-Path -LiteralPath (Join-Path $assetRootPath $file) -PathType Leaf)) {
            throw "复用目录中缺少 $file。"
        }
    }
} else {
    if (!$KeyBundle) { throw '请通过 -KeyBundle 指定本地 KeyBundle-1.0.0.25.zip。' }
    $bundlePath = (Resolve-Path -LiteralPath $KeyBundle).Path
    $repakExe = Find-Application $Repak
}

New-Item -ItemType Directory -Path $assetRootPath, $work -Force | Out-Null
$env:GRAYBOX_GAME_ROOT = $game
$env:GRAYBOX_ASSET_ROOT = $assetRootPath
$env:GRAYBOX_NAV_SOURCE = $navRootPath
$env:GRAYBOX_WORK = $work
$env:GRAYBOX_RECAST_STAGE = Join-Path $work 'recast'
$env:GRAYBOX_MEMBERSHIP_ROOT = Join-Path $assetRootPath 'pak-supplement'
$env:GRAYBOX_AGENT_SETTINGS = Join-Path $PSScriptRoot 'agent-settings.json'
$env:GRAYBOX_PYTHON = $pythonExe
$env:GRAYBOX_RETOC = $retocExe
$env:GRAYBOX_REPAK = if ($ReuseExtracted) { $Repak } else { $repakExe }

Invoke-Step '检查 Python 依赖' $pythonExe @('-c', 'import cryptography, numpy, scipy')
Invoke-Step '安装地图查看器依赖' $npmExe @('--prefix', $viewer, 'ci')

if (!$ReuseExtracted) {
    Invoke-Step '解包 PC 主世界和相关静态网格' $pythonExe @((Join-Path $pythonScripts 'export_pc_navigation.py'), $bundlePath)
    Invoke-Step '重试未完整读取的资源' $pythonExe @((Join-Path $pythonScripts 'retry_pc_navigation_assets.py'), $bundlePath)
    Invoke-Step '解包 PC 场景和移动道具补充表' $pythonExe @((Join-Path $pythonScripts 'export_pc_navigation.py'), $bundlePath, '--pak-only')
}

Write-Host "`n读取 PC 全局脚本类索引"
& $retocExe print-script-objects $globalToc | Set-Content -LiteralPath (Join-Path $work 'script-objects.txt') -Encoding utf8
if ($LASTEXITCODE -ne 0) { throw '读取 PC 全局脚本类索引失败。' }

Invoke-Step '定位主世界 FastGeo 分块' $pythonExe @((Join-Path $pythonScripts 'index_inputs.py'), 'collision')
Invoke-Step '整理 PC 移动配置表' $pythonExe @((Join-Path $pythonScripts 'index_inputs.py'), 'movement')
Invoke-Step '解析步行和互动移动端点' $pythonExe @((Join-Path $pythonScripts 'export_movement.py'))
Invoke-Step '恢复 FastGeo 原始碰撞' $pythonExe @((Join-Path $pythonScripts 'recover_fastgeo.py'))

if (!$ReuseExtracted) {
    Invoke-Step '补解地图引用的静态网格' $pythonExe @((Join-Path $pythonScripts 'export_pc_collision_dependencies.py'), $bundlePath)
    $dependencies = Get-Content -LiteralPath (Join-Path $navRootPath 'collision-dependencies.json') -Raw | ConvertFrom-Json
    if ($dependencies.added -gt 0) {
        Invoke-Step '用补充网格重建 FastGeo 碰撞' $pythonExe @((Join-Path $pythonScripts 'recover_fastgeo.py'))
    }
}

Invoke-Step '导出常规组件碰撞' $pythonExe @((Join-Path $pythonScripts 'export_collision.py'))
Invoke-Step '分离空气墙、车辆阻挡体和待核验大平面' $pythonExe @((Join-Path $pythonScripts 'classify_generated_slabs.py'))
Invoke-Step '准备 Recast 几何' $pythonExe @((Join-Path $pythonScripts 'prepare_recast_input.py'))
Invoke-Step '烘焙步行网格并绑定移动端点' $nodeExe @((Join-Path $jsScripts 'build-recast.mjs'))
Invoke-Step '复测可走斜面' $nodeExe @((Join-Path $jsScripts 'check-slope-review.mjs'))
Invoke-Step '复测 PC 阻挡体和移动接入点' $nodeExe @((Join-Path $jsScripts 'check-pc-graybox.mjs'))
Invoke-Step '构建离线 PC 灰盒网页' $npmExe @('--prefix', $viewer, 'run', 'build:pc')

if (!$SkipBenchmark) {
    $benchmark = Join-Path $jsScripts 'bench-pc-portal-routing.mjs'
    Invoke-Step '测试街道、重叠楼层与快速上升' $nodeExe @($benchmark, '4')
    Invoke-Step '测试跨城长路线' $nodeExe @($benchmark, '4', '--long')
}

Write-Host "`nPC 灰盒网页 $(Join-Path $viewer 'dist/pc/index.html')"
Write-Host "导航数据与测试报告 $navRootPath"
