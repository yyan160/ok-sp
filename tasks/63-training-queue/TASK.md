# 任务说明

- 需求方：维护者
- 任务卡：#63
- 目标：独立「自动历练」可按顺序安排多个目标（分类、副本、场数），可增删、排序并保存；启动前展示计划和消耗上限，结束后逐项说明已核验场数和停止原因。未配置队列时保留原单目标行为。
- 分支：feat/training-queue
- 执行者（负责 HANDOFF.md）：yyan160 与 Claude Code
- 文件边界：src/tasks/TrainingTask.py；src/daily_flow/modules/training_run.py、training_options.py、training_return.py；tests/test_training_run.py；docs/combat.md；可新增本任务专用模块和测试。共用接口调整先说明。
- 约束与不做的事：复用 RunPolicy、remaining、预留规则、run_rounds 和领取回执，不复制识别和战斗流程。切换副本前确认上一项安全退出，再核对目标名称和直达按钮；前往、追踪、最近图钉不代替直达。结果不明、失焦或用户停止时整个队列停止，不重复领取。
- 已有资料与缺口：#40、#41、#64 已有单目标连刷、预计消耗和预留精力。缺不同副本间返回列表、重新选中目标及传送后的实机记录。
- 验收标准：
  - 两项均单倍、余额充足、总预算 120 时最多核验 2+2 场；切换不重置预算；预算不足一场时不开新场。
  - 同一目标可沿用原地续战；入场前不可用且确认回到安全页面时记录原因并继续下一项。
  - 覆盖未配置队列的旧设置、混合可用目标、预算耗尽、第二项开始前中断和上场回执不明。
- 所需证据等级：合成测试 / 离屏界面测试；单独标明真实跨副本导航是否验证。
- 相关笔记：docs/combat.md「自选历练」、tasks/40-training-standalone-runs/、tasks/64-training-energy-reserve/、context/decisions.md「独立历练连刷」
- 交付物：代码、测试、docs/combat.md 说明、本目录交接。
