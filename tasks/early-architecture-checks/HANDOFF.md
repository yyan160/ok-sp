# 提前检查架构的交接记录

- 基于 `8a43281e`，分支 `test/early-architecture-checks`。只有第一组增加提前检查，其余组按原流程并行执行。
- 本地复跑 `python -S -m unittest tests.test_architecture tests.test_import_cycles tests.test_architecture_entries -v`，17 项通过。
- `tests/test_pr_parts.py` 核对首组、执行顺序、失败处理、原有四组和汇总。旧版缺少提前检查时新回归失败。
- Windows 工作流相关回归通过 19 项，跳过 1 项 Linux 专用测试。启动、子会话导入、队列和冷启动共 28 项通过。
- 仅本地验证，GitHub 托管运行结果以新 PR 的检查记录为准。
