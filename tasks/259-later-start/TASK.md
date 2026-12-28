# 任务说明

- 需求方：维护者（#259，使用中发现的问题）
- 任务卡：Part of #259
- 目标：第二次及之后从任务页启动任务，也执行完整的启动步骤；WGC 断开后能自动重连
- 分支：`fix/later-start-skips-launch`
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`src/start_queue.py`（新增）、`src/windows.py`（`_task_running`、`_start_game_device` 中调整窗口的判断、`install_game_start`）、`src/tasks/FramePumpTask.py`、对应测试、`docs/child-session.md` 和 `tasks/109f-game-start/HANDOFF.md` 里已不成立的一条限制
- 约束与不做的事：
  - 不改 ok-script，不改 `_start_game_device` 的其他步骤；避开未发布的 `fix/startup-f10-gaps` 和 #232 的改动行
  - 普通任务正在运行、排队或暂停时，行为与之前相同
- 验收标准：任务页启动与首次启动一致；UID 遮挡与之前一样更新和清除；全量测试没有新失败
- 所需证据等级：合成测试；实机待维护者或授权测试者补
- 相关笔记：#259 的复现表
- 交付物：代码、测试、本目录 TASK/HANDOFF
