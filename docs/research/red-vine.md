# 红藤秘弈自动化调研

2026-12-18，中文 PC 客户端，1280×720。通过现有 Lua 桥接器和 UMG 后台分步操作，在红蔷薇难度Ⅳ续局，打过第 15 轮，停在第 16 轮前的桌边服务。两手得分合计 **37,655 / 32,000**。空闲行程在操作前后均为 204。未结算整局、未领取活动奖励、未买卖或刷新商品。

第 15 轮由开发者分步选择动作。下文的实机记录只证明控件操作和两手计分。后续训练与整局评估见[强化学习环境](red-vine-rl.md)。新策略在难度Ⅴ的完整对局见[实机记录](red-vine-live.md)，现已接入 [Aura 红藤秘弈任务](../red-vine.md)。

## 操作路径

沿用[咖啡工坊](../coffee-workshop.md)的窗口绑定、[桥接传输](../../plans/silver_city/src/services/bridge_io.py)和 [UMG 查询](../../plans/silver_city/src/services/umg.py)。本次实机读取到协议 3、宿主 ABI 2、Lua 已就绪。普通权限打开管道返回 Windows 错误 5，同权限调用成功。只在窗口失焦且未最小化时操作，未连接 Poco，未截图、移动系统鼠标或发送键盘事件。操作使用当前挂载控件的点击事件，未改写游戏状态。

下表的面板名省略共同的 `UMG_Balatro_` 前缀和 `_C` 后缀。

| 面板 | 核对内容 | 已验证动作 |
| --- | --- | --- |
| DifficultySelect_Main_V2 | 标题「红藤秘弈」、红蔷薇、进行中难度Ⅳ 15/20 | `UMG_Balatro_DifficultySelect_Btn.Btn_Click` 打开「挑战」 |
| DifficultySelect_V2 | 「竞秘者沙龙」、进度、难度、房间效果、竞秘奖励 5/次 | `Btn_Resume.Btn_ClickArea` 点「继续游戏」。旁边的 `Btn_Settle` 是结算 |
| OpponentScore | 「回合开始」、15/20、对手得分 32000、「点击空白处继续」 | `Btn_Close` 进入牌桌 |
| Run | 回合、双方分数、手牌、出牌和弃牌次数、输入状态 | 选牌，核对预览，点 `Btn_Play.Btn_ClickArea` 或 `Btn_Discard.Btn_ClickArea` |
| ChallengeVictory | 「竞秘成功」、15/20、「点击空白处继续」 | `Btn_Close` 进入桌边服务。此前局内线索已由 2 自动增至 7，胜利 3 加剩余出牌 2 |
| Shop | 「桌边服务」、线索 7、知情者 5/5、火漆印章 1/2、四件商品 | 只读。更换费用 4，`Btn_2.Text_Info` 为「下一回合」 |

难度Ⅳ有 12 个常规回合，配置 `HellStartRoundIndex=13`，本次已在「红藤尽头」。第 15 至 20 轮的目标依次为 32,000、35,000、52,500、70,000、75,000、112,500。关卡号和轮次从实际字段读取，避免根据角色和罗马数字拼接。

## 一次采样需要什么

- 入口读 `BalatroEntrance.bHasUnFinishedRun`、`bBalatroStartPending`、`RunInfo.level_id`、`round_index`、`PassLevels`，并与 `BalatroEntranceUI` 控制器和面板文字交叉核对。当前为 104、第 15 轮，已通关 101～103。局内模块在加载后才出现。
- 局内取 `b = _SP.ModuleManager:GetSubModule('Balatro')`，`g = b.DataSystem.GameController`，`a = b.ViewModel:GetWidgetLuaObjectByUserWidget(当前面板)`。读取 `g:GetCurrentRoundID()`、`GetBlindState()`、`GetTargetScore()`、`GetTotalScore()`、`GetHandsRemaining()`、`GetDiscardsRemaining()`、`GetMoney()` 和 `GetDeckCardCount()`。只用已发手牌和公开计数做决策。
- 手牌按 `a.CurHandCardList` 记录 `Number/Suit/BuffType/BuffValue/Edition/Seal/ExtraBonus`，带上 `a.Order`、`a.ChooseCardList` 和牌型等级。知情者按 `a.JokerCard.JokerList` 的槽位记录 ID、版本、成长值和效果参数。单独记录 `a.TarotCard.TarotList`。本轮默认排序下的显示顺序与逻辑手牌一致，拖动、换序、同牌重复还需验证。
- 选牌反馈看 `Text_Hand`、`Calculation.Text_Chips`、`Calculation.Text_Mult`。出牌后取 `g.ScoreData.deltaScore`、`totalScore` 和 `scoreSteps`，对照逐张触发、持有加成、知情者成长和最终分数。界面动画、逻辑分数和操作许可分开判断。
- 商店读 `g.ShopItems` 的 `item_type/item_id/edition/is_sold/is_eternal`、商店控制器的 `CurMoney/ShopRefreshCost/isShowShopAnimation` 与可见价格。牌型、知情者、印章和房间数据来自 `C_BalatroHandsTable`、`P_BalatroJokersTable`、`P_BalatroPlanetsTable`、`P_BalatroTarotsTable`、`P_BalatroPVELevelTable`、`P_BalatroPVEFieldTable`。当前读到 9 个基础牌型和 72 条知情者配置，特殊牌型仍需额外处理。

