# 定时开始交接

- `src/daily_timer.py` 管 Windows 里的计划。`installation` 核对顶层程序和包清单，`schedule` 只管本用户的一条，写完都重新读一遍。读写放在单独的进程里，最多等 6 秒，超时就结束，不会过后才改动计划。
- 登记时密码要传 `None`。传空文字，Windows 会按密码不对拒绝（0x8007052E），替身查不出来，测试里已照这个行为写。
- `src/daily_timer_start.py` 的 `prepare` 先拿 OK 的实例锁，助手已开就只发一个系统事件。原窗口和冷启动都再核对一次 Windows 记的触发时间，只认登记的那一分钟、90 秒以内。
- 新版从 `src/look/desk.py`、原版从 `src/task_settings.py` 打开同一个窗口 `src/daily_timer_ui.py`。定时时间不写进日常配置，也不随方案切换。
- 到点执行 `ok-sp.exe --daily-timer -t DailyUnifiedTask`。一键日常拒绝 `-e`，所以不用旧的 `-t 1`。定时启动不问更新源，不弹新版说明。
- 开没开始、为什么没开始，看定时窗口或 `logs/daily-timer.log`。
