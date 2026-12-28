# 交接

- 记录时间：2026-12-29
- 分支与核对过的提交：`claude/funny-davinci-x7brxm`，基于上游 main `8bd7880`
- 一行状态：代码和合成测试完成，待 Windows 测试与实机
- 下一步具体动作：在 #673 认领并提 PR，看 Windows 检查结果
- 阻塞或待维护者决定：无
- 已核实结论：ok-script 3.0.26 的 `host.settings()` 默认值没有 `auto_start_game`，`Config.verify_config()` 会删掉它并写回文件，所以原来写 `false` 从不生效。原有用例直接传入字典，没有经过这一步。文档说的界面设置也不存在
- 已做改动：`install()` 包装 `host.settings()`，在框架第一次读取前取出用户的值，读完放回；不复制框架的默认值。没有该项或不是 true/false 时写入 `true`
- 跑过的检查：新用例在 Linux 上接 3.0.26 的真实 `host.settings()` 和 `Config`（只替换 `winreg`，未走 Qt 的 `install()`）通过，去掉改动则六种情况全部失败。Linux 测试镜像（ok 环境）里子会话、启动、标题和架构五个文件 240 项通过，跳过 50 项 Windows 用例。同一镜像跑全部 344 个文件，37 个因缺 Windows 组件失败，在未改动的 `8bd7880` 上同样这 37 个失败，各文件失败数一致
- 待验证：Windows 上的 `test_child_session_runtime`
- 等待的实机反馈：关闭助手，把该项改为 `false`，用 `--child-session` 打开并在「Child Session」页点「Start」，连接后不应打开启动器；再重开一次核对文件里仍为 `false`
