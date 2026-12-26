# 验证

框架通过 enable_after_start 在所选任务前排入 LauncherTask，由它调用原有窗口连接流程，再切前台和登录。普通桌面不再替换 start_device，子会话保留原分派。启动器路径沿用 GUI 的游戏路径和 TapTap 入口，不再读取 CLI 专用注册表、环境变量或缓存。普通桌面 -t 1 只启动和登录，日常使用 -t DailyUnifiedTask。
