# 红藤秘弈双模型训练记录

当前任务已切换到[统一决策网络](red-vine-joint.md)。本文描述迁移前的两套模型，供复现实验和对照使用。

[第 15 轮实机记录](red-vine.md)用来校验计分和控件操作。出牌与商店分别用强化学习训练，两个模型均没有使用模仿学习。以下胜率来自离线模拟。最新数据已用修正后的 72 号知情者和商店容量规则按相同种子复测，未改变模型权重。实机整局另见[红蔷薇难度Ⅴ记录](red-vine-live.md)。

## 独立验收

**23 关等量汇总的整局通关率为 98.57%。** 验收前固定[出牌权重](../../tools/red_vine_native/teachers/red_vine_q.npz)和[商店权重](../../tools/red_vine_native/teachers/red_vine_market.npz)。每局从指定角色的第一轮开始，打完该关全部回合才算成功。普通失败、未覆盖和模拟错误都留在分母内。两个验收集均无未覆盖或报错样本。[分关明细、失败种子与模型哈希](red-vine-results.json)可供核对。

| 离线环境 | 种子范围 | 每关局数 | 完整通关 | 胜率 | Wilson 95% 区间 |
| --- | --- | ---: | ---: | ---: | ---: |
| C++ | 14000000–14022999 | 1,000 | 22,670 / 23,000 | 98.57% | 98.40%–98.71% |
| Python 复核 | 15000000–15000919 | 40 | 908 / 920 | 98.70% | 97.73%–99.25% |

C++ 环境中 16 关达到或超过 98%。低于 98% 的是 201（97.7%）、202（96.4%）、203（92.0%）、403（96.9%）、502（97.5%）、503（96.3%）、603（97.8%）。330 次失败中有 112 次发生在第 23、24 轮。置信区间只描述模拟抽样误差，无法计入规则与实机的偏差。

商店策略在原生验收中刷新 515,288 次，直接购买 330,945 次，替换 65,073 次，调序 157,729 次。只使用过 1 次印章，另有 198 次出售印章。印章路径的正确性主要由离线构造测试覆盖。没有足够证据认为模型已经掌握各种印章的用法。

### 训练与选模记录

四轮实验共采集 152,960 条整局训练轨迹，包含失败开局的重新采样。首轮从零参数训练。第二轮从首轮第 360 批继续，专项训练分别从第二轮第 200 和 280 批继续。第一次冻结的共享策略在另一组 11,500 局中通关 11,269 局，未达到 98%。后续没有把这些验收种子加入训练。

每个候选在指定角色下使用相同的开发种子，起点为 9000000，每关 240 局。最终孤棘、逢源、会饮、纯心使用第二轮第 280 批，求知使用第三轮第 80 批，无冕使用第二轮第 370 批。专项实验的其余批次未写入最终权重。开发集、训练集和最终验收集的种子分开。

## 环境

- [计分器](../../plans/silver_city/src/services/red_vine/score.py)识别 9 种基础牌型并区分打出、计分和留手的牌。支持 8 类印记、卡牌版本、知情者顺序、成长和随机触发。72 个知情者 ID 按计分、弃牌、回合及局外事件分类。两手实录可复现 6,975 和 30,680 分。其余组合主要依据配置推算。
- [单轮环境](../../plans/silver_city/src/services/red_vine/env.py)用 `reset(seed)` 发牌，动作 `("play", (0, 3))` 表示打出显示区第 1、4 张，`discard` 表示弃牌。`step` 返回观察、奖励、终止标志和计分详情。策略只能读取当前手牌、牌库数量和公开状态，不能读取待抽牌顺序。
- [整局环境](../../plans/silver_city/src/services/red_vine/campaign.py)保存牌组、牌型等级、已打次数、知情者成长、线索和商店。每次整局从指定角色的真实开局配置起步，按[关卡表](../../plans/silver_city/src/services/red_vine/campaign_data.py)中的目标推进。完整通关包含红藤尽头，失败立即终止，不重开替换种子。
- [批量计分](../../plans/silver_city/src/services/red_vine/scoring_batch.py)按子集复用部分计算。与逐组合参考计算做差分测试。缺少基础配置的五条、同花葫芦和未确认的非零 Seal 等会标为不支持。评估将无法继续的样本独立列出，仍计入总分母。

