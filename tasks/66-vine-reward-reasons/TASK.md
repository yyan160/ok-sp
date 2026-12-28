# 任务说明

- 需求方：Xicheng-Z（维护者）
- 任务卡：#66
- 目标：把笼统的「奖励或行程未确认」拆成具体原因；仅在尚未发送领奖动作时，对标价或行程读数短暂缺失做有限复读。
- 分支：feat/vine-reward-reasons
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`src/daily_flow/modules/vine_reward.py`；`src/daily_flow/modules/vine.py` 仅整局结算页判断；`src/daily_flow/activities.py` 仅红藤领奖结果处理和提示；`tests/test_vine_reward.py`、`tests/test_vine_campaign.py`、本任务新测试。
- 约束与不做的事：不改牌局决策、商店购买、角色开局；共用接口需调整时先在卡上说明；不在公开报告写入完整 OCR、原始日志或身份信息。
- 已有资料与缺口：反馈「已核验领取 0/1，消耗 0 点空闲行程」，缺少当时结算页证据，无法确定是哪一分支；本任务用模拟读数区分分支。
- 验收标准：
  1. 区分整局结算与回合胜利、结算未稳定、行程不足、价格或份数不符、已经领取、玩家未授权、提交后回执不明；证据不足时明确显示无法确认。说明未提交 / 已提交待核验 / 已核验三种结果。
  2. 短暂缺少标价或行程读数时只读取新帧；恢复并满足原条件后最多提交一次；达到复核上限给出具体提示。
  3. 保留单笔 5 点、领取次数和总上限；多份预览或费用冲突时不按默认数量领取。
  4. 动作已发出但回执缺失时保留待核记录，不重发、不宣称实际消耗为零；胜负两类结算和领取次数为 0 的免费路线都要回归。
- 所需证据等级：合成测试（实机到账另需证据）
- 相关笔记：tasks/65-vine-long-animation、tasks/78-vine-redeal（同一红藤活动循环）
- 交付物：代码、`tests/test_vine_reward_reasons.py`、`tests/test_vine_campaign.py` 新增用例、本目录 HANDOFF.md
