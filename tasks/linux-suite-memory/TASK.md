# 任务说明

- 需求方：yyan160（本机内存耗尽后提出，无任务卡）
- 目标：避免其他开发者在 WSL/Linux 跑离线测试时耗尽内存，并共享可复用的测试环境
- 分支：test/linux-suite-memory
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`tools/linux_tests/`、`tests/test_vine_redeal.py`、`tests/test_vine_long_animation.py`、`tests/test_linux_suite.py`、`.gitattributes`、CONTRIBUTING.md、docs/linux-feasibility.md
- 约束与不做的事：不改 `src/`、Windows CI 和发布流程；不改用例断言；Docker 为可选方式，原虚拟环境用法保留
- 验收标准：
  1. 两个红藤测试文件的内存峰值降到 2GB 以下，用例数和断言不变
  2. 测试总内存有上限，同时启动多次时排队
  3. 用例失败、被结束、提前退出或没有执行时都返回失败
- 所需证据等级：离线合成测试
