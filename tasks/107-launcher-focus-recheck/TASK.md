# 任务说明

- 需求方：维护者（任务卡 #107）
- 任务卡：#107
- 目标：命令行启动的标题页初次检测、3 秒延迟复核和确认主界面前采用一致的失焦处理。暂时被挡时停止输入，恢复后重新看画面，遵守原超时和点击上限
- 分支：fix/launcher-focus-recheck
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`src/launcher.py` 的 `enter_game` 与 `tests/test_launcher.py`
- 约束与不做的事：
  - 不改 GUI 启动（#87）、子会话（#97）或其他玩法；不改共享接口
  - 只有 `WindowTemporarilyBlocked` 可恢复；F10、用户接管、窗口身份变化等硬停止直接抛出
  - 不重置截止时间和点击次数；只有确认未按下鼠标的失焦不计次，已按下或结果不明时不盲目补点
- 已有资料与缺口：卡面离线复现（基于 `439ce3f`）。真实窗口失焦时长和系统表现未经实机
- 验收标准：见 #107 卡面三条
- 所需证据等级：合成测试；实机待补
- 相关笔记：context/decisions.md「新帧判断」（#69，FrameGate）
- 交付物：代码、`tests/test_launcher.py` 中 `EnterGameFocusTests`、本目录 TASK/HANDOFF
