# V9 联合寻路输入

这份数据支持从仓库自带的 V9 地面重新生成联合路网和二维世界地图。对应 Windows PC 1.0.0.28 的 SP_OW_Main。输入含已经通过静态审查的几何曲线和投影，不需要原始建筑模型或游戏进程。

| 文件 | 用途 |
|---|---|
| `v9-secondary.zip` | 二级主干、一级接入点、地块清单和建筑投影，共 5 个纯数据文件 |
| `requests.json` | 固定 144 条建筑群样本、36 条开发样本、6 条历史路线和 12 条缺口往返 |
| `held-out.json` | 额外 96 条独立建筑群样本，另有同类开发和回归请求。独立统计只计 `suite=random` |

## 从干净检出构建

在仓库根目录打开 PowerShell。安装 Visual Studio 2022 的 x64 C++ 工具、CMake、Node.js、Python 3.11 或更高版本和 NumPy。命令使用已有的 Python 虚拟环境。第一次构建 CMake 会取固定版本的 RecastNavigation，已有本地源码时可为两个构建命令指定 `-RecastSource`。

```powershell
$n = 'native/silver_navigation'
$py = '.venv/Scripts/python.exe'
$root = 'dist/silver_city/nav-reproduction'
$build = '.pytest_tmp/nav-reproduction'
$base = "$root/primary"
$bundle = "$root/bundle"
$assets = "$root/inputs"

npm ci --prefix plans/silver_city/map-viewer --ignore-scripts
Expand-Archive -LiteralPath "$n/fixtures/v9-secondary.zip" -DestinationPath $assets
& "$n/build.ps1" -Destination $base -BuildDirectory $build -Jobs 8 -MotionReview "$n/tests/v9-motion-review.txt"
& "$n/build.ps1" -Destination $bundle -BuildDirectory $build -Jobs 8 -StreetBundle $base -SecondaryLayer "$assets/secondary.json"
& $py -B "$n/tests/integration.py" "$bundle/silver_navigation.dll" "$bundle/map"
& $py -B "$n/tests/network_checks.py" $bundle "$n/fixtures/requests.json"
& $py -B "$n/preview/build.py" $bundle "$root/二维世界地图.html" --city "$assets/secondary.json" --buildings "$assets/buildings.png" --edition R3.1
```

请选择全新输出目录。复用主干时必须使用同一份 `streets.bin`，切点依赖编号、形状和方向。这里的 `-MotionReview` 读取已有的两个静态修正点，构建不运行行走模拟。生成的 HTML 带有离线数据，在新版 Edge 或 Chrome 中直接打开。

## 比较和独立检查

```powershell
Copy-Item -LiteralPath "$n/fixtures/requests.json","$n/fixtures/held-out.json" -Destination $root
& $py -B "$n/tests/network_compare.py" $base $bundle "$root/requests.json" "$root/paired" --rounds 4
& $py -B "$n/tests/network_results.py" "$root/requests.json" "$root/paired" $root
& $py -B "$n/tests/network_compare.py" $base $bundle "$root/held-out.json" "$root/validation/paired" --rounds 1
& $py -B "$n/tests/network_results.py" "$root/held-out.json" "$root/validation/paired" "$root/validation"
cmake --build $build --config Release --target sc_junction
& $py -B "$n/tests/network_audit.py" "$bundle/map" "$base/map" "$build/Release/sc_junction.dll" "$root/requests.json" "$root/audit.json" "$root/paired/before-0.json" "$root/paired/after-0.json"
& $py -B "$n/tests/network_audit.py" "$bundle/map" "$base/map" "$build/Release/sc_junction.dll" "$root/held-out.json" "$root/validation/audit.json" "$root/validation/paired/before-0.json" "$root/validation/paired/after-0.json"
& $py -B "$n/preview/network_report.py" $root "$assets/buildings.png" "$root/路线对比.html"
```

上面的两个包由相同源码构建，用于隔离联合索引的效果。[首轮发布记录](../NETWORK-RESULTS.md) 的旧版是独立保存的 R3.1 DLL。两个口径都使用同一份一级图。时间受 CPU、编译器和后台负载影响。

## 文件绑定

- 压缩输入 SHA-256 为 `ab93a0a2d76ed891129040410466afd0c9d26a2c0c45a8b72ebe9fd66309ea56`。
- `secondary.json` 的 SHA-256 为 `4dccf9e398c61691ff8359a673d0036c19b2e096d6a818af921e01eab0a78387`，输入工具核对对应的一级图和 `connections.json`。
- `buildings.png` 是 40 厘米分辨率的二维建筑碰撞投影。建筑用途和 SHA-256 记录在 `buildings.json`。投影不能代替三维可达性判断。
- 重新生成二级通路见[区域烘焙工具](../experiments/blocks/README.md)。更换地面版本后须重新生成全部关联输入。
