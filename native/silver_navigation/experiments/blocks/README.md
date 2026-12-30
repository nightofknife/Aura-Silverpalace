# 建筑群二级通路

## R3.1 全城离线构建

使用 PC 1.0.0.28 的 V9 地面和配套 R3.1 街道构建。二级路通过一级有向边编号、弧长切点和行进方向连接。产物保存在独立目录。原生规划器不会自动读取该文件，行走器与局部避障没有变化。

从仓库根目录运行。需要 Visual Studio 2022 x64、CMake、同版 RecastNavigation、Python 3.11 或更高版本，Python 环境需要 NumPy、SciPy、Shapely 2、Pillow 和 OpenCV。如果已有配置过且打开 BUILD_TESTING 的原生构建目录，可以省略 CMake 配置步骤。需要同版 FastGeo 投影及其配套 JSON，生成方法见 [原生规划器说明](../../README.md)。

```powershell
$base = 'dist/silver_city/pc-nav-junctions-1230/release'
$build = '.pytest_tmp/nav-blocks-1230/build'
$img = 'dist/silver_city/pc-nav-r3-static-1230/buildings.png'
$work = '.pytest_tmp/nav-secondary-rebuild'
$out = 'dist/silver_city/secondary-rebuild'
cmake -S native/silver_navigation -B $build -G 'Visual Studio 17 2022' -A x64 -DBUILD_TESTING=ON
& .venv/Scripts/python.exe -B native/silver_navigation/experiments/blocks/build_city.py $base $build $img $work $out
```

1. survey_city.py 分带扫描整张 Detour 地图。各带交界包含一排重叠点，逐点核对坐标和面编号后重映射邻接。sc_block_regions 在合并图上由一级步道向外求距离，剥离沿街 4.2 米范围后按网格连通分区。已完全落在一级路网 10 米内的地块无需新路。没有连接到一级主干的孤立地面不参与覆盖率分母。
2. 区域分级依据实际重叠的地面。高度跨度至少 3 米，同一 XY 上下表面净高差至少 192 厘米，重叠样点至少 32 个且达到 100 个或占比达到 0.3%，用密档。其他地块用中档。先生成可贯通的路，再补支路和回环。位置编号按地块大小自动分配，不能跨地面版本沿用。
3. 最大连通地块同时覆盖城郊和野外，按 66 米邻域建筑投影占比至少 3.5% 选取服务区域。该处在 50 厘米图上合并邻近搜索点，再回原图拟合实际曲线。普通部分按中档生长，在重叠楼层周围 48 米内补密档。页面按地块最高采用档位着色。建筑投影只用于限定城郊需求，不能证明可通行。
4. recover.py 复查较大覆盖缺口。pockets.py 在深巷入口左右寻找替代接入站位。stitch.py 将各街区合并，检查跨街区的同层交叉。发生冲突时联合调整两个切点，必要时接到同一个一级岔口上已经分出的转弯曲线。上下层投影交叉不产生新连接。
5. audit_city.py 重新从磁盘加载数据。每条中心线、每条转向以及向接入道路延伸的组合都通过双向地面扫掠。核对一级反向边、切点偏移、父路顺序和切线角差。任一条发布曲线需能通过其父路的起端返回一级。同时检查是否有未建节点的同层交叉。网页中轨迹坐标按厘米取整，完整 XYZ 与地面证据保存在 secondary.json。

完整运行需要一个空的工作目录。各步骤日志和用时分别保存在该目录和 times.json。全城输出的 connections.json 记录正反向边与切点。districts.csv 的 linked 为已接入，gap 为达到支路深度仍未通过检查，local 为短途，small 为超出 10 米的面积不足 8 平方米，road 为邻近车道的疑似分隔地面。后面三类均保留缺口数据。覆盖率按采样点统计，不代表实机行走成功率。

## 三处密度试验

独立的静态试验使用 PC 1.0.0.28、SP_OW_Main、V9 和 R3.1。输出是可复核的分层路线和预览数据。规划器运行时不会自动载入这些试验路线。原有街道、普通地面搜索、局部避障和角色行走逻辑保持原样。

## 复现

