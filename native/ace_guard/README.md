# ACE guard：运行期拦截 ACE 加载

磁盘替换 `ACE-Base64.dll` 的方案已经被启动器完整性校验拒绝。当前可用方案不改游戏目录里的任何 ACE 文件，而是在游戏进程启动早期注入 `ace_guard.dll`，拦截它随后对 ACE 的加载。

## 实测结果

2026-12-15 01:00 和 01:03 的两次实机运行都走通了：

- 启动器在 01:03:20 打开，游戏进程在 01:03:22 启动；
- guard 在 01:03:23 完成注入，Hook 在 01:03:23.661 安装完成；
- 游戏在 01:03:25.089 请求加载原路径：
  `...\AntiCheatExpert\ACE-Base64.dll`
- guard 把这次加载重定向到：
  `D:\python_project\Aura_script_byzc\native\ace_guard\build\ACE-Base64.dll`
- 游戏进程随后加载的是工作区里的空壳模块，原 `ACE-Base64.dll` 没有进入进程；
- 游戏正常加载到标题页（`CLICK TO START`，版本号 1.0.0.25）；
- 游戏调用过一次 `InitAceClient0`，空壳返回了可用的客户端对象指针；
- 磁盘上的原 `ACE-Base64.dll` SHA256 仍是
  `97E0A5266136B6F74A664C752B3B5B8B556B1680E44DF8C567F8D07FE7003ED8`。

同日客户端更新到 `1.0.0.26` 后，`guarded_launch.ps1` 完成了实机启动：guard 日志确认
`hook installed` 后、ACE 加载前注入 `native\tab_hook\build\auratab.dll`；游戏正常进入
主世界，`auratab.dll` 的 Lua Hook、角色坐标和镜头姿态读取均已在实机验证。完整链路
见 [`docs/ace-hook-and-lua-bridge.md`](../../docs/ace-hook-and-lua-bridge.md)。

## 用法

1. 关闭当前游戏。
2. 双击仓库根目录的 `Start-SilverPalace-Guarded.cmd`，UAC 弹窗点“是”。
3. 脚本会打开官方启动器并等待游戏进程；在启动器里点击“开始游戏”。
4. 脚本等待 guard 日志确认 Hook 已安装，然后默认立即注入 `native\tab_hook\build\auratab.dll`；看到 `ACE guard active for PID ...` 后，游戏就以空壳模式加载。游戏退出后，下次启动需要重新运行这个脚本。
5. 需要只注入 guard 时可加 `-SkipTabHook`；需要其他 Hook DLL 时可加 `-TabHookDll <path>`。

`guarded_launch.ps1` 会在确认当前没有游戏进程后启动启动器；它只负责一次启动。已经开着的游戏不会被补注入。窗口创建后，`auratab.dll` 会等待第一次查询才安装 Lua Hook。

也可以直接运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File native\ace_guard\guarded_launch.ps1
```

`guarded_launch.ps1` 会在确认当前没有游戏进程后启动启动器；它只负责一次启动。已经开着的游戏不会被补注入。

## 文件

| 文件 | 作用 |
| --- | --- |
| `ace_guard.cpp` | guard DLL 源码，Hook `kernelbase!LoadLibraryExW` |
| `build.ps1` | 编译 `build\ace_guard.dll`，并把空壳复制到同目录 |
| `build\ACE-Base64.dll` | 加载重定向目标，与 `native\ace_stub\build` 中的空壳相同 |
| `guarded_launch.ps1` | 等游戏进程、注入 guard、等待 guard Hook 日志、再注入 auratab |
| `arm_watch.ps1` | 只做 guard 的等待与注入，不自动打开启动器 |
| `StartGuarded.cmd` | `guarded_launch.ps1` 的入口 |
| `tests/redirect_host.py` | 独立进程重定向测试 |

## 日志

- `%PUBLIC%\aura_ace_guard.log`：guard 启动、Hook 安装、ACE 请求、重定向目标、注入后检查。
- `%PUBLIC%\aura_ace_stub.log`：空壳导出和客户端方法调用。
- `native\ace_guard\watch.log`：`arm_watch.ps1` 的等待和注入记录。

## 原理要点

- 启动器认可磁盘上的原版文件，所以磁盘文件保持不动。
- 监控显示 `SilverPalaceClient-Win64-Shipping.exe` 启动后约 2.0–2.4 秒才加载 ACE 模块，足够在加载前注入 guard。
- guard 安装后，Hook `kernelbase!LoadLibraryExW`；所有其他 DLL 加载原样放行。
- 请求文件名是 `ACE-Base64.dll` 时，改用 guard 同目录的空壳 DLL 路径，随后返回空壳模块句柄。
- 空壳的导出名、序号和版本资源与原文件一致，`InitAceClient4/5` 返回 `0` 并写出 v4/v5 客户端对象。这个游戏实际调用的是 `InitAceClient0`，空壳返回指向客户端对象的指针。

## 注意点

- 这个方案要求 guard 在 ACE 加载前注入。游戏已经跑起来后再注入就来不及了。
- 启动器更新或游戏更新后，需要重新确认 ACE 是否仍通过 `LoadLibraryExW` 加载、是否调用了新的导出接口。
- `aurainject` 对某些加载基址会把 HMODULE 低 32 位误判成线程异常，输出 `loader thread faulted`。`guarded_launch.ps1` 以 guard 日志中的 `hook installed` 行作为成功标准。`auratab.dll` 的注入也可能显示 `Tab bridge injection exit code: 1`；以模块列表、`PING` 或 `tools\silver_info.py status` 的结果为准。如果脚本没有打印 `ACE guard active`，再查看注入器输出。
