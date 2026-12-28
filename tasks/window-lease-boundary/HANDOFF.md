# 窗口租约交接

- `window_lease.py` 只依赖标准库，持有唯一的默认管理器。原有五个公共类型和函数仍可从 `actions` 导入，归档直接复用租约模块，保留自定义管理器注入。
- 修改前后运行相同的互斥和异常释放测试。新增的结构回归在旧版定位到归档函数内的反向导入。新旧租约实现逐字相同，单独导入账本不会加载动作网关。
- Windows Python 3.12 离线回归覆盖 22 个模块、688 项，其中 687 项通过、1 项因需要非 root 的 POSIX 权限跳过。另用 `python -S -m unittest tests.test_window_lease tests.test_architecture -v` 检查依赖与互斥，8 项通过。
- 停止文案扫描增加 `window_lease.py`。与 #410 的 `click_policy.py` 扫描项都需保留。
- 仅操作临时测试账本。未调用游戏或真实用户配置，未改变跨进程互斥能力。
