# 主城路沿栏杆与宽路规划

2026-12-17，Windows PC 1.0.0.28，`SP_OW_Main`。所有位置用游戏世界脚底 XYZ 厘米，Z 向上。v7 独立于 v6 保存。角色移动控制器已用 v7 跑完一圈，最终停点和朝向未达到验收条件。

## 复测入口

本地导航目录为 `plans/silver_city/data/extracted/pc-1.0.0.28/navigation-obstacles-v7/`，网格修订为 `050cf0d463106a76454c5a264c6062d62edad436c4b11eecd0a1c3960e4fe8a7`。默认步行策略为 `stable`，规划修订为 2。

导航数据、录像和查看器留在本机。以下交接文件位于 `dist/silver_city/pc-navigation-railing-28/`。打开 `viewer/index.html`，在“翻越候选”中搜索 `V107456`，点击“定位附近”。绿色是步行面，灰色是碰撞几何，粉色是待验证的跨越连接。这个单文件页面约 253 MB。

推荐从原环线 `dist/silver_city/hill-20261217/line.json` 的第 65 点直接规划至第 79 点。编号从零起算，限定要替换的区间。不要把被替换的旧拐点当作必经点。两个端点之间是一条连续步行走廊。下例用于离线复核，现场改道时应从当前脚底重新算起。

```python
from plans.silver_city.src.services.navigation_planner import NavigationPlanner

data = "plans/silver_city/data/extracted/pc-1.0.0.28/navigation-obstacles-v7"
revision = "050cf0d463106a76454c5a264c6062d62edad436c4b11eecd0a1c3960e4fe8a7"
start = [164486.34040341745, 23132.030822752633, 32172.561645507812]
end = [169730.18713230445, 26191.02456160027, 32113.827514648438]
with NavigationPlanner(data) as nav:
    route = nav.plan(start, end, map_version="1.0.0.28", mesh_revision=revision,
                     route_style="stable", grounded=True, capabilities=[])
    if route["status"] != "ok":
        raise RuntimeError(route)
    walk, = route["segments"]
    print(walk["corners_cm"], walk["planned_stability"])
```

交接摘要 `handoff.json` 包含输入和实录摘要、版本、候选对照以及各文件名。推荐段 `recommended.json` 有 17 个走向点和按地面读取的高度列。完整走廊 `recommended-corridor.json` 有 30 个多边形和 29 条有序共享边。替换后整圈 `recommended-loop.json` 保留了其他区间，实际采样时投影到新版步行面。原来的第 79 点现在是第 81 点。文件中的路线版本只代表产生它的离线会话。切换网格必须重新定位并取得当前会话的 `route_revision`，不能继承其他进程的面号、路线版本或翻越许可。

跟随时沿当前走廊取得 Z。拐点之间的 Z 线性插值会遗漏台阶和路缘变化。角色移动控制器支持 `GroundPath.from_navigation(route, map_version="1.0.0.28", mesh_revision=revision, allow_grade=True, planner=nav)`。保持同一规划器会话，局部目标序号独立于走廊更新次数。局部容差由调用方给定。

## 为什么选第 65 点

栏杆局部对照 `gate.png` 和提前并道对照 `approach.png` 用相同比例的世界 XY 绘制。紫线取自旧路线的实机记录 `hill_live11`。对旧环线全部 99 段按不超过 5 cm 步进，只有 75→76 被补入的碰撞挡住。直接替换 75→79 会从开口中部通过，但更早在 (165428, 23404) 的垃圾桶附近仍只剩 22.96 cm 步行面余量。提前转向更宽的路可以一起避开窄弯。

| 替换区间 | 整圈水平距离 | 12 组模拟到达且无碰撞 | 最小模拟余量 | 模拟平均耗时 |
|---|---:|---:|---:|---:|
| 75→79 | 625.30 m | 12/12 | 16.97 cm | 131.56 s |
| 67→79 | 624.98 m | 12/12 | 54.41 cm | 130.47 s |
| **65→79** | **631.40 m** | **12/12** | **67.68 cm** | **130.43 s** |