需要已有 R3.1 构建产物与对应 CMake 构建目录。基础地图构建方式见 [原生规划器说明](../../README.md)。额外的 Python 依赖有 SciPy、Shapely 2 和 NumPy。以下命令从仓库根目录运行，按本机目录调整前三个路径。

```powershell
$base = 'dist/silver_city/pc-nav-junctions-1230/release'
$build = '.pytest_tmp/nav-blocks-1230/build'
$overlay = 'dist/silver_city/pc-nav-r3-static-1230/buildings.png'
$root = 'native/silver_navigation'
$exp = "$root/experiments/blocks"
$out = 'dist/silver_city/blocks-trial'
$work = '.pytest_tmp/blocks-trial'
$py = '.venv/Scripts/python.exe'
cmake --build $build --config Release --target sc_block_grid sc_junction -j 4
& $py -B "$exp/bake.py" $base "$build/Release" $work $work
& $py -B "$exp/audit.py" $base "$build/Release" $work "$work/blocks.json" $out
& $py -B "$root/preview/build.py" $base "$out/trial.html" --blocks "$out/blocks.json" --edition R3.1 --buildings $overlay
```

如无同版建筑投影，省略最后的 `--buildings $overlay`。不影响选线。只要楼层查询、采样范围或输入地图改变，都要重新生成网格。只修改选线策略时可给 bake.py 添加 `--reuse` 复用同一批已验证的采样。可选的 `node native/silver_navigation/preview/blocks_sheet.cjs <HTML> <PNG>` 使用本地 Playwright 生成对照图。可通过 PW_CORE 和 PW_EXE 指定 playwright-core 模块及 Chromium 的路径。

## 生成方法

1. 只指定三个矩形研究窗口。C++ 在每个窗口按 50 厘米网格列出不同高度的可用导航面，去掉车道带与额外净空不足 25 厘米的点。两点必须能沿地面双向直通，并检查地形和中途高度，才建立八邻域候选连接。楼层独立编号。
2. 将 R3.1 沿街和转向曲线投到采样网格，计算沿可达地面到一级步道的距离。试验取各窗口剔除 4.2 米沿街范围后的最大连通核心，接入口可延伸回步道。每个样区的三种密度使用相同采样点。图上的街区名称是位置参考。
3. 通过离障碍物的余量场和坡度权重让候选路线偏向通路中央。按内部可服务范围选择出入口，先连通不同街口，再补充回环和支路。疏、中、密三档依次降低未覆盖深度筛选值至 34、20.4、11.8 米。贯通候选允许提前入选，中档在补支路后增加一次有两个出口的候选搜索。筛选值不代表相邻道路的间距。
4. 每次加密都保留此前曲线。候选须能带来新的可达面积，避免把已有步道平移几米重复铺设。对中心线做多尺度平滑，两端分别尝试左右相切的三次曲线。不能接出完整两侧的候选不会发布。通路允许降速弯，最小半径筛选值 1.4 米。转向、干线以及实际拼接用原生地面扫掠和高度剖面双向检查。没有使用行走模拟。
5. audit.py 从文件重读中心线和转向，核对一级边号、弧长位置、父通路、方向、楼层、接缝、里程、覆盖率。额外检查穿过转弯后延续到父路的组合路径。blocks.json 中 stem、turns 分别保存同一条通路的中心线和分流线，line 为世界 XYZ 厘米，faces 为正反向地面证据。tie 中 edge 和 offset 指向一级有向边及其沿线位置，host 为 B 开头时 station 指向同一街区内已生成的二级中心线。路网切点为逻辑分割，一级原始数据保持不变。

## 指标解释

- 10 米内接入率按采样点计算。对新旧道路使用相同的三维近邻投影与有向双通的采样网格，沿相邻点的三维距离求最短距离，统计小于等于 10 米的比例。半米离散化和八邻域方向均有误差，不代表精确到达率，也不包含其他孤立地面、特殊设备或实时障碍。
- 覆盖缺口通过二维投影展示，同一 XY 任一高度未覆盖都可显示。标高按钮按已烘焙曲线的 Z 分组，便于观察高低路线，统计始终覆盖整个样区。
- 通路数按共享中心线计，长度含两侧的分流和转向，双向共用几何只计一次。每个接入一级主干的出口通常有两个切点。点击紫线可选择曲线并核对楼层、转向半径与净空。
