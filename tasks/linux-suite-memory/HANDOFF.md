# 交接

- 记录时间：2026-12-22
- 分支与核对过的提交：test/linux-suite-memory，基于 origin/main 9bde7f3
- 一行状态：完成，独立审查和 Codex 意见已处理，等维护者审查
- 原因：`Mock(side_effect=f)` 会保留每次调用的参数，红藤用例把整帧画面（约 6MB）传给它，循环数百次后占用数 GB
- 实测（plain 环境，单个文件的内存峰值）：
  - test_vine_redeal：6854MB → 1473MB
  - test_vine_long_animation：5864MB → 531MB
  - test_launcher 约 2600MB：用例要断言收到的画面，未改；与其他大文件一样逐个执行
- 已核实结论：
  - 上限 4GB 时，修复前的 test_vine_redeal 被结束，返回失败并提示内存超限
  - 不存在的模块、没有用例的文件、`sys.exit(0)` 和 `os._exit(0)` 都返回失败
- 两套环境依次执行：部分用例在 tests/ 下建固定名称的临时目录，同一文件不能在两套环境里同时跑
- 已知限制：
  - 每个文件独立进程，发现不了文件之间的顺序影响，以 CI 的 `discover` 为准
  - 基础镜像 `python:3.12-slim` 和系统包未锁定版本
  - 只在 WSL2 + Docker Desktop 验证；macOS 缺 `flock`、`sha256sum`，不支持
