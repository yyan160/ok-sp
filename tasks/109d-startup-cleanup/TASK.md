# 任务说明

- 需求方：维护者 Xicheng-Z 同意按功能拆分 #176；接手者 yyan160
- 任务卡：Part of #97；拆分自 #176（原 #109，作者 xuan06zyx）的切片 D
- 目标：子会话启动清理只在可信子会话内、agent 启动后 180 秒内、按精确名称结束进程
- 分支：fork `feat/split-d-startup-guard`，基于 origin/main cecb953
- 文件边界：`src/child_session_guard.py`、`src/child_session_agent.py` 的清理接线、`tests/test_child_session_exact_guard.py`、`docs/child-session.md`
- 不做的事：窗口标题校验（切片 C）、前台恢复（切片 F）、清理后的持续巡检、新增进程名
- 约束：只影响 `--child-session`；任何核对失败都不结束进程；不回落到框架原有循环
- 验收标准：名单外、受保护、其他会话、自身进程树、身份变化、超时后的进程都不被结束；停止和异常时释放句柄与线程
- 所需证据等级：合成测试；真实子会话效果需实机操作
- 相关笔记：`docs/child-session.md`「启动时关闭的程序」
