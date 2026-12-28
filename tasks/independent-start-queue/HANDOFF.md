# 队列与租约状态交接

- 基线 `8a43281e`。任务筛选移到 `src/start_queue.py`，原子会话的 `_onetime_tasks` 继续指向同一函数。运行中未启用的普通任务按对象身份保留，常驻任务只观察画面时不阻塞。
- `busy` 与 `PendingWatch.lease_busy` 直接访问 `window_lease`，待核提醒使用公开的 `held`。锁刚取得或尚未完全释放时也视为占用，不自行获取锁。
- `tests/test_start_queue_imports.py` 使用新解释器实际查询，`tests/test_pending_records.py` 验证仅提供公开状态的租约。未操作真实游戏账号。