以上为角色移动控制器交付的 PC 键鼠离线模拟 `dist/silver_city/hill-20261217/offline-loop-050cf0d46310/comparison.json`，用 `pc-look-0.3.0` 在相同网格上比较。后两条相差约 0.05 秒，按稳定性优先选 65→79。模拟最小余量包含实际执行偏差。地图侧按中心线回放 12,673 步，整圈最小步行面余量 87.89 cm，替换段含端点最小余量 122.15 cm，最大转角 32.58°。

### 实机回执

角色移动控制器在同一网格上实机验证一次，沿推荐线跑完 631.40 m，期间未停步、未重规划。记录在 Y=25180 cm 处的插值 X 为 169841.49 cm。该采样截面与下文的栏杆端点连线略有不同。最终停点水平误差 39.57 cm，超出 35 cm 容差，朝向也未通过。回执 `path_ok=true`，`position_ok=false`，`aim_ok=false`。完整记录见移动侧 `docs/research/pc-wide65-observation.json`。

只复查开口时可用 75→79 `gate.json`。正向水平约 44.18 m，最小余量 215.82 cm，反向最小余量 214.78 cm。两侧栏杆轴线端点间距 594.25 cm，中点 (169850.55, 25237.57)。计划线在 (169851.06, 25237.59) 穿过，离中点约 0.51 cm。这是几何对照精度，无法据此推断操控精度或角色净空。

此前的花盆街道 `street.png` 也受影响。旧版约 74.79 m 的线在 (175593, 41693) 附近遇到另一组 1029 型栏杆。新版自动选择约 82.00 m 的外侧宽路 `street.json`，含端点最小余量 333.84 cm，最大转角 24.80°，全程高差约 14.53 cm。相同网格的 `short` 约 72.66 m，局部贴边，地面高差约 70 cm。原平缓备选线离线仍可通过。

## 碰撞依据

此前的普通组件和 FastGeo 都没有放置这排路沿栏杆。后面约 7.8 米的高围栏是另一排。PC 生效资源中，`C_DOGroupSheet` 记录可破坏物分组，`C_DOInstanceSheetName` 记录子件的绝对世界位置、旋转和各质量档模板。`DT_DestructableObjectTemplateTable` 给出默认网格和附加体积。按主城 16 份工作区记录与 80 份分区文件交叉核对，603 个组和 360 个单件展开为 6,752 个唯一实例，排除其他区域 123 条。子件只应用一次世界变换，保留俯仰、偏航和翻滚。分区包围盒仅用于校验归属。

本例组 `1001411045000` 有三段 1030 型低栏杆，子件末位依次为 3、1、2。最后一段的本地原点为世界 (169333.75, 25219.41, 32114.80)，偏航 2.25°。模型 `SM_Gen_Prop_Fence_Destruction_B_Merge_Metal_01` 的简单凸体长 220、厚 10、高 98 cm。查看器高度从候选起跳侧的地面量起，受局部地形和体素化影响。

对两次旧线实录 `dist/silver_city/hill-20261217/railing.json` 核验了源轨迹摘要。取 X 在 169250 至 169557.1 cm 的 14 和 21 帧，两次贴栏方向约为 2.250° 和 2.253°。脚底 XY 中心到简单碰撞体的距离中位数为 42.03 和 42.02 cm，与此前两处石花盆的 42.10 和 42.06 cm 接近。按模板附加盒计算为 38.64 和 38.63 cm。因此优先采用模型 `BodySetup`，不叠加模板盒或角色半径。两次局部偏离峰值约为 170.09 和 171.52 cm。另一次车辆干扰没有写进静态碰撞。

| 主城模型类别 | 完好时纳入 | v6 采样命中内部步行面的实例 | v7 同点命中 |
|---|---:|---:|---:|
| 1029、1030 低栏杆 | 3,690 | 3,222 | 0 |
| 垃圾桶 | 857 | 468 | 0 |
| 其他金属路障 | 116 | 60 | 0 |
| 路牌 | 271 | 230 | 0 |
| 纸箱 | 1,436 | 463 | 0 |
| 陶罐 | 49 | 18 | 0 |
| 合计 | 6,419 | 4,461 | 0 |

