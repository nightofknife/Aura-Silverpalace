# 白银之城 PC 地图与寻路复现

PC 1.0.0.28 的路沿栏杆、完好物件、独立查看器与复核命令见[主城路沿栏杆与宽路规划](../../../docs/pre-design/navigation-railings.md)。v7 会核对可破坏物分组、子件绝对位置和主城分区。碰撞阶段支持用 `GRAYBOX_DESTRUCTIBLE_ROOT` 指向独立的补充索引。打包时用 `GRAYBOX_VIEWER_OUTPUT` 指定独立的查看器输出目录。

早期的 v6 构建与居中路线示例见[稳定寻路与障碍核查](../../../docs/pre-design/navigation-stable.md)。新版按真实组件引用还原多实例，支持引擎基础形状、PCG 网格和普通组件的补充依赖。用新解析器重建时要重新执行碰撞索引、依赖提取和几何预处理。旧的二进制输入不包含凸体范围或普通空气墙记录。请将对照结果写到独立的 `NavigationRoot`。

流程覆盖 PC 1.0.0.25 主世界及其碰撞和移动道具依赖。输入是本机安装目录和同版本 `KeyBundle-1.0.0.25.zip`。仓库提供脚本、离线网页源码和压测基准。密钥、游戏包和生成数据留在本地。

## 环境

- Windows，Python 3.12 和 Node.js 24。
- `retoc` 0.1.5、`repak` 0.2.3。遇到 Oodle 压缩时，按工具要求在本机提供兼容的解压库。
- 完整解包约占用 22 GB，另留空间给临时解包和导航烘焙。输出和游戏安装放在同一卷时，读取 `.ucas` 可使用硬链接。跨卷会临时复制相应容器。

## 从游戏安装重建

从仓库根目录执行。将示例路径改为自己的安装、工具和密钥包路径。`GameRoot` 可以是含 `SilverPalace` 子目录的安装根目录，也可以直接传 `SilverPalace` 目录。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r plans/silver_city/reproduction/requirements.txt

.\plans\silver_city\reproduction\reproduce-pc.ps1 `
  -GameRoot 'D:\Games\Silver Palace' `
  -KeyBundle 'D:\Inputs\KeyBundle-1.0.0.25.zip' `
  -Retoc 'D:\Tools\retoc.exe' `
  -Repak 'D:\Tools\repak.exe' `
  -Python '.\.venv\Scripts\python.exe'
```

已有经验证的解包目录时，可直接从解包结果重新构建导航和网页。`-SkipBenchmark` 可略过压测。`-NavigationRoot` 可将重建结果写到独立目录，便于对比两次烘焙。

```powershell
.\plans\silver_city\reproduction\reproduce-pc.ps1 `
  -ReuseExtracted `
  -GameRoot 'D:\Games\Silver Palace' `
  -AssetRoot 'D:\Work\pc-1.0.0.25' `
  -Retoc 'D:\Tools\retoc.exe' `
  -Python '.\.venv\Scripts\python.exe'
```

## 流程与产出

| 阶段 | 处理与结果 |
| --- | --- |
| 解包 | 读取本地密钥包里的 GUID 映射，验证 IoStore 和 Pak 的目录。依据版本及更新顺序覆盖基础包，保留删除记录。定向导出主世界、静态网格和相关场景表。读取器的兼容处理限于临时副本。`asset-index.csv` 和 `pak-navigation-index.csv` 记载资源来自哪个容器。 |
| 碰撞 | 从 PC `global.utoc` 读取脚本类索引，解析主世界分块中的 FastGeo、普通组件和能够识别的复杂 Chaos 碰撞。按记录的实例变换恢复原始三角面。基于 FastGeo 的引用补解缺失的静态网格。 |
| 特殊阻挡体 | `BlockVehicle` 从角色步行几何移出。`AirWall` 保留为阻挡体，其上表面不参与可步行面生成。灰盒中两类以独立线框显示。待核验的大平面也有单独图层。 |
| 步行与互动 | 用 `agent-settings.json` 的参数烘焙 Detour 网格。解析快速升降、管道、升降梯、电车和缆车配置，再把可以定位的端点接入步行网格。车辆端点采用配置停靠位置，管道样条终点仍待实测。 |
| 验证 | 核对 Detour 数据回读、斜坡路径、原有两处异常阻挡体的顶面，以及移动端点的步行接入。PC 解包资料缺失或碰撞未解析的区域保留为未知。 |
| 网页 | `plans/silver_city/map-viewer/dist/pc/index.html` 是可离线打开的三维灰盒。黄色是互动起点或上车点，青色是移动后的目标位置。 |

默认导航产出在 `plans/silver_city/data/extracted/pc-1.0.0.25/navigation/`。主要文件是 `collision-and-walk.sqlite3`、`fastgeo-main/`、`walk-main.detour`、`walk-main-build.json` 和 `movement-*.json`。

## 单独运行寻路压测

```powershell
$env:GRAYBOX_NAV_SOURCE = (Resolve-Path 'plans/silver_city/data/extracted/pc-1.0.0.25/navigation').Path
node plans/silver_city/map-viewer/scripts/bench-pc-portal-routing.mjs 4
node plans/silver_city/map-viewer/scripts/bench-pc-portal-routing.mjs 4 --long
```

参数 `4` 把每边四个 Detour 分块组合起来，再用实际多边形连接拆开同一平面位置的不同楼层。原型离线计算区域内的出入口连接和样本目标的出入口表。在线计时包含端点贴网格、查表、组装整条走廊和生成拐点。长路线模式分别测已有目标表、借助预建出入口表接入新目标，以及临时生成目标表。报告保存在导航目录的 `bench-pc-portal-4.json` 和 `bench-pc-long-routes.json`。

[参考测试记录](benchmark-reference.json)来自 Ryzen 9 9950X 上的本地原型。最长样本约 2.94 公里，穿过 632 个导航多边形。16 条长路线中，新目标使用预建出入口表的实测峰值为 1.33 毫秒，临时建表的实测峰值为 12.78 毫秒。这些数值是样本峰值。快速上升测试使用固定的模拟动作耗时，桥接、飞行、班次和游戏内执行属于后续验证范围。
