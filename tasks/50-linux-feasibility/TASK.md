# 任务说明

由需求方填写和修改（约 40 行以内）。范围变了就改这里；笔记不能替代当前的要求或授权。

- 需求方：维护者（任务卡 #50）
- 任务卡：#50（跟进 #1）
- 目标：给出可复核的 Linux 支持范围、阻塞点和实施顺序，先明确哪些能力可以复用，哪些需要平台适配。
- 分支：docs/linux-feasibility
- 执行者（负责 HANDOFF.md）：认领者
- 文件边界：CONTRIBUTING.md 仅补充 Linux 验证说明；tests/test_resolution.py 可复用的离线样例；可在 tests/ 新增；可在 docs/ 新增 Linux 可行性报告。需要修改共用接口时先说明。
- 约束与不做的事：调研卡。不交付 Linux 安装包，不进行大规模重构，不改 Windows 默认运行路径，不绕过游戏保护机制。
- 已有资料与缺口：#26、#31 已有 WSL 离线测试基础。核对 main.py、src/windows.py、src/estate_live.py、requirements.txt 及打包配置中的平台依赖。缺 Linux 桌面实机和官方 Linux 支持说明。
- 验收标准：
  1. 分别列出识别、界面、游戏运行、窗口绑定、截图、输入、紧急停止和打包依赖，标明已验证、未验证和阻塞原因。
  2. 给出可复跑的 Python 环境、测试命令、通过和跳过情况；区分 Linux 原生、WSL 离线测试和 Windows 实机结果。
  3. 确认游戏可运行性需要哪些官方支持和实测证据；证据不足时保留未知，不将离线通过写成 Linux 版可用。
  4. 提出最小验证方案和下一步任务，不改 Windows 默认运行路径，不绕过游戏保护机制。
- 所需证据等级：代码核查与 Linux 或 WSL 离线测试
- 相关笔记：CONTRIBUTING.md「提交 PR」、tasks/26-wsl-tests/
- 交付物：docs/linux-feasibility.md、CONTRIBUTING.md 补充、可选离线测试、PR（Closes #50）
