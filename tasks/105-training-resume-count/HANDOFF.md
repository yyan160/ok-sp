# 交接

- 记录时间：2026-12-21
- 分支与核对过的提交：fix/training-resume-count，基于 origin/main `88e68c9`；`5d3bf09` 修复，其后一个提交处理独立审查意见
- 一行状态：按回执序号去重已实现，独立审查无必须修改项，两条建议与一条细节已修；仅合成测试，未实机
- 下一步具体动作：维护者审查后合并；实机复测时在历练结算核验后、回大世界前切走窗口约 3 秒再切回，看任务页摘要「动作 / 已核验」与保存报告
- 阻塞或待维护者决定：
  - 回执身份约定（结果另带 `submitted_receipts`、`verified_receipts`）只写在 `orchestrator._receipts` 与 `TrainingResult` 文档中，未进 `contracts.py`。是否改为 contracts 中的可选字段，或改用模块标记 `cumulative_counts`，由维护者决定
  - `TrainingReceipt.serial` 在 `training_run.py`，超出卡面文件边界
- 已做改动：
  - `training_run.py`：`TrainingReceipt.serial` 进程内递增序号（`init=False, repr=False, compare=False`），相等比较、不可哈希、repr 均不变；`replace` 出的新回执另取序号
  - `daily_training.py`：`TrainingResult` 带本模块全部回执的序号（累计集合，不进 repr 和保存报告），计数取去重后的数量
  - `orchestrator.py` `_run_resumable`：带回执身份的结果，中断那次不先加入总览；每次结果按身份取并集写入本项计数，最终只由调用方加一次。没有这两项的普通结果走原路径
- 已核实结论与证据路径：
  - 原因：中断那次已把 1/1 加进总览，重进时模块因已提交拒绝重跑，但仍带回同一批回执，再加一次
  - 重进只读拒绝，不再调用 `run_training`；修复不改这一行为
  - 用 `id()` 作身份时，旧回执被释放后地址可能被新回执复用（审查脚本 id_reuse.py B 段：5 个先后释放的对象只有 1 个地址）
- 跑过的检查与结果：
  - 回归：`ResumeCountTests` 7 项、`ReceiptCountTests` 2 项。origin/main 上 0 场对照通过，其余计数用例失败；身份与 repr 两项在 `5d3bf09` 上失败
  - 定向变异 12 个全部被杀（首轮 7 个、审查后 5 个）
  - 其他模块：3000 组随机桩模块流程与 origin/main 逐字节一致；审查脚本 diff_real.py 跑 12 个真实模块测试文件、6 种注入场景，除历练本身（2/2、3/3 改为 1/1）和待核记录的本机路径、时间外与 origin/main 一致
  - 全量：普通 venv 1400 项通过（跳过 108），OK venv offscreen 1405 项通过（跳过 73）
- 待验证的假设：实机中断点是否只在已核验后、退出结算前
- 值得保留的失败尝试：只在历练模块报告增量会让本项结果显示 0，与总览不一致，弃用；用对象 `id()` 去重在回执被替换后会少计，改用序号
- 等待的实机反馈：见下一步

完成时写明结果和剩余限制。恢复时先核对当前检出和证据再动手。
