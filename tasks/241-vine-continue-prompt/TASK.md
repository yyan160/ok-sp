# 任务说明

- 需求方：维护者（任务卡 #241）
- 任务卡：#241 红藤秘弈对阵劳伦时，回合开始和胜利页反复卡在「点击空白处继续」
- 目标：两种提示页都能确认并各点一次继续，也能从提示页中途启动；界面未确认时不点
- 分支：fix/vine-continue-prompt-241（基于 origin/main 25bc273）
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：
  - `src/daily_flow/modules/vine_prompt.py` 新增，标题和继续提示的逐字笔画核对；`vine.py` 两页的判断
  - `src/daily_flow/activities.py` 点击前复核和停止说明；`failure.py` 停止文字归类
  - `tools/offline_replay.py` 新增 `vine-prompt`；对应测试、`docs/activities.md`、`docs/offline.md`
- 约束与不做的事：不降全局阈值，不延长等待，不无条件点固定坐标；不改选牌策略、商店、领奖和公共输入，不与 #236 混改；
  保留 #133、#135 的有限等待和复核；不写死劳伦或 12 回合
- 已有资料与缺口：任务卡给出的三组得分；没有 12 张停机原图，没有 1080p 回合开始页的失败样本
- 验收标准：见任务卡四条
- 所需证据等级：合成测试；12 张原图的改前、改后对照由维护者本地运行；连续推进待实机
- 相关笔记：tasks/187-vine-discard、tasks/65-vine-long-animation、tasks/16-multi-resolution
- 交付物：修复提交、tests/test_vine_prompt.py、单帧对照命令、PR 说明
