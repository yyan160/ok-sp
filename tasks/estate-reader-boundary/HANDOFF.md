# 地产识别交接

- `src/estate_reader.py` 的 `read_estate` 接收调用方原有的任务、画面和阈值，继续调用 `inspect`。任务入口保留同名导入。日常模块在读画面时才加载 OK 依赖。
- `tests/test_architecture.py` 已移除地产两处历史例外。检查也覆盖地产识别器自身，防止入口依赖转移到下层。
- Windows Python 3.12.10 定向离线回归 388 项，387 项通过，1 项跳过（只读目录权限测试要求非 root 的 POSIX 环境）。另以 `python -S -m unittest tests.test_architecture -v` 核对，4 项全部通过。
- 未操作游戏、领取收益或验证实机到账。
