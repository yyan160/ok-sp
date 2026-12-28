# 任务说明

- 需求方：维护者（任务卡 #187）
- 任务卡：#187 红藤秘弈弃牌后点选新牌时，弃牌按钮受亮色背景干扰导致 unknown 停机
- 目标：弃牌后鼠标移到第 1、2 张牌、按钮背景变亮时仍能继续选牌；真正切页或牌面变化仍停手
- 分支：fix/vine-discard-187（基于 origin/main f7b7022）
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：
  - `src/daily_flow/modules/vine.py` 牌桌判断，`vine_recog.py` 弃牌字样局部复核
  - `src/daily_flow/activities.py` 点选单张前的复核与停止说明
  - `src/daily_flow/failure.py` 停止文字归类；`tools/offline_replay.py` 新增 `vine-table` 单帧对照
  - 对应测试、`docs/activities.md`、`docs/offline.md`
- 约束与不做的事：不降全局阈值，不放行其他 `unknown`；不改策略、购物、领奖、光标保护、总时限和 #178 停滞计时；
  出牌、弃牌提交不重发；不绑定角色、服装或回合
- 已有资料与缺口：三例的得分与动作（.6649 第 2 张，.6702、.6715 第 1 张）；没有三张停机原图
- 验收标准：见任务卡四条
- 所需证据等级：合成测试；三张原图的改前、改后对照由维护者本地运行
- 相关笔记：tasks/78-vine-redeal、tasks/146-vine-receipt、tasks/70-offline-replay、tasks/149-failure-messages
- 交付物：修复提交、tests/test_vine_discard.py、单帧对照命令、PR 说明
