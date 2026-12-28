# 白银之城材料转化

在 PC 中文界面的大世界自由活动时运行，游戏窗口需失焦且未最小化。任务通过本机游戏桥接打开主菜单第二页的「合成」，选择「材料转化」。正常完成后返回大世界并恢复菜单展开状态。

支持两类 1 比 1 转化。标准聚合原液（14300001）转化为精馏原液（11740001 至 11740007），依次为高温、冷凝、电导、暗质、衰变、纯质、腐化。故事的脉络（14300002）转化为六系本能（11401001、11402001、11403001、11404001、11405001、11406001）。每个数量表示本次最低新增量，已有库存不抵扣目标。混合目标分别累计两类原料的消耗。更高级的手法材料由[合成任务](pc-synthesize-materials.md)加工。

## 预览

Aura 任务 `silver_city/tasks:convert_materials.yaml` 的 `targets` 和 `budget` 填 JSON 对象文本，`preview` 默认为 `true`。例如要求新增 2 份冷凝和 1 份高温，最多消耗 3 份标准聚合原液，可在 PowerShell 7 执行以下预览。

```powershell
.\.venv\Scripts\python.exe cli.py run silver_city tasks:convert_materials.yaml --inputs '{"targets":"{\"11740002\":2,\"11740001\":1}","budget":"{\"14300001\":3}","preview":true}'
```

Python 可直接调用 `plans.silver_city.src.services.convert_materials.run_convert_materials(config, {11740002: 2, 11740001: 1}, budget={14300001: 3})`。传入已解析的运行配置。物品 ID 可用整数或十进制字符串，数量必须是整数。目标必须为正，预算允许为零。省略预算时按目标总量执行，显式空字典表示零预算。库存、预算或持有上限不足时整批停止。

## 执行与核对

**关闭预览会实际消耗材料。** `preview=false` 时按输入顺序逐种确认，每种只提交一次。Aura 的 `progress` 包含 `status`、`reason`、`preview_cost`、已核对的新增 `gained` 和消耗 `spent`、尚未核实完成的 `remaining`、返回大世界标志 `returned_to_world`。预览的 `remaining` 保留全部目标。

若回执不明确，先对照游戏库存和 `plans/silver_city/data/cache/convert_materials/<账号摘要>.json` 中的 `before` 与 `expected`。记录存在时阻止该账号再次执行，仍可预览。人工核实实际增减后再移走对应记录，按剩余需求重新预览。不要自动重跑未确认的目标。

实机已确认消耗 1 份标准聚合原液后新增 1 份精馏冷凝原液。首次实测中库存更新早于「已获得」弹窗，单独关闭弹窗后返回大世界。现已改为等待结果弹窗再关闭，修订后的等待逻辑已通过离线测试。统一养成实机还验证了消耗 101 份故事的脉络转化出 101 份凶手的本能，核对角色库存后继续手法升级。
