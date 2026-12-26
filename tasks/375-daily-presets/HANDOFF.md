# 日常方案交接

- `src/daily_flow/daily_presets.py` 负责 schema 1 校验、白名单取值与文件读写。#378 可复用 validate(data)、preview(data)、Store.save_copy(name, data)，另存不应用。
- `src/daily_preset_dialog.py` 负责本机差异和消耗核对、忙碌拦截与应用。`src/look/desk.py` 只接入口和刷新。#366 的追加任务沿用本机配置。#374 全局预算没有并入方案。
- 用 tests.test_daily_presets 和 tests.test_daily_preset_dialog 复核。另在 Windows 175% 缩放、独立配置的 OK-SP 主窗口，通过两个进程验证保存、取消、重启、切换、复制、改名、删除及消耗提醒。启动和运行拦截、写入失败使用替身。未连接游戏、未消费或发起真实任务。
