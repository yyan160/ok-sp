# 交接

- 以 docs/architecture.md 为边界说明，context/architecture.md 保留现有入口索引。协作与测试要求见 CONTRIBUTING.md。
- tests/test_architecture.py 静态解析项目源码。历史依赖按来源和目标列在 LEGACY 中，移除旧引用时删除对应例外。
- 只改开发说明、模板和测试。战斗、导航、注册和工坊业务迁移分别由对应任务负责。未操作游戏或生产服务。
