# 任务说明

- 需求方：维护者（任务卡 #117）
- 任务卡：#117
- 目标：一键日常 `总超时（秒）` 无效时，在取得输入租约前给出配置错误，不在没有有效时限时执行模块
- 分支：fix/daily-timeout-config（叠在 #116 的 fix/daily-bool-config `68d81e2` 之上）
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`src/daily_flow/orchestrator.py` 的配置校验和截止时间设置、`tests/test_daily_flow.py`
- 约束与不做的事：
  - 不改其他玩法（战斗、历练独立入口、活动）的时限；它们各自用 `int(task.config['总超时（秒）'])`
  - 保留合法数值、数值字符串、缺省和零值（0 = 不设整轮时限）约定
  - 中断恢复不重置整轮时限，不改写待核验记录
- 已有资料与缺口：卡面在 `8120de7` 合成复现 "nan"、-1 无截止时间，"inf" 截止时间为无穷大，"bad" 抛 ValueError；未观察到真实游戏无限运行
- 验收标准：见 #117 卡面三条
- 所需证据等级：合成测试
- 相关笔记：`tasks/116-daily-bool-config/`
- 交付物：代码、回归测试、本目录 TASK/HANDOFF
