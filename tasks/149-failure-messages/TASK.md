# 任务说明

- 需求方：维护者（任务卡 #149，本文按卡面和认领评论转录）
- 任务卡：#149
- 目标：任务停止后，玩家在任务页看懂停在哪一步、为什么、下一步做什么；开发者能用同一份脱敏信息定位
- 分支：feat/failure-messages-149（第一部分，已合入 #161）、feat/failure-messages-149b（第二部分）
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：新增 src/daily_flow/failure.py；src/daily_flow/report.py、src/overview.py、src/preview.py、src/tasks/{DailyUnifiedTask,ActivityTask}.py 的展示部分；第二部分新增 src/daily_flow/stop_outcome.py、tests/test_stop_outcome.py，改 CombatTask、HotelTask、TrainingTask 的展示部分；tests/test_failure_messages.py
- 约束与不做的事：只改信息呈现。不增加点击、消费、重试或超时，不改 F10、失焦保护、执行器流程和共用接口；不新建第二套结果窗口
- 交付：第一部分为共用格式、一键日常和咖啡工坊；第二部分接入战斗、旅馆、历练和红藤
- 选咖啡的理由：`_ActivityTask.run` 边界接一处即可；停止文字少且固定；开工时未合并的 #158（已合入）、#138 都改红藤和 activities.py，咖啡不与它们重叠
- 验收标准：
  - 首行给出任务、步骤、原因和建议；长内容可展开、可复制；窄窗口和大字号可读
  - 区分窗口失焦、手动接管、页面未识别、识别冲突、等待超时、未提交、已提交待核验、已核验；显示实际次数及上限；没有发出证据时不写成已提交
  - 有待核验记录时直达 #143 的入口；不提示清日志、删文件或无条件重跑
  - 去重，保留首次原因和最终结果；显示、复制、保存均不含账号、UID、识别全文、密钥或个人路径
- 所需证据等级：合成测试、离屏界面测试；Windows 高缩放由维护者确认
- 相关笔记：[#42](../42-daily-result-view/HANDOFF.md)、[#143](../143-pending-recovery/HANDOFF.md)

## 接入情况

接入都在任务 `run()` 的边界做（src/daily_flow/stop_outcome.py），执行器不动。

| 任务 | 状态 | 判断「可能已发出」的依据 |
| --- | --- | --- |
| 一键日常、咖啡工坊 | 第一部分（PR #161） | 编排器备注、行令说明；claim_once 现场 |
| 自动战斗、希尔伯特旅馆 | 第二部分 | 本身没有领取。只看本轮是否新出现待核验记录 |
| 自动历练（单项、队列） | 第二部分 | 每场回执、execute 现场（领奖和续战）、新记录。点击函数返回后才写「已提交」 |
| 红藤秘弈 | 第二部分 | RewardUncertain、VineShopUncertain、领奖和买卖现场、新记录。商店结果不明后牌局继续时，首行同时点名 |
| 自动地产收益领取（已不注册） | 不接入 | 若恢复入口再接 |
| 只读诊断、连接自检 | 不接入 | 没有提交动作；连接自检已有自己的建议和摘要（#67） |

## 与 PR #138 的关系

它新增的两句停止文字已提前归类（页面未识别、识别冲突），合入先后不影响测试。合入后把 `KnownTextTests` 里对「张新帧仍未恢复」的例外去掉即可。
