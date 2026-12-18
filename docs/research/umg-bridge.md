# 白银之城的 UMG 查询和按钮事件

2026-12-18，Windows PC，1280×720，游戏失焦且未最小化。实测范围为咖啡工坊的营业完成页和选关页。

[UmgClient](../../plans/silver_city/src/services/umg.py) 复用已有的本机 Lua 命名管道。查询和事件都不连接 Poco，不取帧，不移动鼠标，也不常驻游戏对象、定时器或监听器。每次调用由游戏线程重新解析控件。任务结束后无需维护连接。测试机器上普通权限打开桥接管道返回错误 5，使用与游戏相同权限的 Python 后成功。

## 读取

传入适配器已经绑定的 `SilverCityWindow`。以下代码只读取当前选关页。

```python
from plans.silver_city.src.services.umg import UmgClient

ui = UmgClient(session.target)
page = ui.panel("UMG_IntelligenceCenter_LevelSelect_C")
paths = ui.discover(page, "Btn_")
title, label, button = ui.read(
    page,
    "UMG_Common_Top.WBP_Common_Title.Txt_System",
    "BusinessModel.Btn_Level.Text_Info",
    "BusinessModel.Btn_Level.Btn_ClickArea",
)
ui.check_button(page, "BusinessModel.Btn_Level", label="开始制作")
```

- `panels()` 从主界面根节点遍历当前挂载的层，按层和面板 Z 值降序返回。常驻的玩家信息和提示容器也在其中。首项不能直接当作业务页面。按类名调用 `panel()` 需恰好匹配一个实例。
- `discover()` 按控件自身名称前缀查找可见控件，返回可以重新定位到同一对象的路径和类型。按所属 WidgetTree 解析命名控件，必要时追加从 0 开始的子项索引。限定 1000 个节点、64 层遍历深度和 64 条返回路径，超限报错。动态或未挂载条目可能没有可解析路径。只在调查界面时使用发现功能。
- `read()` 一次读取 1–12 条路径，路径最多 8 段，返回顺序与请求一致。未找到时返回 `None`。隐藏项不给出文本和有效位置。可见项的 `bounds` 是客户区像素下的左、上、宽、高，取自上次布局。过渡动画中要重读。只有显式请求的文本控件会被读取，不应把任意页面文字整批写进日志。
- `check_button()` 只检查可用条件，发出的 Lua 没有点击语句。它不能代替下一次操作前的重新检查。

## 点击边界

仅由可信任务代码选择语义明确的按钮，传入固定的包装控件路径和预期完整文字。不要把任意路径或事件开放给任务输入。当前支持包装控件内的 `Text_Info` 和 `Btn_ClickArea`，后者必须是 UButton 或其子类。数字索引限读取。复选框、滑杆、长按、纯图标按钮和点击后原面板不退出的业务不适用。

`ui.click(page, path, label=expected, expect_panel=destination)` 调用前检查目标绑定和后台状态。Lua 在同一次执行内核对挂载面板实例、祖先可见性、启用状态、按钮类型、完整文字、客户区边界及高层阻挡，再至多广播一次 OnClicked。主层的常驻玩家信息和空提示区域单独处理。该检查不覆盖每种自定义同层遮罩，也没有对 Slate 逐像素命中做保证。页面处于不明确状态时应停止。

事件发出后只读轮询，等待旧面板消失、输入禁止层和加载层撤去。传入 `expect_panel` 时还要求目标面板类唯一出现。超时、断连或结果未知时不得自动补点。已有 Panel 只在当前绑定和当前实例下使用，页面切换后重新获取。桥接返回、面板切换和业务结果是三项独立证据。

## 实机记录

- 在营业完成页，按 `Text_Title` 读到「营业完成」。`SPNamedSlot_Subtitle.0.Star_1.Img_Collection` 到第三星均可见，和 Lua 的 `ProcessData.StarIndexes` 三项一致。已完成订单列表有 10 项，第一项可读到订单 ID 和成功标志。此时活动订单列表为空。
- `Btn_Dark_1.Text_Info` 是「跳过并退出」，同层其余两个标签是「重新挑战」和「领取奖励」。错误标签预检被拒。本次只对 `Btn_Dark_1` 发送一次事件。营业完成面板退出，首次回读选关页同时出现 `Image_DisableInput`，其后四次回读均为选关页，游戏仍在后台。没有领取、重试或开局。等待输入遮罩撤去的代码在这次点击后加入，已用模拟响应验证，未再次点击。
- 在选关页，`Btn_` 前缀发现 7 条路径。回读标题「咖啡工坊」、标签「开始制作」及按钮矩形 (1005.2, 602.0, 212.8, 38.4)。只读预检成功。

两组独立短测均预热后空闲 2 秒，采样间隔额外等待 40 毫秒，结束后再等 2 秒。资源指标仅统计游戏进程。时间不包括额外等待。

| 每组 60 次 | 中位数 | P95 | 线程净增 | 句柄净增 | 私有内存净增 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 营业完成页，复用客户端，每次读取三个控件 | 9.64 ms | 9.96 ms | 0 | 0 | 0 |
| 选关页，每次新建客户端、查找面板并读取三个控件 | 26.36 ms | 26.61 ms | 0 | 0 | 64 KiB |

第二组复用同一个 Python 进程和窗口绑定。两次测量之间发生了页面跳转，不能将切页前后的内存差值归因于查询。以上未证明连续多小时或多局的内存上限。未跟踪的原始记录位于本机 `logs/umg-research/` 的 `perf9.log`、`stars11.log`、`order12.log`、`skip_once13.log`、`menu14.log` 和 `verify16.log`。

## 接入和测试范围

[Lua 查询模板](../../plans/silver_city/src/services/umg_query.py)和[离线测试](../../tests/test_silver_umg.py)覆盖通用控件查询及咖啡工坊的退出和领奖检查。运行 `python -m pytest tests/test_silver_umg.py`。可选测试依赖 `lupa.lua54` 用于在模拟 UMG 对象上执行真正的 Lua 模板，未安装时跳过这部分。生产客户端不依赖 lupa。

后续[咖啡工坊任务](../coffee-workshop.md)已使用此客户端和专用动态控件查询完成日常营业七关实测。以上两组测量仅针对界面读取。整局资源数据、订单和操作边界见任务说明。