### 关卡起始条件

23 个关卡共 484 轮。角色 1 的 101–108 分别为 6、8、10、20、20、22、24、24 轮。其余角色每人 3 关，分别使用 106、107、108 的目标序列。每轮按表查目标，不假设目标递增。基础为 4 次出牌、4 次弃牌、8 张手牌、5 个知情者槽和 5 则线索。

| 角色编号 | 牌组 | 模型中的特例 |
| --- | --- | --- |
| 1 | 孤棘 | 15 则起始线索 |
| 2 | 求知 | 3 次出牌，6 个知情者槽 |
| 3 | 无冕 | 去掉 J、Q、K，初始 40 张 |
| 4 | 逢源 | 结算按剩余出牌和弃牌数计线索，不计利息 |
| 5 | 会饮 | 10 张手牌，4 个知情者槽 |
| 6 | 纯心 | 26 张月牙，26 张羽毛 |

107、108 和其余角色的第 2、3 关另减 1 次弃牌。初始胜利基础线索在 101–103 为 4，其余为 3。商店按对应混合池进行带权抽样。独立抽取四件、利息、饮品即时生效及部分触发顺序仍需实机校验。教学固定商品、服务器抽样顺序、活动解锁与奖励结算尚未还原。

## 出牌与弃牌

[训练器](../../tools/train_red_vine.py)使用蒙特卡洛控制。每批开始时冻结本批参数，按 ε 贪心策略与环境交互。探索从所有可建模的合法动作均匀采样，利用时选择 Q 值最大的动作。用本批和前两批自身产生的折扣回报训练，折扣系数 0.985。动作没有监督标签。

每个训练片段最多连续两轮。第一轮获胜且后面还有一轮时，保留实际的牌型升级、知情者成长、牌组变化和线索，跳过购物，重新洗牌，进入下一轮。跨轮回报另乘 0.35。模型只接收公开的手牌统计和已知效果。中期训练阵容通过抽样生成，未检查每种阵容能否经由特定商店序列买到。

[策略](../../plans/silver_city/src/services/red_vine/policy.py)在 8 张手牌时检查 218 种出牌，若允许弃牌再加 218 种弃牌。10 张时共 1,274 种。对每个动作计算环境中的即时奖励，加上网络估算的后续折扣回报。每步奖励包含本手有效得分占目标的比例，过线另得 1 和每剩一次出牌 0.04。预估时不预知随机奖励，训练实际结算时按种子抽样。模型使用 PyTorch 训练，导出的 NumPy 权重不需要 GPU。

## 商店与印章

[商店策略](../../plans/silver_city/src/services/red_vine/market.py)与出牌网络分开训练。训练商店时固定同一个[蒙特卡洛出牌模型](../../tools/red_vine_native/teachers/red_vine_q.npz)，让它执行每次出牌和弃牌。[商店决策器](../../tools/red_vine_native/market.hpp)从零参数开始，训练和推理都不调用原来的手写优先级。

