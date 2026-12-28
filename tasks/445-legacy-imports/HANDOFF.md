# #445 两处共享键交接

- 基线 `b599305`。冷启动时检查日常配置会额外加载设置表单，格式化抽卡停止原因会加载导入器和读取模块。新增测试在原实现上可复现。
- `ADVANCED` 归 `src.task_registry`，`PROGRESS` 归 `src.gacha`。原有 `task_settings.ADVANCED` 和 `gacha.importer.PROGRESS` 仍导出同一对象。删除两条历史例外，保留旅馆人工接管提示例外。
- Windows Python 3.12，`python -S -m unittest tests.test_architecture tests.test_architecture_entries -v` 共 10 项通过。19 个相关模块分组运行共 445 项，443 项通过，2 项二维码用例在便携精简环境跳过，独立 OpenCV 环境补测均通过。
- 将全部相关界面测试混在同一进程运行时，原版和本分支均额外出现 Qt 布局对象已释放的异常输出，结果仍为 OK。分进程回归时无此异常。未改动界面逻辑，未启动游戏或执行真实输入。
