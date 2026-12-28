# 任务说明

- 需求方：维护者（任务卡 #67）
- 任务卡：#67 游戏连接失败时提供只读环境自检和具体处理建议
- 目标：连接不上或任务启动失败时，玩家直接看到失败环节、已通过的检查和下一步建议
- 分支：feat/connection-selfcheck
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：src/windows.py、src/estate_live.py（只复用）、src/config.py、docs/offline.md、tests/test_windows_startup_binding.py、tests/test_windows_reconnect.py；新增 src/connection_check.py、src/tasks/ConnectionCheckTask.py、tests/test_connection_check.py。另改 tests/test_core.py（诊断任务列表）和 tests/test_platform_imports.py（NEEDS_PLATFORM）
- 约束与不做的事：不发送键鼠、不切前台、不启动或修改游戏、不提权；不新增截图后端；不改 estate_live 绑定状态；共用接口要改先在卡上说明。#45 全屏适配、#49 国际服启动器不在本卡
- 已有资料与缺口：windows.py / estate_live.py 已有窗口身份、完整性级别、WGC、尺寸检查，但检查时点不同；没有真实 Windows 和游戏环境
- 验收标准：
  - 区分未找到游戏、多个候选、最小化或遮挡、权限不一致、无法取帧、客户区与帧尺寸不符、模板缺失或不完整；检测不到显示「未检查」或「未知」
  - 展示客户区尺寸、截图尺寸、比例及可获取的缩放；不凭缩放或 Windows 版本单独判故障
  - 每个异常有建议，可重新检测；可复制摘要不含账号、UID、窗口标题原文、完整路径或截图
  - 全程只读，既有连接和输入保护照常
- 所需证据等级：合成测试、离屏界面测试；真实 Windows 结果另列
- 相关笔记：context/decisions.md「客户区尺寸」（#18）、「多比例坐标」（#44）、「截图隐私」（#60）
- 交付物：本地按功能提交，PR 由维护者或主智能体决定
