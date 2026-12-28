# 任务说明

由需求方填写和修改（约 40 行以内）。范围变了就改这里；笔记不能替代当前的要求或授权。

- 需求方：维护者（任务卡 #26）
- 任务卡：#26
- 目标：在没有游戏和 Windows 桌面的 WSL 环境运行 `unittest discover`，可移植的用例能执行，只有确实依赖 Windows 的用例才按原因跳过。Windows 上原有检查继续运行。PR #18 和 #19 都记录过 WSL 上的 3 个错误；先在最新主线复现并列出实际失败项，错误数量不作为验收标准。
- 分支：test/wsl-discovery
- 执行者（负责 HANDOFF.md）：认领者
- 文件边界：优先检查 tests/test_architecture_interfaces.py、tests/test_windows_startup_binding.py。可修改其他有相同复现证据的测试文件。可补充一个供测试复用的替身和简短的 WSL 复跑说明。
- 约束与不做的事：不改生产代码、不改发布流程、不在全局注册假的 Windows 模块。公共输入层变更另开卡。不可吞掉一般异常、删除断言或整批跳过。
- 已有资料与缺口：PR #18、#19 的 WSL 测试记录。缺 Windows x64 实际运行环境。
- 验收标准：
  1. 同一 WSL 环境分别跑基线和改动版，记录 Python、NumPy、OpenCV 版本及通过、失败、跳过数。复跑命令为 `python -m unittest discover -s tests -v`。
  2. 解决由 Win32 导入造成的发现失败。若一个文件混有纯逻辑测试，仅隔离确实需要 Windows 的部分，给出清晰的跳过原因。
  3. 给一条原本被导入错误挡住、现在能在 WSL 跑的测试，或说明该文件为何全部依赖 Windows。
  4. Windows x64、Python 3.12 仍能执行原有平台用例。PR 中写明自己未验证的环境。
- 所需证据等级：合成测试
- 相关笔记：CONTRIBUTING.md「提交 PR」
- 交付物：测试文件改动、WSL 复跑说明、PR（Closes #26）
