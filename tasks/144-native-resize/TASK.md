# 任务说明

- 需求方：维护者（任务卡 #144，本文按卡面和评论转录）
- 分支：feat/native-resize-144；执行者（负责 HANDOFF.md）：yyan160
- 目标：指定 `--resize` 或开启自动调窗时，小窗口先调到受支持的尺寸再开始任务；减少重复的尺寸逻辑
- 文件边界：src/config.py、src/windows.py、src/resolution.py、src/daily_flow/frame_gate.py、src/estate_live.py 的坐标映射，及启动绑定、分辨率、坐标测试。实际未改 config.py 和 frame_gate.py，新增 src/startup_resize.py
- 约束：不改 site-packages、识别策略和子会话；不调整未核实的窗口；ok-nte 只作参考，不复制代码；未验证布局不开放输入
- 首个交付：复现三种情况 → 修复顺序 → 核对原生接口 → 只在等价时合并坐标代码
- 证据等级：合成坐标与窗口替身；真实窗口调节和系统缩放由维护者实测

## 原生接口核对（ok-script 3.0.26，路径相对 `ok/`）

| 接口 | 实际行为 | 决定 |
| --- | --- | --- |
| `StartController.resize_to_requested_size()` core/start_controller.py:486 | 读 `og.ok.args['resize']`。无请求返回 None；尺寸已一致返回 True；否则先 `enforce_size` 再 `try_resize_to(force=True)`。失败只弹提示并返回 False，不抛出，不核对画面 | 使用。只在核实窗口后调用，至多两次，结果由项目重新核对 |
| `HwndWindow.try_resize_to(sizes, force)` device/capture_methods/hwnd_window.py:203 | 参数是客户区，内部加边框后设置外框；取第一个连边框放得进主屏幕的尺寸。自动调窗关闭且非 force 返回 False，放不下或外框不符返回 None。会先补标题栏、把窗口移到主屏幕中央，不核对句柄身份 | 使用（自动调窗） |
| `HwndWindow.enforce_size` / `check_enforced_size` hwnd_window.py:236、256 | 只登记尺寸，由窗口线程每 0.2 秒检查。须有上次调窗后新取到的帧，且帧和客户区都不对、持续 1 秒、过了间隔（2 秒起，每次加倍，最长 60 秒）才调回；没有人取帧就不动作。不核实窗口身份，换窗后仍有效，没有取消接口 | 允许开始任务时才开启，之后保留原行为；每次开始前和每次调窗后由 `release_enforced_size` 清空。启动阶段游戏改回尺寸时不靠它，由启动流程核实身份后再调一次 |
| `resize_window` util/win32_window.py:206 | SetWindowPos 外框，最多等 5 秒再等 0.5 秒；不看客户区 | 经上面的接口间接使用 |
| `supported_resolution` 配置 device/DeviceManager.py:76、start_controller.py:513 | `ratio`、`min_size`、`resize_to`、`force_ratio`。`ratio` 还影响 task/task.py:341 的相对坐标，偏差大于 0.01 才修正 | 使用前两项和 `force_ratio`，不写 `resize_to`。只在 `configure` 中为宿主窗口设置，子会话不带 |
| `check_resolution(frame)` start_controller.py:511 | 由 `check_device_error`（:599）在取到一帧后调用。有 `resize_to` 时会自行调窗，调完不再核对帧就放行；自动调窗关闭时只提示并放行；`force_ratio` 时才返回错误文字 | 只作补充，不能代替项目检查 |
| `check_frame_and_resolution(ratio, min_size, time_out=8, frame)` task/TaskExecutor.py:294 | 返回 `(是否支持, 'WxH')`。比例相对偏差 1%，有下限没有上限；缺少配置时返回 `(True, '0x0')`；比例不符会保存一张截图 | 经 `check_resolution` 间接使用 |
| DPI：`SetProcessDpiAwareness(2)` `ok/__init__.py`:816，`get_window_bounds` win32_window.py:84 | 客户区和外框都是物理像素；显示缩放只用于界面，不参与换算 | 不另作缩放 |
| 相对坐标 `click_relative` task/task.py:382、`box_of_screen` :324、`relative_box` feature/Box.py:406 | 点击向下取整，区域四舍五入，基于原始截图尺寸 | 不替换，见下 |

容差：原生 1%、无上限；项目 0.5%（整数判定）、1280×720 至 3840×2160；`Window.identify` 绑定时约 0.84%。以项目规则为准。0.5% 至 1% 之间（如 1610×900）原生放行，项目拒绝。

坐标：识别在 1920×1080 画面上进行，点击时换算一次客户区像素，再由 OK 加窗口原点。原生 `click_relative` 与现有四舍五入有 1 像素差（1920 个横坐标中 1280 宽 640 个、1366 宽 959 个，1920 宽也有 22 个浮点误差），且不检查越界和布局，因此保留项目换算；只合并了 `click_client` 与 `client_point` 中相同的公式。
