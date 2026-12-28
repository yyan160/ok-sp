# 任务说明

- 需求方：维护者
- 任务卡：#64
- 目标：独立历练和一键日常可设「预留精力」。开始和续战同时遵守领取授权、场数上限、总预算和保留值。默认 0，旧配置及单场预算 0 的含义不变。
- 分支：feat/training-energy-reserve
- 执行者（负责 HANDOFF.md）：yyan160 与 Claude Code
- 文件边界：src/daily_flow/modules/training_run.py（估算、下一场判断和领奖前复核）；src/tasks/TrainingTask.py；src/tasks/DailyUnifiedTask.py（仅历练设置和提示）；tests/test_training_cost_display.py；tests/test_training_run.py；docs/combat.md；可新增本任务专用测试。共用接口调整先在卡上说明。
- 约束与不做的事：消费默认关闭，须授权、开关和上限；不得把预计剩余量标为已核实余额；结果不明停止，不购买精力，不重复提交。#63 多副本队列共用同一计算方式，切换目标不重复计算可消费额度。
- 已有资料与缺口：#41、#58 已有倍率、预算、续战和扣减核对。原地续战与从入口重进的可读余额时点不同。需覆盖读数缺失、扣减异常及恢复精力。
- 验收标准：
  - 余额 135、预留 45、预算 180、上限 5 场：单倍最多 3 场，双倍最多 1 场；余额等于预留值时不入场。
  - 展示预留值、有效场数、预计最多消耗和停止原因；预算、场数或余额任一不足即不续战。
  - 预留生效时结算页不能确认余额，先回可核对余额的入口或安全停止，不凭旧读数继续可能消费的动作。
  - 提交前复核设置与余额；读数冲突、授权撤销、扣减异常或回执不明时停止。
  - 预留 0 的旧配置、多目标连续执行及两种入口使用相同计算规则。
- 所需证据等级：合成测试 / 离屏界面测试
- 相关笔记：docs/combat.md、tasks/40-training-standalone-runs/、tasks/41-training-cost-defaults/、context/decisions.md「独立历练连刷」
- 交付物：代码、测试、docs/combat.md 与 docs/unified-daily.md 说明、本目录交接。
