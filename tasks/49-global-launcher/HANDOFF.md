# 交接

- 记录时间：2026-12-24
- 分支与核对过的提交：`feat/49-global-launcher`，基于 `main` 的 `25bc273`。
- 一行状态：国际服简中客户端已实测通过图形界面启动、命令行启动和手动启动后连接。
- 下一步：核对 #49 的共用代码改动范围。
- 待维护者确认：卡面未列出 `src/launcher.py` 和 `src/child_session_agent.py`。前者负责命令行启动和标题页识别，后者提取共用的 UIA 控件读取和点击逻辑。另扩展了 `tests/test_launcher.py`、`tests/test_launcher_start.py`。
- 定位结果：基线的 `native_launcher` 只匹配国服独立版目录，签名核验也只接受国服发行者。国际服在打开游戏窗口前即无法通过这两项检查。#5 原始报错的具体调用点尚未确认。
- 已做改动：
  - `src/game_start.py` 和 `src/windows.py` 依据客户端路径核对启动器和返回的游戏窗口，拒绝跨安装目录交接。
  - 命令行支持从 `SilverPalaceLauncherGlobal` 卸载项定位官方入口。启动器通过 UIA 读取 `GameStatusButton` 的子标签，移动鼠标后复核「开始游戏」及控件位置。
  - 国际服简中标题页根据标题、侧栏和提示位置识别，区服名称可变。
- 已核实结论与证据路径：
  - 官方入口为 `SilverPalaceLauncherGlobal/Launcher.exe`，窗口进程为 `SilverPalaceLauncherGlobal/<版本号>/SilverPalaceLauncherGlobal.exe`，标题为「白银之城Global」，窗口类按 `Qt\d+QWindow\w*Icon` 匹配。
  - 启动与连接：图形界面可通过官方启动器启动游戏。命令行 `python main.py -t 1 -h` 可自动启动并进入游戏。手动启动后，助手可连接已有客户端并获取画面。
  - 任务识别：已实测识别简中主菜单并进入首个日常模块。大部分内置任务可正常运行，尚未覆盖全部任务。
  - 其他限制：其他区服名称仅做合成测试，其他语言未验证。国际服暂不支持 Windows 子会话。
- 跑过的检查与结果：
  - `python -m unittest tests.test_launcher tests.test_launcher_start tests.test_game_start tests.test_windows_startup_binding`，136 项通过，本地结果见 `logs/review49.txt`。
  - `python -m unittest -k launcher tests.test_child_session_runtime`，8 项通过，本地结果见 `logs/review49child.txt`。
