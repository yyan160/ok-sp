# 子会话启动交接

- 分支 `refactor/child-launch-layers`。共享传输移至 `child_session_transport`，原运行时继续导出传输异常和单次发送函数。
- 启动请求的排队与实际进入由 `child_session_runtime` 负责。内部入口 `request_entry`、`enter_after_start` 和 `_entry_task` 已随宿主迁移。标题流程持有任务白名单及启动记录读取，保留原白名单和 `launch` 的别名。
- `test_child_start_imports` 在独立解释器检查启动、标题和传输，覆盖函数内反向导入。保留原有连接忙时取消、丢失应答、切换身份、F10 与月卡回归。
- 开放的 #109、#176 有旧版子会话实现，同步时保留此次分工、单次发送与新旧会话隔离。未真实登录游戏或操作账号。
