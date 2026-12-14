# 白银之城

白银之城是下一款 3D 大世界游戏脚本的工作名。这个目录从 [Aura-Resonance 的主线提交 d255e58](https://github.com/nightofknife/Aura-Resonance/tree/d255e58a0ad1ceee08234521c61616161f8a16ba) 提取运行时，保留原 [MIT 许可证](LICENSE)。

## 代码结构

| 路径 | 职责 |
| --- | --- |
| `packages/aura_core` | 加载 YAML 任务和服务，调度、取消、记录任务执行 |
| `packages/aura_game` | 在进程内或子进程中运行任务，读取目标状态和画面 |
| `plans/aura_base` | 输入映射、截图接口、OpenCV 模板匹配、ONNX OCR、识别结果与输入的同步 |
| `plans/silver_city` | 白银之城配置、桥接状态入口，以及后续该游戏的适配和任务 |

白银之城配置使用 `runtime.provider: bridge`。取帧和控制由同一个游戏桥接会话提供。这个模式禁止切前台和启用系统虚拟手柄，桥接不可用会返回错误。游戏内的界面和场景状态仍由画面识别获取。模板、区域定义、键位以及移动和镜头参数放在游戏计划中。

Windows 桌面后端继续提供 `SendInput`、窗口消息输入、桌面截图与窗口诊断，供显式选择 `runtime.provider: windows` 的计划使用。白银之城的桥接连接失败时直接报告错误。

旧桥接的本地管道客户端已抽取到 `plans/aura_base/src/platform/windows/bridge_client.py`。它连接已经运行的本地宿主，校验目标进程和响应身份，并在输入结果不确定时报告错误。旧桥接的鼠标操作和帧流绑定《雷索纳斯》的客户端。旧控制器不支持键盘或相对视角，白银之城仍需目标游戏对应的桥接宿主与适配实现。[旧控制器能力定义](https://github.com/nightofknife/Aura-Resonance/blob/d255e58a0ad1ceee08234521c61616161f8a16ba/plans/resonance_pc/src/services/bridge_controller_service.py#L94-L118)

## 开发入口

在 Windows 上从项目根目录执行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/runtime.txt
.\.venv\Scripts\python.exe cli.py tasks silver_city
.\.venv\Scripts\python.exe cli.py run silver_city tasks:bridge_status.yaml
```

当前状态任务可报告 `bridge_adapter_missing`。接入桥接后，可用 `cli.py capture silver_city --output frame.png` 保存一帧供标注和裁模板。使用 OCR 时需另装 `requirements/optional-vision-onnx-cpu.txt`，并将模型和元数据放入 `models/ocr/` 下对应的模型目录。仓库提供识别代码和配置入口，模型由部署环境提供。

## PC 地图与寻路复现

[PC 1.0.0.25 复现指南](plans/silver_city/reproduction/README.md)包含从本地容器解包、恢复碰撞和移动端点，到重建步行网格、生成离线灰盒及运行长路线压测的命令。使用时在本地提供游戏安装目录和对应版本的密钥包。

## 游戏桥接接入

1. 在白银之城计划中注册私有服务 `bridge_adapter`，提供 `open_session(resolved_config)` 并返回实现现有 `RuntimeAdapter` 协议的会话。相同本地 RPC 协议可直接使用抽出的管道客户端。
2. 会话同时提供画面和目标身份。截图返回 RGB 画面、客户区坐标、帧 ID、帧代次和采集时间。返回的目标身份包含稳定的会话与视口标识，供识别到输入之间核对。
3. 先接点击、键盘按下与释放、相对镜头和 `release_all`。取消时由运行时调用释放接口，会话关闭时由适配器释放自身持有的输入。一次输入回执不确定时，先重新观察画面再决定后续动作。
4. 接入具体游戏后，从一段短距离移动、定向转镜头和画面确认开始，随后再做小地图定位、路线与卡住恢复。
