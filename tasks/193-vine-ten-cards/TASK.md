# 任务说明

- 需求方：维护者（任务卡 #193）
- 任务卡：#193 红藤秘弈适配 10/10 手牌，修复回合开始后无法进入牌桌
- 目标：遇到完整的 10 张手牌时，正常识别、决策、点选并核验变化；牌位与画面不符时不点击。牌位已用尔阁的实机画面核对
- 分支：fix/vine-ten-cards-193（叠在 fix/vine-raised-198 上）
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：
  - `src/daily_flow/modules/vine_rules.py` 支持手牌数的共用定义；`vine_recog.py` 十张牌位和偏差测量
  - `vine.py` 数量读数，`vine_plan.py`、`activities.py` 改用共用定义
  - `tools/offline_replay.py` 的 `vine-table --hand-size 10`；对应测试和 `docs/`
- 约束与不做的事：不动商店、领奖、超时上限和策略偏好；不绑定角色或固定回合；提交仍只发一次
- 已有资料与缺口：任务卡给出 10/10、回合 2/12 和从左到右的点数。协调人已用国服尔阁同一手牌的 16 张 4K 画面核对牌位，原图不入库
- 验收标准：见任务卡四条
- 所需证据等级：合成测试；牌位须由维护者的一张原图核对
- 相关笔记：tasks/196-vine-duplicate、tasks/198-vine-raised、tasks/146-vine-receipt
- 交付物：修复提交、tests/test_vine_ten_cards.py、逐牌位偏差命令、PR 说明
