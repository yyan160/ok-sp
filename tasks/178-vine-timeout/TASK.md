# 任务说明

- 需求方：维护者（任务卡 #178）
- 任务卡：#178 红藤秘弈重挑战途中被 15 分钟总超时打断，区分任务时限与牌局停滞
- 目标：默认设置下连续挑战有足够时间完成；牌局卡住时仍及时停手；两种停止说明能分清
- 分支：fix/vine-timeout-178（基于 origin/main 8fd0796）
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：
  - `src/tasks/ActivityTask.py` 红藤默认值、说明和旧值提示
  - `src/daily_flow/activities.py` 的时限检查与停滞计时
  - `src/daily_flow/modules/vine_shop.py` 只加核验回调；`src/daily_flow/failure.py` 只加两条停止说明
  - 对应测试、`docs/activities.md`、`tools/offline_replay.py` 的默认时限
- 约束与不做的事：不改咖啡工坊、E_s 估分、出牌策略、领奖授权、公共输入；不碰 #138 的改动行；不静默改写已保存的 900 秒
- 已有资料与缺口：v0.0.34 脱敏时间线（约 494 秒首局失败，893 秒最后一手，约 6 秒后到时）；没有可回放的画面
- 验收标准：见任务卡五条
- 所需证据等级：合成测试（模拟时钟、画面和输入替身）；实机连续通关另行验证
- 相关笔记：tasks/65-vine-long-animation、tasks/78-vine-redeal、tasks/146-vine-receipt、tasks/149-failure-messages
- 交付物：修复提交、tests/test_vine_timeout.py、PR 说明
