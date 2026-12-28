# 任务说明

- 需求方：维护者（任务卡 #105）
- 任务卡：#105
- 目标：历练领奖已核验后短暂失焦，一键日常恢复前后按实际提交和核验次数汇总，同一回执不计两次
- 分支：fix/training-resume-count
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`src/daily_flow/modules/daily_training.py`、`src/daily_flow/orchestrator.py` 中的计数交接、`tests/test_daily_training.py`、`tests/test_daily_resume.py`；按独立审查建议另加 `training_run.py` 中 `TrainingReceipt` 的一个稳定序号字段（超出卡面边界，待维护者确认）
- 约束与不做的事：
  - 只改统计，不改计费流程：不为纠正计数重入战斗、重复领奖或清除待核验记录；已提交未核验时仍停止
  - `orchestrator.py` 为所有模块共用：其他模块（签到、邮件、漫游、侦探、地产）的恢复计数不变，需差分测试
  - 优先按回执身份去重，不做数字相减；需要改公共接口时先停下问维护者
- 已有资料与缺口：卡面基于 `439ce3f` 离线复现：一场显示 2/2、两场显示 4/4、未提交 0/0；未发现实际重复扣费。无实机日志
- 验收标准：见 #105 卡面三条
- 所需证据等级：合成测试；实机待补
- 相关笔记：#15 窗口恢复（`tasks/15-daily-resume/`）、#42 逐项结果（`tasks/42-daily-result-view/`）、`context/decisions.md`「独立历练连刷」
- 交付物：代码、回归测试、本目录 TASK/HANDOFF