- 在商店比较进入下一轮、刷新、购买、出售、替换和出售印章。离开商店前可再决定是否交换一对知情者。牌桌上每次出牌或弃牌前选择使用哪个印章和哪些可见目标，也能保留印章。最终行为以模型实际选择为准，并非每种操作都会出现。
- 106 第 16 轮实机在知情者 5/5 时尝试买入「狂热」版本的 24 号，线索与持有量未变。现在按购买前的剩余槽位筛选候选，狂热的额外槽位只在持有后计入。卖出时先扣减该卡提供的槽位，再判断能否替换。实机同时核对界面计数与控制器上限。这个保守规则经离线复测，未在游戏中重试该笔购买。
- 可用动作受持有量、费用、容量、宿命标记、有效目标和剩余出牌数约束。权重作用于可见物品、角色和阶段、手牌、成长值、经济变化与九种基础组合的试算差值。试算使用固定的测试牌，既不访问未来发牌，也不提供任何推荐动作。
- [训练器](../../tools/train_red_vine_market.py)以 softmax 分布采样合法动作，用 REINFORCE 更新。第一阶段以实际各轮的胜负、得分、剩余出牌次数及最终通关奖励计算回报，并学习状态价值基线。第二阶段只用整局胜负信号，按回合折扣。难例重放只复用失败的开局种子，动作重新采样。
- [选模工具](../../tools/select_red_vine_market.py)按角色在同一组开发种子上比较候选权重。先比较完整通关数，平手时比较打过的回合数。推理仅根据开局角色加载对应权重，不能根据失败种子或当前分数切换权重。
- [原生环境](../../tools/red_vine_native/game.hpp)用于批量训练与验收。[Python 环境](../../plans/silver_city/src/services/red_vine/campaign.py)独立执行商店、计分和推进，复核时仍使用相同的商店决策器。两个模拟器使用不同的随机数实现。部分等价候选因浮点尾差可能打出不同牌，两个引擎间不按种子要求逐局相同。

## 复现

在仓库根目录运行。需要 NumPy、64 位 C++17 编译器，训练出牌网络另需 PyTorch。Windows 测试环境为 Visual Studio 2022 x64、Windows SDK 和 AVX2 CPU。首轮运行会把本机离线模拟库编译到 `logs/redvine/native`。评估使用仓库内已配对的两个模型。权重文件中保存了配套出牌模型的 SHA-256。

出牌模型从种子 220000 开始，26 批共 28,600 个片段、191,005 次动作。最后 4 批的网络参数取平均。商店的全关阶段使用全部关卡，随后加训求知和其余部分角色。选择权重及验收时各关等量。以下命令会创建新目录，训练器拒绝覆盖已有训练记录。

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py tools/train_red_vine_market.py --out logs/redvine/market1 --updates 360 --check 20 --runs 4
& $py tools/train_red_vine_market.py --out logs/redvine/market2 --resume logs/redvine/market1/step360.npz --terminal --replay 0.18 --updates 370 --batch 128 --check 40 --runs 18 --seed 1200000 --lr .035
& $py tools/train_red_vine_market.py --out logs/redvine/market3 --resume logs/redvine/market2/step200.npz --roles 2 --terminal --replay 0.2 --updates 240 --batch 128 --check 40 --runs 160 --seed 1400000 --validation-seed 6200000 --lr .025 --workers 4
& $py tools/train_red_vine_market.py --out logs/redvine/market4 --resume logs/redvine/market2/step280.npz --roles 4 5 6 --terminal --replay 0.15 --updates 200 --batch 144 --check 40 --runs 90 --seed 1600000 --validation-seed 6400000 --lr .023 --workers 3
& $py tools/select_red_vine_market.py --workers 4 --runs 240 --out logs/redvine/bundle1.npz '1,2,3,4,5,6=logs/redvine/market2/step200.npz' '1,2,3,4,5,6=logs/redvine/market2/step280.npz' '1,2,3,4,5,6=logs/redvine/market2/step370.npz' '2=logs/redvine/market3/step40.npz' '2=logs/redvine/market3/step80.npz' '2=logs/redvine/market3/step120.npz' '2=logs/redvine/market3/step160.npz' '4,5,6=logs/redvine/market4/step40.npz'
& $py tools/evaluate_red_vine_campaign.py --native --independent --seed 14000000 --runs 1000 --workers 6 --output logs/redvine/check_native.json
& $py tools/evaluate_red_vine_campaign.py --independent --seed 15000000 --runs 40 --workers 5 --output logs/redvine/check_python.json
```

若要评估重新训练的商店模型，在评估命令中加 `--market logs/redvine/bundle1.npz`。保持相同的出牌权重。不同平台和编译版本有可能改变浮点平局或随机数顺序。[实机工具](../../tools/play_red_vine.py)接管已开始的对局，覆盖牌桌、商店、印章及跨回合推进，默认停在最后一手，可选跳过奖励返回。[Aura 任务](../red-vine.md)另提供指定关卡的领奖模式。
