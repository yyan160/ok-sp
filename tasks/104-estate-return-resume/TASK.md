# 任务说明

由需求方填写和修改（约 40 行以内）。范围变了就改这里；笔记不能替代当前的要求或授权。

- 需求方：维护者（任务卡 #104，本文按卡面转录）
- 任务卡：#104
- 目标：地产已因证据不足选择退出时，窗口恢复后应完成返回或安全交接，不能把这次恢复当成新一轮地产任务
- 分支：fix/estate-return-resume（基于 origin/main）
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`src/daily_flow/modules/estate.py`、`src/estate_run.py`、`src/daily_flow/estate_runner.py` 和 `tests/test_estate_entry.py`；必要时仅调整 `orchestrator.py` 的恢复交接，保留其他模块的恢复行为
- 约束与不做的事：可随 PR 提交相关脱敏识别模板、清单与校验；勿公开个人配置、账号、UID、完整日志或整帧
- 已有资料与缺口：基于 Windows 主线 439ce3f 离线复现。`EntryModuleTests.make([(UNKNOWN_VIEW, PLAN)])` 模拟计划阶段读数不全，wait_window_ready 返回 True；退出地产后到达主菜单或主界面、尚未确认返回时 driver.check 一次性抛出 blocked，下次进入地产的脚本设为 [(READY, None)]。两个中断点均复现第二次进入地产、派发 1 次「当前可领取」（替身动作，非实际领取）
- 验收标准：
  1. 已决定不领取并进入返回阶段后，在城中动向、菜单、主界面分别注入可恢复中断。恢复后本轮地产入口点击总数仍为 1，领取为 0
  2. 安全返回时保留未完成原因并交接下一项。无法确认时停止输入。领取结果不明时保留待核验记录
  3. 对照正常进入可领取页、返回前短暂遮挡、用户主动停止与全新一轮，防止把旧轮返回状态带入新一轮
- 所需证据等级：合成测试；附可复跑命令、实际结果及未测范围，没有实机证据时明确标注
- 相关笔记：[#79 交接](../79-estate-entry-diagnosis/HANDOFF.md)、[决定记录](../../context/decisions.md)「地产入页」
- 交付物：PR，写明复跑命令、实际结果和未测范围
