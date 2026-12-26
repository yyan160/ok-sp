# 活动测试隔离交接

- 基线 `6f104c3`。整表还原 `sys.modules` 会移除执行期间首次导入的模块，父包和调用方仍保留原对象，再导入时同一模块出现两份单例。
- `load_activity` 只清理 OK、图标组件、任务基类三处模块缓存，并还原父包的任务基类属性。隔离回归在子进程中从临时包导入真实 Python 子模块，核对模块、单例和替身清理前后状态，不依赖任何其他玩法。
- Windows Python 3.12，将新回归单独放回旧版，复现同路径两份 `fixture_probe.shared`。本分支 `python -m unittest tests.test_activity_module_isolation tests.test_failure_messages` 与反序各 87 项通过。
- 仅修改离线测试与任务记录，未改生产逻辑、未启动游戏。
