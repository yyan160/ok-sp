# 创意工坊交接

- 提审分支 feat/workshop-desktop 基于 c6f9c24，仅包含工坊桌面端。普通桌面 UI 使用 ok-script 3.0.26 的 PluginTab，保持 custom_tasks 关闭。框架升级时复核 _confirm_import、_start_job、_install_prepared 和插件来源记录格式。
- src/workshop_cloud.py 连接工坊，src/workshop_page.py 展示社区与随包作品。在线投稿、审核和历史版本由独立 Cloudflare Worker 提供。workshop/catalog.json 只用作随包目录。使用说明见 docs/workshop.md。
- 生产访问检查只读取健康状态和公开目录。GitHub 授权、真实账号配对、投稿、审核、更新全流程仍需用户配置密钥后实测。不要向生产库灌入模拟作品。
- 本地检查使用 tests.test_workshop_cloud、tests.test_workshop、tests.test_core、tests.test_platform_imports、tests.test_distribution。打包使用独立版本号，确保 app.json 的 update_note 与 available_versions 均为数组，运行 tools/verify_release.py 校验。
