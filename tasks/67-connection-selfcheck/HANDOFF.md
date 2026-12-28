# 交接

- 下一步：在 Windows 跑 `py -3.12 -m unittest tests.test_connection_check -v`（含 1 条真实 pywin32 只读用例），再在选窗页和 `--tools` 本地工具各点一次「连接自检（只读）」，核对下方待验证项
- 记录时间：2026-12-21
- 分支与核对过的提交：feat/connection-selfcheck（PR #94），8c7f781 首版、0c6b630 独立审查修复，其后为维护者与 Codex 意见修复
- 一行状态：代码已实现，合成测试和离屏界面测试通过；真实 Windows 未测
- 阻塞或待维护者决定：是否把「连接自检（只读）」任务放进正式任务列表（现只在诊断列表）；越界改了 tests/test_core.py（诊断任务列表）和 tests/test_platform_imports.py（NEEDS_PLATFORM）
- 已做改动：
  - src/connection_check.py：Snapshot（只含数字和固定取值）→ evaluate（纯函数）→ details / summary；collect 复用 config.game_window、OK 窗口/WGC 查询、estate_live.integrity；check_templates 按清单校验；show_dialog 可重新检测、复制摘要；capture_target 读取 OK 捕获对象的窗口句柄与 WGC 会话目标
  - src/windows.py：选窗页和本地工具加「连接自检（只读）」；关闭自检后重新计算 120 秒等待时限
  - src/tasks/ConnectionCheckTask.py + src/config.py：诊断列表新增只读任务；取帧前后核对捕获目标；「完成后退出」开启时在取帧前和完成前都拒绝
- 维护者与 Codex 意见的修正（先写测试，在 0c6b630 上确认失败）：
  - 帧与窗口绑定：取帧前后的捕获目标须相同，且等于本次枚举到的唯一窗口；不同判异常，读不到判可能异常，都显示「未确认绑定，请重新连接」，并且不比较尺寸。句柄只在本地比较，快照只存 same/different/unknown
  - 完成后退出：与 DailyUnifiedTask.check_exit_policy 一样检查任务、配置和 executor 三处开关及退出事件
  - 非 WGC 后端取帧判异常「未用 WGC 取帧，实时任务不可用」；后端未知判可能异常，总体结论不会是全部通过
- 之前的修正：遮挡只计他人置顶窗口、读不到游戏权限且助手非管理员判可能异常、OK 不启用 WGC 判异常、退出异常照常抛出
- 跑过的检查：两套 venv 全量；负对照（0c6b630 源码 + 新测试）失败；本轮 12 个定向变异全部测出
- 待验证的假设（Windows）：重连时 hwnd_window.hwnd 与 WGC capture_hwnd 的实际变化时序；GetClientRect 与 WGC 帧在各 DPI 下是否一致；非管理员读管理员进程令牌是否被拒；置顶判定与多显示器/屏幕外的 WindowFromPoint
- 等待的实机反馈：上述各项；`windows.py` 按钮与计时器重置在 Linux 无法导入测试
