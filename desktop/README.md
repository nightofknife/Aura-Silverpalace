# 白银之城助手 · WPF

双击主程序时，Windows 会按系统设置请求管理员授权。取消后不会启动。主程序和后台程序的启动清单都要求管理员权限，进程入口也会检查当前权限。

Windows x64 的便携版由 WPF 主程序和一个私有的 Python 后台进程组成。入口在 [MainWindow.xaml](SilverCity/MainWindow.xaml)，界面用 [WorkerClient](SilverCity/WorkerClient.cs) 通过标准输入输出传递每行一条的 JSON 消息。[后台入口](worker.py)只接受列出的操作，直接复用咖啡、红藤、战斗和历练服务。项目已有的本机桥接是实机功能的前提。

## V0.3 与常驻宿主

助手本体和常驻宿主独立分发。桌面版内置 Python、.NET、Node.js 和红藤原生推理库。首页的基础桥接状态及离线环境检查不能证明每个玩法的接口均可用。咖啡工坊和红藤秘弈在启动时分别检查宿主能力。红藤续局只使用不领奖的会话。详见[咖啡工坊](../docs/coffee-workshop.md)和[红藤秘弈](../docs/red-vine.md)。

## 日常奖励收取

从首页或「大世界 → 日常奖励收取」选择「只检查」或「领取所选奖励」。角色需在大世界自由活动，游戏窗口需失焦且未最小化。每次只执行一轮，按城市地产、日常活跃、侦探行令的顺序处理选中项。地产同时收取房产证券和情报收益，领取后冷却 5 分钟。

[Aura 任务](../plans/silver_city/tasks/daily_rewards.yaml)默认勾选三类并尝试实际领取。只查看状态时请传入 `preview=true`。助手不代做任务、不购买等级。遇到未知弹窗或无法确认的回执时停止，请先核对游戏内记录。

## 自动战斗

从首页或左侧「大世界 → 自动战斗」打开[任务页](SilverCity/CombatPage.cs)。[后台](training.py)提供关卡目录、难度和单份费用，逐项验证选关与战斗开关。

- **普通关卡**从大世界进入。默认一阶、2 份。按奖励份数计算，每份 30 精力，先用双倍，余一份用单倍。3 份对应 ×2、×1 两场，合计 90 精力。开始前显示费用确认。余额只够一份时用单倍，低于 30 精力停止，不补充精力。领取进度以实际扣费、物品和退出结果为准。中断后请核对已领份数，再填写剩余目标。
- **重案回顾 → 告别与焚毁**在同一「关卡历练」页选择。可以从大世界、历练目录或本关选阶页启动。默认二阶、1 份，单场只领 ×1，每份 60 精力。目标 1 至 3 份。每轮按当前可领取次数和精力检查。结算后核对扣费、胜利页和本周可领取次数减一，再决定是否继续。周次数用完、精力不足、弹窗不符或领取结果未确认都会停止。推荐用侦探。
- **当前战斗**只接手已经开始的战斗，脱战或 5 分钟时结束，不选关、不领奖。
- 两个模式都要求游戏内进攻辅助和辅助化解关闭。普通关卡与当前战斗可分别设置格挡、闪避、E 和 Q，E 和 Q 共用 5 秒间隔。重案回顾采用同一战斗模块，禁用 E，Q 按实际可用状态释放，保留格挡、闪避和 Q 的独立开关。

## 构建

构建使用 Python 3.13 x64、.NET 9 SDK、Visual C++ x64、Windows SDK 和 Node.js 22 x64。请从包含打包数据的 `main` 构建。原始 `V0.3` 标签的源码缺少下列数据，已发布的 Windows 便携包包含这些文件。

仓库的 [data 目录](../plans/silver_city/data) 已包含 PC V9 寻路网格、与网格修订号匹配的地形、`traffic/sp_ow_main.npz` 和移动配置与模型。源码寻路可直接读取 `walk-main.detour.gz` 和 `navigation-vaults.json.gz`，打包时会自动解压到运行库。若同目录有本地导出的未压缩文件，会优先使用。无需下载高清地图或复制开发目录。

先在 `plans/silver_city/map-viewer` 执行 `npm ci`，再在仓库根目录执行以下命令。

~~~powershell
uv venv --python 3.13 .pytest_tmp/silver-desktop-build
$py = '.\.pytest_tmp\silver-desktop-build\Scripts\python.exe'
uv pip install --python $py -r requirements/desktop-windows.txt
& $py -B -X utf8 -m desktop.release
~~~

输出位于 `dist/silver_city/desktop/白银之城助手-<版本>-win64` 及其同名 ZIP。版本号取自 WPF 项目文件。首次构建会从 NuGet 获取 Windows 运行库。重新构建之前请将旧版本目录改名或归档，防止混入本地运行数据。单改界面可以运行 `python -m desktop.release gui pack`。

- 红藤推理库在构建时编译，便携版不要求开发工具或训练文件。
- 历练使用随包的 Node.js、单文件寻路程序、PC 移动模型与步行网格。构建机缺少对应的 Node.js 许可文件时会从官方仓库下载并缓存。使用者无需安装 Node.js。
- 两张页面从仓库坐标表生成。有本机步行网格时嵌入底图，缺少网格时使用坐标网格。3D 地图单独选择。账户快照写在解压目录的「本地数据」下。
- [进度过滤](atlas.py)在缺少宝箱分区配置表时进行保守校验。仅当分区各类总数与客户端一致、类别数量唯一、逐箱状态与分区完成数量吻合时才隐藏已开宝箱。同数量的不同类别、分区缺失或状态冲突会保留候选点。
- 运行期间再次执行启动命令不会接管已有对局。停止操作复用 Aura 的协作取消机制，等待已发出的操作结束。已经确认的行程消耗无法恢复。

## 验证

从 `desktop/SilverCity` 运行 `dotnet run -c Release --project ../../tests/SilverCity.Connection/SilverCity.Connection.csproj` 验证连接状态切换、取消和启动器识别。测试只使用模拟连接回执和本机安装记录，不启动游戏。游戏连接页仅在用户点击后打开已注册的官方启动器，等待已有本机桥接响应。它不会安装游戏端组件。

运行 `python -m pytest -p no:cacheprovider -q tests/test_silver_desktop.py tests/test_silver_daily_preparation.py` 检查参数、消耗确认、取消、连打及地图更新。执行模拟游戏页面和付费结算流程的测试需要 lupa。

打包时会检查两个成品 EXE 的权限清单。使用管理员终端打包时还会运行后台自检。也可以在管理员终端进入解压目录，运行 `.\运行库\SilverWorker.exe --self-check` 检查模型推理、任务配置和地图。给主程序传 `--verify-interface <独立输出目录>` 可离线渲染各页并核对默认表单，不连接游戏。实机检查另行使用首页右上角的连接按钮。
