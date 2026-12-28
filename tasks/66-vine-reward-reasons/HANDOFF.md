# 交接

- 记录时间：2026-12-21
- 分支与核对过的提交：feat/vine-reward-reasons，基于 origin/main e09a147；00ae039 后追加独立审查修复
- 一行状态：领奖停止原因已拆分并显示给玩家，提交前有限复读新帧；仅合成测试
- 下一步具体动作：维护者审查；实机分别在胜利、失败整局结算页以「领取次数 1」运行，记录停止提示属于哪一原因
- 阻塞或待维护者决定：
  1. `claim_once` 仍返回整数，改为 int 子类 `Claim`（带 stage / reason / text），咖啡、骑术不受影响；红藤的 `read` 须接受关键字 `why`（活动里的 `reward_frame(**kwargs)` 已转发）
  2. 写入待核记录后，点击前复核失败也按「已提交待核验」处理（保守，不撤销记录）。是否可证明未发出、改用 withdraw_unsent，留待维护者决定
  3. 未改 vine.py：回合胜利与整局结算的区分放在 read_reward 的只读诊断里（缺整局标志时探测回合胜利横幅与线索栏）
- 已做改动：
  - `vine_reward.py`：REASONS 原因表；`read_reward(..., why=None)` 在返回 None 前写原因，额外诊断识别只在传入 why 且原判断未通过时进行，原读取顺序不变；`claim_once` 每个提交前分支返回带原因的 `Claim(0)`；标价或行程读数缺失时整段重来、只取新帧，合计最多重读 REREADS=3 次（按重来次数计，混合情形实际读帧更多），恢复后须与首次可领读数一致；已提交后异常抛 `RewardUncertain`（RuntimeError 子类，含「结果不明」「已提交待核验」「本笔行程消耗未确认」），记录保留
  - `activities.py`：仅红藤，未提交时返回「红藤领奖未提交：原因」；待核验时补「此前已核验领取 m/n，已核验消耗 k 点，不含本笔」后抛出
  - `tests/test_vine_reward.py`：替身 read 接受关键字参数
  - 审查修复：`Claim` 可复制、可 pickle；上限提示改为「已重读 3 次新画面仍未恢复」；回合胜利分支注明仅作防御；活动补充次数后仍抛 `RewardUncertain`（保留类型与阶段）
- 已核实结论与证据路径：tests/test_vine_reward_reasons.py、tests/test_vine_campaign.py::RewardReasonCampaignTests
- 跑过的检查与结果：见 PR 说明（两个虚拟环境全量通过；origin/main 反向对照失败；15 个定点变异全部被测出；独立审查 20000 组 claim_once 与 60000 组 read_reward 模糊测试未见重复领取或提交后误报未提交）
- 待验证的假设：实机加载时缺失的确是标价或行程读数，且 3 帧内恢复；回合胜利诊断模板在整局结算页不误命中
- 等待的实机反馈：停止提示的具体原因与当时画面是否一致