完整采样 `destructible-probes.json` 覆盖 8,709 个凸体，低栏杆纵向 8%、25%、50%、75%、92% 各测一次，其他部件测中心，合计 23,469 列。以 XY 误差不超过 0.5 cm、Z 从底面下 20 cm 至顶面下 20 cm 为命中。一个实例命中多次仅计一次。旧面可能是孤岛，不能把数量直接解释成实机会撞到的次数。原有花盆、花坛、树和路灯另 16,310 个已测实例均未命中内部步行面。

仅采用有简单碰撞且未显式忽略或重叠 Pawn 的完好模型。333 个缺少默认静态网格的鸽子、特效等实例已排除。低纸箱中有 5 个在初次烘焙后仍出现内部步行面。新版只在栅格化副本里把低物件的最小高度设为跨步高度再加 3 个高度格，当前为 60 cm，XY 和底面下限不变。原几何、查看器和翻越测量都使用实际尺寸。

## 规划与证据边界

1. 新索引沿用 `stable`。中短步行段在余量较小或转角偏大时，再沿宽共享边比较多个可选通行位置。旧走廊和新走廊使用相同代价比较。宽弯处可将一次较大转向拆成两次，要求新线保持原楼层、按顺序穿过开口并复查局部余量。
2. 发布路线前以不超过 20 cm 的步长读取具体三角面的高度。连续地面突变或实际移动投影不符时，在本次请求里避开对应的有向入口，最多重试两次。找不到可验证的替代线时报告 `coverage_unknown`。此次抽样有一条长坡在同一面内约 20 cm 距离跳高约 53 cm，绕开该处后通过。没有改写原始地形。
3. 全图抽样 `navigation-check.json` 覆盖 48 条街区、32 条多层和 16 条长路线，共 265,212 步，最大相邻高度变化 30.09 cm 以内，孤岛返回 `coverage_unknown`。首次跨城规划仍可能耗时数秒，保持规划器常驻，按活动版本更新路线。不要逐帧重新初始化。
4. 当前有 130,803 个几何翻越候选，双向合计 261,606 个方向，实测授权为 0。默认步行不会翻越。可破坏物实际是否加载、是否已破坏以及其他模板运行时的角色响应尚未全面实测。仍有 2,360 个未解码的 FastGeo 碰撞对象、3,624 条缺少可用形状的普通组件记录，保留 `coverage_complete=false`。临时车辆、NPC 和实时障碍状态需另行处理。

## 本地重建与检查

离线导出按 `destructible` 角色选取两张实例表和模板。完整导出时使用 `GRAYBOX_ASSET_ROOT` 的两个索引。在本机稀疏副本上，额外的 113 个输入及校验值保存在独立网格的 `.work/destructible-source`，可通过 `GRAYBOX_DESTRUCTIBLE_ROOT` 指向它。普通组件与 FastGeo 仍按[既有流程](../../plans/silver_city/reproduction/README.md)准备。完整重建应使用新的输出目录，保留复查样本。缺失部分表、分区不一致、重复或条件不明的子件会使此次构建失败，防止无声丢失。旧快照完全没有三张表时，保留较早的构建方式。

以下命令检查已建成的 v7，生成的探测、路线与查看器报告只写入指定位置。

```powershell
$root = 'plans/silver_city/data/extracted/pc-1.0.0.28'
$env:GRAYBOX_NAV_SOURCE = (Resolve-Path "$root/navigation-obstacles-v7").Path
$env:GRAYBOX_RECAST_STAGE = "$env:GRAYBOX_NAV_SOURCE/.work/recast"
$env:GRAYBOX_PYTHON = (Resolve-Path '.venv/Scripts/python.exe').Path
$env:GRAYBOX_VIEWER_OUTPUT = 'dist/silver_city/pc-navigation-railing-28/viewer'
$js = 'plans/silver_city/map-viewer/scripts'
node "$js/check-pc-destructibles.mjs" "$root/navigation-obstacles-v6"
node "$js/check-pc-obstacles.mjs" "$root/navigation"
node --max-old-space-size=6200 "$js/check-navigation.mjs"
& $env:GRAYBOX_PYTHON -B -m pytest -p no:cacheprovider -q tests/test_silver_fastgeo.py tests/test_silver_destructibles.py tests/test_silver_navigation.py
node --max-old-space-size=5400 "$js/build.mjs" --pc
```
