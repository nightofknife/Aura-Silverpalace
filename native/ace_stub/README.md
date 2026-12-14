# ACE-Base64.dll 本地空壳代理

用于本地测试：把游戏进程里的 ACE 用户态客户端替换成一个导出表兼容、内部无操作的 DLL。

> 2026-12-15 实测结论：直接把磁盘上的 `ACE-Base64.dll` 换成空壳会被启动器完整性校验拒绝（报“文件缺失或损坏”）。当前可用方案是不改磁盘文件，在游戏启动早期注入 guard，把 ACE 的加载重定向到本目录构建的空壳；见 [`../ace_guard/README.md`](../ace_guard/README.md)。

## 依据

- `ACE-Base64.dll` 在游戏进程内只导出 7 个符号，序号 1–7：

  | 序号 | 导出 |
  | --- | --- |
  | 1 | `InitAceClient` |
  | 2 | `InitAceClient0` |
  | 3 | `InitAceClient2` |
  | 4 | `InitAceClient3` |
  | 5 | `InitAceClient4` |
  | 6 | `InitAceClient5` |
  | 7 | `NullExportFunction` |

- 游戏主程序没有静态导入这个 DLL，加载发生在运行期。
- 当前环境的 ACE 内核驱动 `ACE-ADVT` 已经是 `STOPPED / DISABLED`。
- 公共参考实现 [EpinelPS HelperDll](https://github.com/EpinelPS/EpinelPSLauncher/tree/master/HelperDll) 也采用同名空壳替换 ACE 用户态模块；本目录实现独立编写，额外加入调用日志和更多安全填充。

## 组成

- `ace_stub.cpp`：空壳实现。`InitAceClient4/5` 返回 `ACE_OK(0)` 并写出可调用的客户端对象；客户端方法全部返回 0。
- `ace_stub.def`：保持导出名与序号不变。
- `ace_stub.rc`：原文件版本资源（18.4.2501.569）。
- `build.ps1`：使用 MSVC 编译。
- `ace_stub_ctl.ps1`：`status`、`install`、`restore` 三个动作。
- `tests/test_stub.py`：在普通进程里加载空壳并调用全部导出、v4/v5 对象和可选接口。

## 使用

```powershell
# 编译
powershell -NoProfile -ExecutionPolicy Bypass -File native\ace_stub\build.ps1

# 运行接口自测
.\.venv\Scripts\python.exe native\ace_stub\tests\test_stub.py native\ace_stub\build\ACE-Base64.dll

# 查看游戏文件当前是原始版还是空壳版
powershell -NoProfile -ExecutionPolicy Bypass -File native\ace_stub\ace_stub_ctl.ps1 -Action status

# 关闭游戏和启动器后，用管理员 PowerShell 安装
powershell -NoProfile -ExecutionPolicy Bypass -File native\ace_stub\ace_stub_ctl.ps1 -Action install

# 恢复原文件
powershell -NoProfile -ExecutionPolicy Bypass -File native\ace_stub\ace_stub_ctl.ps1 -Action restore
```

安装时脚本会把原文件备份到 `native\ace_stub\backup\ACE-Base64.original.dll`，并保持备份文件字节不变。为了让按体积校验的启动器通过，安装后的空壳会按原文件长度补零。

## 日志

默认写入 `%PUBLIC%\aura_ace_stub.log`。可用环境变量 `AURA_ACE_STUB_LOG` 指定完整路径。日志会记录：

- 游戏实际调用了哪个 `InitAceClient*` 导出；
- v4/v5 客户端对象的方法调用；
- 可选接口 `get_tss_antibot`、`set_exiting_callback`、`get_custom_interface`。

## 验证标准

1. 游戏能进入主界面或登录页，进程没有报“文件缺失或损坏”。
2. 游戏进程中模块列表没有 `ACE-Base64.dll`。
3. 没有单独的 ACE 服务进程，`ACE-ADVT` 仍为 `STOPPED / DISABLED`。
4. `%PUBLIC%\aura_ace_stub.log` 出现本次启动的调用记录。

## 如果启动器拒绝空壳

启动器若校验原文件哈希，安装后的文件会被判为损坏。此时执行 `-Action restore` 恢复。后续方案是保留磁盘原件，在游戏进程启动早期用 `LdrRegisterDllNotification` 拦截 `ACE-Base64.dll` 的加载并让其入口点失效，参考 [jadeite 的 ACE 加载处理](https://codeberg.org/mkrsym1/jadeite/src/commit/3c06809cf325e4f7052b32d78ab8f1a50b93bd5e/game_payload/src/ace.c)。
