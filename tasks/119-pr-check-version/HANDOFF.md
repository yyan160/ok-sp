# 交接

- 记录时间：2026-12-21
- 分支与核对过的提交：ci/pr-check-version，已变基到最新 origin/main
- 一行状态：版本标识与只读复测判断已实现，独立审查的问题已修复，合成历史测试通过；Actions 摘要待在真实 PR 上核对
- 下一步具体动作：开 PR 后查看本 PR 检查的 Summary，核对「实际检出提交」的两个父提交与事件 base/head；主线前进后按摘要命令，从可信主线检出运行一次 `tools/pr_recheck.py`
- 阻塞或待维护者决定：是否自动复跑（本次不做，不为每次 main 更新重跑开放 PR）
- 已做改动：
  - `.github/workflows/pr-tests.yml` 检出后的只读步骤写入检查摘要：事件 PR head、事件 base、实际检出提交及其父提交，取不到写「未确认」；给出带 `+` 的 fetch 命令（强制推送后也覆盖旧引用）和 `--remote`，说明远程指上游仓库、改工作流的 PR 其摘要不可信。权限仍为 `contents: read`，无密钥，不用 pull_request_target，失败不阻断测试
  - `tools/pr_recheck.py`：unchanged / docs_only 须同时满足「重新计算的检查时合并结果与当前合并结果在非文档文件上相同」；in_main 无需复测（以主线自身检查为准）；head_changed / base_rewritten / workflow_changed / merge_changed / same_file / manifest / interface / other_code 需复测（1）；conflict（3）；缺 `--tested-head` 或提交取不到为未确认（2）。不继承 GIT_DIR 等重定向变量
  - `tests/test_pr_recheck.py` 在临时仓库合成各类历史；CONTRIBUTING 补用法
  - 维护者复审（2026-12-23）：摘要、CONTRIBUTING 和脚本说明改为从可信主线检出运行工具，用 `--repo` 指向待检查仓库，不在 PR 检出目录运行 PR 自带的副本；fetch 成功后才运行工具；`tasks/` 下的非 Markdown 文件不再算只改文档
- 已核实结论与证据路径：
  - 浅克隆下 `git rev-list --parents` 不给父提交，`git cat-file -p` 可以，已在本地浅克隆合并提交上核对摘要脚本
  - 真实提交复现 #82/#94：在 `764cc72` 上只应用 #82 的改动作为新主线，PR 取 #94 head `15e1f15`。判为 manifest + interface，退出 1；实际合并后 `tests.test_connection_check` 报 `414 != 412`
  - Codex 审查（PR #130）：PR 把一个目录拆分移动、主线在旧目录新增文件时，merge-tree 退出 1 但冲突文件列表为空，旧版误判无需复测。现以退出码 1 判冲突，路径取自冲突列表和信息段，都没有时给出通用原因；检查时的组合本身冲突视为未确认
  - 独立审查复现：主线合入 PR 首个提交后又撤销（r1），旧版误判无需复测，现判 merge_changed 退出 1；缺 tested-head（r2c）旧版退出 0，现退出 2
- 跑过的检查与结果：`tests.test_pr_recheck` 26 项通过；新增回归用例在旧版 `fecff41` 上 6 项失败 1 项出错；负对照见 PR 说明
- 待验证的假设：GitHub 在 pull_request 事件中检出 `refs/pull/N/merge`，第一父为当时主线，第二父为 PR head；事件载荷的 base.sha 可能滞后，以父提交为准
- 已知限制：导入关系只看一层；docs/、context/ 与 *.md 视为测试不读取（tasks/ 下的数据文件会被测试读取，不算文档），若今后测试读取这些文件须从 DOC_PATTERNS 移除；merge-tree 需 git 2.38+，并会向对象库写入合并结果
