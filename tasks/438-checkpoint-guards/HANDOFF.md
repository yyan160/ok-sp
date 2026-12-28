# #438 交接

- 基线 `b8728cf`。合成六项计划中，旧地产或损坏邮件记录原先仍允许另外五项。全局记录与未知类型现在阻止整轮，视图保留具体待核归属，不再显示可执行候选。分项锁继续复用 `affects`。
- 原版将 `SKIPPED_PENDING` 当作失败并带入完整说明。现在按待核处理，新报告不复制模块原文。显示标题、停止原因和旧版说明先用 `safe_note` 脱敏再限制长度。未改摘要、授权、计数或预算。
- Windows Python 3.12，初始七个回归用例中六个检出基线问题。修复后覆盖断点、离屏预览、账本、任务、脱敏和架构等 19 个模块共 417 项，416 项通过，1 项因需要非 root POSIX 权限跳过。`python -S -m unittest tests.test_checkpoint_guards tests.test_daily_checkpoint tests.test_architecture` 19 项通过。
- 仅使用临时账本、合成标识和离线测试，未读写真实待核记录或产生游戏输入。
