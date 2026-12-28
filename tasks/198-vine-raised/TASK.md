# 任务说明

- 需求方：维护者（任务卡 #198）
- 任务卡：#198 红藤秘弈修复亮色背景与抬起牌顶连成一片导致「手牌未读全」
- 目标：亮色服饰或特效紧贴牌顶时，仍能区分停稳的抬牌、落下的牌和移动中的牌
- 分支：fix/vine-raised-198（基于 origin/main）
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：
  - `src/daily_flow/modules/vine_recog.py` 逐槽判断抬起或落下
  - `vine.py`、`activities.py` 只在停止说明中写出未读出的牌位和原因
  - `tools/offline_replay.py` 的 `vine-table` 逐槽对照；对应测试和 `docs/offline.md`
- 约束与不做的事：不放宽全局容差，不增加重试，不写死槽号或角色，不用相邻牌高度推断；
  不改弃牌按钮（#187）、重复牌（#196）和手牌数量（#193）；提交仍只发一次
- 已有资料与缺口：一张停机图的牌顶 `[808, 809, 742, 729, 742, 742, 809, 809]`，第 4 槽偏 13 像素；
  没有原图，其余五次只有同类日志，原因未知
- 验收标准：见任务卡四条
- 所需证据等级：合成正反例、连续帧输入替身；停机图离线对照由维护者本地运行
- 相关笔记：tasks/196-vine-duplicate、tasks/187-vine-discard、tasks/70-offline-replay
- 交付物：修复提交、tests/test_vine_raised.py、逐牌位对照命令、PR 说明
