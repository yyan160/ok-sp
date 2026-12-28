# 实时辅助急停键交接

- 基于 `67db791`，分支 `refactor/assist-stop-key`。原实现每次运行打轴都回到组装它的 AssistTask 取急停判定。
- 只读判定移至 `daily_flow/player_input.py`，保留 `AssistTask.f10_down`。打轴的只提醒模式直接读取，程序打仍由实时辅助入口检查。
- `tests/test_axis_task.py` 用模拟键位确认低位不触发停手，按住时停监听、收提示，再暂停。禁止再次导入组装模块时，旧版在提醒模式失败。
- Windows 下只读核对系统按键状态。按下 F10、战斗和失焦行为使用替身验证，未向游戏派发输入。
