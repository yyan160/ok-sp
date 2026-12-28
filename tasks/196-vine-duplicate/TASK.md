# 任务说明

- 需求方：维护者（任务卡 #196）
- 任务卡：#196 红藤秘弈允许不同牌位出现同点数同花色的牌，修复双绿 K 整手被拒
- 目标：两张牌面相同、位置不同的实体牌都能保留；选牌、计分、出牌、弃牌和回执按各自槽位处理
- 分支：fix/vine-duplicate-196（基于 origin/main）
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：
  - `src/daily_flow/modules/vine_recog.py` 逐槽读牌和同牌面核对；`vine.py` 新手牌回执
  - `src/daily_flow/modules/vine_rules.py`、`vine_plan.py`、`src/daily_flow/vine_engine/` 中按牌面去重的地方
  - `tools/offline_replay.py` 的 `vine-table` 增加逐牌位对照；对应测试和 `docs/offline.md`
- 约束与不做的事：不改策略偏好、手牌数量（#193）、牌顶定位（#198）、商店、领奖和时限；
  不推断重复牌的特殊加成；不直接删掉去重检查，每一项换成按牌位的证据；提交仍只发一次
- 已有资料与缺口：复现牌序 `kG, kG, tG, 9Y, 9G, 5G, 4G, 2G`；没有停机原图，没有重复牌的实机计分
- 验收标准：见任务卡四条
- 所需证据等级：合成测试；原图离线复读由维护者本地运行
- 相关笔记：tasks/187-vine-discard、tasks/146-vine-receipt、tasks/70-offline-replay
- 交付物：修复提交、tests/test_vine_duplicate.py、逐牌位对照命令、PR 说明
