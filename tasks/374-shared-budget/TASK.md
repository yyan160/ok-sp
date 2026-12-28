# 一键日常共享预算

- 需求方：Xicheng-Z，任务卡 #374，执行者 yyan160，分支 feat/shared-budget-374
- 首批交付：独立预算计算、余额变化核对、确认去重与待核验锁定。
- 文件范围：src/daily_flow/reward_budget.py、tests/test_shared_budget.py、本任务记录。
- 精力与空闲行程各自记账。只能收紧已有单项授权，必须同时满足单项上限、剩余额度、余额扣除预留。
- 复用待核验记录的 token，不增加消费入口，不代替到账证据，不清除历史记录。
- 证据：离线测试。后续接入 #366 和 #353，再核对实际跨任务消耗与报告。
- 第二批范围（见 #374 认领说明）：DailyUnifiedTask、desk.daily_items、failure、daily_resume 的旅馆资源类型，daily_training、training_run、hotel_reward、coffee_reward、vine_reward、street_hunt 各自原有扣费入口，tests/test_shared_* 及 docs/unified-daily.md。
- 验收：默认关闭，不覆盖单项开关和历史待核验记录；两种资源独立检查和汇总，确认后只计一次。#353 未合入前不修改周本。
- Windows 离线回归：ActionJournal.begin 用 64 位随机数替代时间戳，避免同一时刻两笔领取共用去重标识。沿用原记录格式和核验规则。
