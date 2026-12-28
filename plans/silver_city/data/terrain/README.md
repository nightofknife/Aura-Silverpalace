# PC 行走地形附加数据

主地图仍提供可行区域、分层、单向连接和步高约束。每个 `<mesh_revision>.json.gz` 只为行走候选增加地形代价，不改网格或特殊通行方式。数据使用游戏世界 XYZ 厘米，Z 向上。

## 生成与打包

在仓库根目录运行，先按地图复现说明准备相同的原始三角面和目标地图。

```powershell
$base = "plans/silver_city/data/extracted/pc-1.0.0.28"
node plans/silver_city/map-viewer/scripts/build-terrain.mjs "$base/navigation-walk-v8" "$base/navigation-obstacles-v7/.work/recast"
node plans/silver_city/map-viewer/scripts/build-terrain.mjs "$base/navigation-walk-v9" "$base/navigation-obstacles-v7/.work/recast"
```

第三个可选参数为独立输出文件路径。省略时写入 `plans/silver_city/data/terrain/<mesh_revision>.json.gz`。发布时保留该相对目录和 `map-viewer/scripts/navigation-terrain.mjs`，不需要分发原始几何。另一个网格修订需要重新生成自己的文件。生成器校验 `precision-build.json` 的顶点、三角面、来源摘要和 `navigation-index.json` 的网格及台阶来源摘要。

两版均计入测量支持的原始平面。v9 还使用 `selected-plane-supports.json` 已选中的 142 个实例，按原始位姿重建并比对 `walk-main-build.json` 中的选集和几何摘要。未通过烘焙审核的其他平面不参与规划。

| 导航版本 | 网格修订前缀 | 剖面数 | 连续落差段 | 窄高台边段 | 压缩包 SHA-256 前缀 |
| --- | --- | ---: | ---: | ---: | --- |
| v8 | `0a2998c976d5` | 890,859 | 2,642 | 6,441 | `9bcc18d4b093` |
| v9 | `fc6be2b23725` | 891,173 | 2,642 | 6,474 | `851a64fc6bfa` |

导航进程启动时自动加载对应版本。独立部署可在启动前设置环境变量 `SILVER_NAV_TERRAIN` 为单个文件的绝对路径，也可在 Node 调用中使用 `loadMesh(root, {terrain: path})`。用 `loadMesh(root, {terrain: false})` 做无附加数据对照。加载后查看 `mesh.meta.terrain.available`、`sha256`、`compound` 和 `strip`。缺失、损坏、地图修订、来源或角色尺寸不符时保留原导航能力并给出失败原因。驻留进程更换数据后需重新启动导航工作进程。

## 识别和使用

- 先在原始近垂直边沿两侧取最高近水平支撑面。沿边的剖面间距不超过角色半径。遇到上方覆盖、缺少支撑或高度不连续的证据时跳过。几何证据不使用资产名、关卡坐标和路线日志。
- 对半径 42 厘米、步高 45 厘米的角色，在边沿外约 12 厘米处检查首个 27 至 48 厘米落差。按 701 厘米每秒和 20 Hz 下 3 帧的距离观察后续约 105 厘米。若再遇独立下沿，累计超过 48 厘米，记为 `compound`。近步高的边沿若在内侧约一个转弯半径内回到低处，记为 `strip`。正常小台阶和单一宽平台不因高度累计而被统一封闭。
- `mesh.terrain.cost(a, b)` 返回额外等效厘米。按地形边缘两侧一个角色半径加一帧急跑距离作为缓冲。按方向对靠边、上行、下行分开计价。连续落差的下行权重较高。重叠段取最强风险，跳过不同楼层。局部搜索、稳定路线、耗时路线候选及实际模拟轨迹使用同一规则。最终 ETA 和装置冷却不包含这些偏好项。
- `mesh.terrain.measure(points)` 返回 `terrain_cost_cm`、`drops`、`max_drop_cm`。后两项分别是触及缓冲区的原始边数量和最大观测剖面落差，不能解释为实机离地次数或角色脚底的实际下降高度。

这些参数是保守的几何筛选和选路偏好。原始数据为 PC 1.0.0.28，胶囊和速度依据 Windows PC 角色移动测试。未建模形变、动态物体、任意斜坡或所有可能的离地条件。若没有更合适的通道，合法且可通行的原路线仍能被选中。

## 离线测试

```powershell
node --test plans/silver_city/map-viewer/test/navigation_terrain.test.mjs
```
