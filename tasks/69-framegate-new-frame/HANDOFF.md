# 交接

- 记录时间：2026-12-20
- 分支与核对过的提交：fix/framegate-new-frame，基于 main aed4a42（含 #59）
- 一行状态：`FrameGate.accept` 与 `ContentAreaTracker.observe` 改用同一新帧判断，合成测试通过；无实机或录像证据
- 下一步具体动作：维护者审查后合入；Windows 上复跑全量单测（本分支只在 WSL 跑过）
- 阻塞或待维护者决定：
  1. 共用内存也算同一帧（`np.may_share_memory`）。现有后端都不会复用缓冲区，这一条只防将来的缓存或原地更新；不需要可删一行，测试替身改回 `.view()` 也能过
  2. 内容相同的副本无法与独立采集区分：时间前进时按新帧接受。调用方须直接传 `next_frame()` 的返回值（现有调用方都如此）
  3. 时间相同即拒绝（原有行为）。Python 3.12 在 Windows 上 `time.time()` 精度约 15.6 ms，两次快速采集可能拿到同一时间，任务会停止而不会误判。是否放宽待实机日志
- 已做改动：
  - `frame_gate.py`：新增 `_same_capture`、`_stamp_problem`；先核对帧对象（含共用内存），再核对时间；时间须为有限正数、非 bool，NaN/inf 不再接受；被拒的帧不改变已记录的帧、时间和布局（`ContentAreaTracker.reason` 说明文字会更新）；超出 float 范围的整数时间戳按无效处理
  - 新增 `tests/test_frame_gate_new_frame.py`（14 项）
  - `test_daily_flow_estate.py`：原测试断言“同一对象在时间前进后可接受”，改为拒绝
  - `test_hotel_combat_regression.py`、`test_training_combat_nav.py`：替身由 `image.view()` 改为 `image.copy()`，与真实后端每次分配新缓冲区一致
- 已核实结论（ok-script 3.0.26 源码）：
  - `TaskExecutor.next_frame`（TaskExecutor.py:332-370）每次取到帧都 `_last_frame_time = time.time()`，不管是否为同一对象；`executor.frame` 属性（:376-384）返回缓存 `_frame`，不更新时间；初始值为 0（:112）
  - `BaseCaptureMethod.get_frame`（base.py:53-54）对 4 通道帧切片 `[:, :, :3]`，每次都是新的视图对象
  - WGC（windows_graphics.py:36-41、385-390）：每次请求先清空旧帧，等新的 FrameArrived，`cvtColor` 分配新数组
  - BitBlt / BitBlt_RenderFull（bitblt.py:42-57，bitblt_utils.py:88）：每次同步采集，`GetBitmapBits` 返回新 bytes 再 `frombuffer`
  - 子会话（client.py:98-102；本项目 child_session_agent.py 按请求调用 WGC）：每次 RPC 收到新 bytes
  - 结论：ok-sp 配置的后端（WGC、BitBlt_RenderFull、BitBlt、子会话）都不会把同一对象或同一缓冲区返回两次；静止画面得到像素相同的新对象
- 未验证：Desktop Duplication（d3dshot 内部是否返回旧帧，未装、未读源码）、HDR WGC 的实机行为、浏览器 / WebRTC、ADB / nemu（ok-sp 不用）；所有后端均无实机核对
- 跑过的检查与结果：WSL 全量 943 项通过，71 项跳过（Windows 专用）；新测试中 11 项在 origin/main 的 frame_gate.py 上失败
- 等待的实机反馈：无必需项；如有“重复或过期画面”停止的日志，请附时间，用来判断第 3 条

维护者在 PR #71 确认：保留共用内存检查，时间戳继续严格前进（已记入 context/decisions.md「新帧判断」）。