## 影响可靠性的三个细节

1. 入口处有常驻的 `UMG_BottomPopupPanel_C`。本次只接受高层、`SB_Root` 唯一子项为 `Overlay` 且其中零子项的结构，其他阻挡停手。保留通用 UMG 的层级、可见性、边界和错误检查。继续游戏及出牌按钮虽然点击区透明，外层标题和有效点击区均可核对。不要对所有透明按钮放开限制。
2. `CardPanel_Hand` 管理动态手牌，普通查找无法列出每个按钮。`a.HandCardTable[i]` 是 CardData。实际按钮在 `a.longPressBtns[i]._widget`，索引从 1 开始。每次重取当前控制器，校验 `UMG_Balatro_Hand_C`、`Btn_Click`、启用状态、牌面和原选中集合。一次点一张，确认 `ChooseCardList[i]` 与整个预期集合再继续。提交前还须核对牌型、剩余次数、回合、总分和手牌未变。
3. 计分动画期间，逻辑已经加分，但手牌列表一度只剩两项，界面仍显示旧分数。获胜后 `GetCurrentRoundID()` 先变为 10416，胜利页仍显示第 15 轮。以实际面板、`b:GetEnableBalatroUIInput()`、控制器显示状态、动画结束及发牌完成共同判定下一步。断连、前台接管、出现未知弹窗、提交结果未知时停止，禁止盲目重发。

## 可复现的决策样例

| 操作 | 当时的手牌序号 | 实际反馈 |
| --- | --- | --- |
| 出连环 1 级 | 3、4、5、6、7，对应 9、8、7、6、5 | 预览 40×4，最终 75×93 = 6,975 |
| 保留同花色 K、Q、J、7 | 弃 1、5、7、8 | 弃牌次数 4 → 3，牌库 38 → 34，补到同花色 8 |
| 出同族 5 级 | 1、3、4、6、7，对应 K、Q、J、8、7 | 预览 110×18，最终 295×104 = 30,680 |

第二手的 295 来自基础 110、安可让 K/Q/J 分别计入 20、20、80，以及 8、7 和版本加成 50。可信度由基础 18、饱和集成长到 60 和公信之冠 26 相加。第一手和第二手分别有 17 和 22 步计分记录。

在仓库根目录运行[离线样例](../../tools/silver_red_vine_replay.py)和[回归测试](../../tests/test_silver_red_vine_replay.py)，无需游戏。样例只覆盖这套知情者、等级和两类五张牌组合，弃牌后的新手牌取自实录，不预测抽牌。

```powershell
.\.venv\Scripts\python.exe tools/silver_red_vine_replay.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_silver_red_vine_replay.py
```

## 初次调研时的实现计划

1. 先做单轮控制器。将入口、对手、牌桌、胜利、商店、失败、结算分开识别。首版从已开局牌桌运行，到商店或异常页停止。领奖、结算、重开均不在动作清单内。
2. 独立实现牌型与计分。8 张手牌选 1 至 5 张共有 218 种组合。先分出实际参与计分的牌，按触发顺序算分。有确定过线方案时优先保留出牌次数和有价值的手牌。无确定方案时结合剩余次数、牌型等级及可见牌库统计比较出牌和弃牌。随机效果与未覆盖效果单独标记。用实机计分步骤校准每个效果。
3. 再接桌边服务和多轮调度。先验证不购物进入下一轮、胜负分支和暂停恢复，再验证商品详情、空槽、购买、刷新、印章使用和换位。局内线索与空闲行程分账，整局奖励页默认停止。最终通过独立 action 和任务 YAML 接入，复用咖啡工坊的窗口、取消和超时处理。

本地原始记录在 `logs/redvine/`，包括 `difficulty.log`、`board.log`、`straight.log`、`discard.log`、`flush.log`、`store15.log` 和 `shop.log`，不随仓库发布。
