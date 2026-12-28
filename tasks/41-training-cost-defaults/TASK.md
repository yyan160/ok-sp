# 任务说明

- 需求方：维护者
- 任务卡：#41
- 目标：独立历练和一键日常的新配置都默认单倍 30，可选双倍 60。开始消耗前让玩家看清倍率、计划场数、预算与本轮预计最多消耗的精力。
- 分支：fix/training-cost-defaults
- 执行者（负责 HANDOFF.md）：yyan160 与 Claude Code
- 文件边界：src/daily_flow/modules/training_run.py（倍率默认值和预计消耗计算）；src/tasks/DailyUnifiedTask.py、src/tasks/TrainingTask.py（说明和预计消耗展示）；docs/unified-daily.md；docs/combat.md；tests/test_daily_training.py；tests/test_training_run.py；可在 tests/ 新增。另含两个测试替身补齐（维护者在 PR #55 认可）：tests/test_daily_flow_estate.py、tests/test_reward_signin.py。
- 约束与不做的事：不改变既有场数上限、扣费校验和续战流程。不迁移、不改写已保存的倍率、场数、预算和授权，不自动开启消费。与 #40「独立自动历练连续刷取」协调共用文件。
- 已有资料与缺口：原 `configure` 为独立历练设单倍，为一键日常设双倍、3 场、预算 180。日常说明文档仍写单倍且最多领取一次，现有日常测试断言双倍默认值。
- 验收标准：
  - 新配置两处均默认单倍，双倍仍可显式选择；保留已保存的倍率、场数、预算和授权状态。
  - 预计上限按有效场数、倍率和预算计算，不超过预算：3 场预算 180 时单倍最多 90、双倍最多 180；双倍预算 100 时最多 1 场 60。
  - 未启用、未授权或配置无效时说明原因，不给出消费承诺；预计上限与实际已扣精力分开展示。
  - 对照新旧配置、单场预算为 0 的既有语义和无效配置，任务说明、界面和实际策略一致。
- 所需证据等级：合成测试 / 离屏界面测试
- 相关笔记：docs/combat.md、docs/unified-daily.md
- 交付物：代码、测试、文档更新和本目录交接。
