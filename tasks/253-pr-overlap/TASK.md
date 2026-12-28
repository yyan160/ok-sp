# 任务说明

- 需求方：维护者（任务卡 #253，本文按卡面转录）
- 分支：feat/pr-overlap-253；执行者（负责 HANDOFF.md）：yyan160
- 目标：PR 有更新时，在 Actions 摘要中列出与同一目标分支其他开放 PR 的共同文件，只提示
- 文件边界：`.github/workflows/pr-overlap.yml`、`tools/pr_overlap.py`、`tests/test_pr_overlap.py`、`docs/pr-overlap.md`
- 约束与不做的事：
  - `pull_request` 事件，权限只读；不使用 `pull_request_target`、个人密钥或第三方服务
  - 不检出、不运行 PR 的代码；标题、路径等不进入命令，显示前转义
  - 取不全时写「未完整检查」；有重叠不使检查失败；不评论、不打标签
  - 不改现有 Windows 回归、`pr_recheck.py`、发布流程和分支保护
- 验收标准：见卡面五条
- 所需证据等级：合成测试 + 离线样例；合入后以一个真实 PR 的摘要核对
