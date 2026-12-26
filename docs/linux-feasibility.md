# Linux 支持可行性（#50，跟进 #1）

结论：ok-sp 的识别与编排逻辑已能在 Linux/WSL 离线测试，OCR 也能在 Linux 跑。窗口绑定、截图、输入守卫、紧急停止和打包都只有 Windows 实现，ok-script 3.0.26 也没有 Linux 截图和窗口后端。游戏能否在 Linux 上运行、是否允许，目前**未知**。离线测试通过不代表 Linux 版可用；本报告不提供 Linux 安装包，也不改 Windows 默认运行路径。

核查基线：main `0bd9822`，ok-script 3.0.26（wheel 哈希与 requirements.txt 一致），2026-12-20。

## 证据等级

- **已验证（WSL）**：WSL2（Ubuntu 26.04，内核 6.18）上实际运行，命令和结果见下文。只覆盖离线逻辑、合成图片，不含游戏画面、窗口或输入。
- **代码核查**：只读 ok-sp 和 ok-script 源码得出，未运行。
- **未知**：仓库和资料中没有可核对的证据，需要官方说明或实测。
- 没有 Linux 原生桌面（X11/Wayland）实测，也没有 Windows 实机结果。Windows 用例由 CI `pr-tests.yml`（windows-2022）和维护者复跑。

## 分项结论

| 能力 | ok-sp 使用（文件:符号） | Linux 状态 | 证据 | 阻塞原因 |
| --- | --- | --- | --- | --- |
| 识别：模板与画面判定 | `src/daily_flow/template_match.py`、`frame_gate.py`、`src/resolution.py`、各 `modules/*` 识别函数（NumPy + OpenCV） | 已验证（WSL，离线） | 全量单测通过（见下文）；`test_platform_imports` 确认这些模块屏蔽 Windows/OK/Qt 后可导入 | 发布用 `ok-opencv-minimal==5.1.0.95` 无 Linux wheel，测试改用同版本 `opencv-python-headless`，两者构建差异未核对 |
| 识别：OCR | `src/daily_flow/ocr.py:read_region_words` → OK `task.ocr`；`src/config.py:build_config` 配置 `onnxocr` + `use_openvino` | 已验证（WSL，合成图） | 按 `ok/task/TaskExecutor.py` 的参数构造 `ONNXPaddleOcr(use_angle_cls=False, use_npu=True, use_openvino=True)`，识别合成图「开始游戏 1920」，置信度 0.968；openvino 设备为 CPU | 未用真实游戏截图在 Linux 对比 Windows 结果 |
| 界面（Qt） | `main.py:create_app` → `ok.OK`；`src/offline.py`、`src/preview.py`、`src/overview.py` | 阻塞 | `ok-pyside-minimal 6.12.0.post2` 有 manylinux_2_34 wheel，离屏 `QApplication` 可创建；但 `import ok.ui.qt.MainWindow` 失败：`ok/ui/qt/shell/run_bar.py` 顶层 `from ctypes import windll`（Start/Stop 全局热键用 `RegisterHotKey`）。`src.preview` 同样失败 | 上游主窗口顶层依赖 Win32，需 ok-script 适配 |
| 游戏运行 | `src/config.py:GAME_EXE='SilverPalaceClient-Win64-Shipping.exe'`、`GAME_CLASS='UnrealWindow'`；`docs/child-session.md` 记录启动器下发短时 `-Key`、显示「设备校验中」 | 未知 | 仓库资料只见 Windows 客户端；`docs/daily.md` 记二测「仅 Windows」；`docs/auto-estate.md` 引用国际服公平运营声明，禁止第三方工具自动操作或模拟输入 | 无官方 Linux 客户端证据；Wine/Proton 下客户端、启动器和设备校验/反作弊能否运行、是否允许，均未知 |
| 窗口绑定 | `src/windows.py:connect_game`、`image_path`；`src/config.py:game_window`；`src/estate_live.py:Window.identify`、`integrity`、`bind`、`refresh_binding` | 阻塞 | `src.windows`、`src.estate_live` 顶层导入 pywin32/psutil；ok-script 在非 Windows 上用 `ok/util/window.py:_NoNativeWindows`，`find_all_visible_windows()` 返回空 | 身份校验依赖 hwnd、窗口类、进程路径和令牌完整性级别（`win32security`），Linux 无对应后端，Wine 下语义也不同 |
| 截图 | `build_config` 的 `['WGC', 'BitBlt_RenderFull', 'BitBlt']`；`connect_game` 固定 WGC；`LiveInput` 要求 `WindowsGraphicsCaptureMethod`；`src/wgc_compat.py` | 阻塞 | ok-script 3.0.26 的 `device/capture_methods/` 只有 WGC、BitBlt、桌面复制、浏览器、ADB、Nemu、子会话和调试用 `image`；`windows_graphics`、`bitblt_utils`、`hwnd_window`、`browser` 导入即失败（缺 win32） | 没有 X11/Wayland/PipeWire 截图实现 |
| 输入与守卫 | `src/estate_live.py:LiveInput`（继承 OK `PynputInteraction`，另用 `win32api.mouse_event`、`WindowFromPoint`、`ClientToScreen`、`GetForegroundWindow`、`SetForegroundWindow`）；`src/estate_input.py`；`src/estate_local.py`（PostMessage）；`modules/combat.py` 的 `GetAsyncKeyState` | 阻塞（守卫）/ 未验证（pynput） | Linux 上 `ok.device.interaction_methods.pynput` 可导入；pynput 需 `evdev`（只有源码包）和 `python-xlib`；未向任何窗口发送输入 | 前台、遮挡、落点和人工按键检查全是 Win32 调用；Wayland 限制模拟输入，X11 行为未测 |
| 紧急停止（F10） | `estate_live.py:window_ready`、`LiveInput._check_binding` 轮询 `GetAsyncKeyState(0x79)`；`child_session_runtime.py:_f10_pressed`；OK 的 Start/Stop 热键（`RegisterHotKey`） | 阻塞 | 代码核查 | Linux 需另做全局按键检测（X11 或 evdev，后者需 input 组权限）；在等效停止验证前不得允许输入 |
| 打包与发布 | `requirements.txt`（注明 CPython 3.12 / Windows x64，`--require-hashes`）；`pyappify.yml`（profile `Windows`、`uac`/`admin`、更新源 `os: win`）；`.github/workflows/pr-tests.yml`、`release.yml`（windows-2022）；`tools/build_portable.py`（非 win32 直接退出）；`main.py` 启动失败用 `ctypes.windll` 弹窗 | 阻塞 | 见下文「requirements.txt 在 Linux 上的结果」 | 锁文件只含 win_amd64 哈希；pywin32 无 Linux 版；发布链全部 Windows |

### 哪些 ok-script 模块导入即依赖 Windows

在 Linux 装好 ok-script 3.0.26（见下文 venv-ok）后逐个导入：

- 可导入：`ok`（懒加载）、`ok.util.window`、`ok.util.GlobalConfig`、`ok.task.task`、`ok.task.TaskExecutor`、`ok.feature.FeatureSet`、`ok.device.DeviceManager`、`ok.device.interaction_methods.pynput`、`ok.ui.qt.kit`、`ok.ocr`。
- 导入失败：`ok.util.win32_window`（win32api）、`ok.device.capture_methods.windows_graphics`、`browser`、`bitblt_utils`、`hwnd_window`、`desktop_duplication`、`update`（win32gui/win32con/win32api）、`ok.device.interaction_methods.post_message`、`genshin`（win32api）、`pydirect`（pydirectinput）、`ok.child_session.win_api`、`host`（winreg）、`ok.ui.qt.MainWindow`（`ctypes.windll`，经 `shell/run_bar.py`）。
- 上游 `ok/util/os_support.py` 写明平台相关代码不应在核心顶层导入，并预留 Linux 后端，但 3.0.26 尚无 Linux 截图、窗口和热键实现。

### ok-sp 模块的平台边界

在只装 NumPy、OpenCV 的环境中，`main` 与 src 下 103 个模块可导入，24 个失败（缺 `ok`、pywin32、psutil 或 PySide6）。装上 ok-script 后只剩 6 个：`src.windows`、`src.estate_live`、`src.estate_input`、`src.estate_local`、`src.tasks.AutoEstateTask`（pywin32/psutil），`src.preview`（`ctypes.windll`）。`tests/test_platform_imports.py` 固定这一边界：屏蔽 Windows 库、OK 和 Qt 后，除 `NEEDS_PLATFORM` 列出的模块外都须能导入。

## 可复跑环境与结果（WSL 离线）

环境：WSL2，Ubuntu 26.04.1，CPython 3.12.16（x86_64）。

```bash
# A. 最小离线环境（与 CONTRIBUTING.md 一致）
python3.12 -m venv .venv-wsl
.venv-wsl/bin/pip install numpy opencv-python-headless   # 本次为 numpy 2.5.5、opencv-python-headless 5.1.0.95
.venv-wsl/bin/python -m unittest discover -s tests -v
.venv-wsl/bin/python -S -m unittest tests.test_resolution tests.test_daily_plan -v   # 与 CI 第一步相同

# B. 加装 ok-script（Linux 无对应锁文件，只按 requirements.txt 的版本约束，不校验哈希）
grep -E '^[a-zA-Z]' requirements.txt | awk '{print $1}' | sed 's/\[.*\]//' \
  | grep -vE '^(pywin32|ok-opencv-minimal)=' > constraints-linux.txt
python3.12 -m venv .venv-ok
.venv-ok/bin/pip install --prefer-binary -c constraints-linux.txt 'ok-script[default,ocr,qt]==3.0.26' \
  opencv-python-headless==5.1.0.95 openvino-minimal==2026.5.1
QT_QPA_PLATFORM=offscreen .venv-ok/bin/python -m unittest discover -s tests -v
```

| 环境 | 结果 |
| --- | --- |
| A 全量 `discover` | Ran 817，OK，skipped 69，失败 0，错误 0 |
| A `python -S` 核心逻辑 | Ran 15，OK，skipped 2（缺 OpenCV 的用例） |
| B 全量 `discover` | Ran 817，OK，skipped 68（`test_estate` 的 OK 识别用例改为执行） |
| Windows x64 | 本卡未跑；以 CI 和维护者复跑为准 |

环境 A 的 69 个跳过按原因分组：

| 原因 | 数量 | 用例 | 是否 Win32 专属 |
| --- | --- | --- | --- |
| `Windows child-session runtime` | 44 | `test_child_session_runtime` | 是：子会话、RDP、F10 都走 Win32 |
| `需要 Windows OK 运行库` | 18 | `test_training_scroll` 11、`test_windows_reconnect` 7 | 是：导入 `src.estate_live` |
| `需要 Windows：src.windows 与 src.estate_live …` | 1 | `test_windows_startup_binding` | 是 |
| `需要 Windows：src.estate_input …` | 1 | `test_architecture_interfaces` 中 1 条 | 是 |
| `需要本机 OK 识别环境：ok` | 1 | `test_estate` | 否：装 ok-script 后在 Linux 通过 |
| 本地资料或可选环境 | 4 | `test_vine_upstream` 2（公开截图不分发）、`test_vine_win_summary_fix` 1（需 `OKSP_VINE_WIN_SUMMARY_FRAME`）、`test_signin_fixed_image` 1（可选 Tesseract 字体样例） | 否：与平台无关 |

### requirements.txt 在 Linux 上的结果

`pip install --only-binary=:all: --require-hashes -r requirements.txt` 在第一个平台相关包（cffi）停下：`THESE PACKAGES DO NOT MATCH THE HASHES`。逐个包 `pip download --no-deps` 的结果（56 个包）：

- 39 个哈希一致（纯 Python wheel，含 ok-script、pyappify、onnxocr-ppocrv6、pynput）。其中 comtypes、pycaw、pydirectinput、mouse、ok-d3dshot 能下载但只在 Windows 有用（ok-script 元数据已对 pywin32、pydirectinput、pycaw、mouse、ok-d3dshot 标注 `sys_platform == "win32"`）。
- 15 个哈希不一致，PyPI 有 Linux wheel 但锁文件只记 win_amd64 哈希：cffi、charset-normalizer、cryptography、dulwich、numpy、ok-pyside-minimal、opencc、openvino-minimal、pillow、psutil、pyclipper、pydantic-core、rpds-py、shapely、shiboken6。
- 2 个没有 Linux 发行包：`pywin32==311`、`ok-opencv-minimal==5.1.0.95`（`Could not find a version that satisfies the requirement`）。
- pynput 在 Linux 额外依赖 `evdev`（只有源码包，`--only-binary=:all:` 下失败；放开后本机编译成功）和 `python-xlib`。

### 用 Docker 限内存运行

`tools/linux_tests/run.sh` 把 A、B 两套环境装进一个镜像，在容器里并行跑测试：

```bash
tools/linux_tests/run.sh                                  # 两套环境跑全部测试
tools/linux_tests/run.sh plain tests.test_vine_redeal     # 只跑一套环境的指定文件
OKSP_TEST_MEMORY=6g OKSP_TEST_JOBS=2 tools/linux_tests/run.sh
```

- **内存**：容器总上限默认取 Docker 可用内存的一半，最多 12GB，不用 swap，可用 `OKSP_TEST_MEMORY` 指定。超限时只结束容器里的测试，不会拖垮 WSL 或整机。
- **排队**：同一用户同时启动多次时，任何时候只有一个容器在跑。
- **隔离**：不联网；仓库 `.git` 只读，只有当前目录树可写。可在任一 git worktree 内运行。
- **镜像**：首次使用时联网构建，约 2GB；`requirements.txt` 或 Dockerfile 变化后自动重建。旧镜像可用 `docker images ok-sp-linux-tests` 查看后手动删除。
- 每个测试文件用独立进程，发现不了文件之间的顺序影响，这类问题以 CI 的 `discover` 为准。跳过原因和支持范围与上面的虚拟环境相同，仍只算离线合成测试。

## 游戏可运行性需要的证据

全部为**未知**，需维护者或官方确认，不能用离线测试代替：

1. 运营方是否提供国服 Linux 客户端，或明确支持/禁止 Wine、Proton 运行。
2. Wine/Proton 下官方启动器、`-Key` 启动、设备校验和反作弊组件能否正常运行，是否会导致封禁。只记录运行结果，不做任何绕过。
3. 国服对第三方纯视觉工具的授权口径（国际服声明见 `docs/auto-estate.md`）。
4. 若前三项都允许，再提供 Linux 实机证据：游戏窗口在 X11/XWayland 下的类名、标题、进程路径，截图帧与 Windows 同场景的模板/OCR 对照，以及 F10 停止的录像。

## 最小验证方案

不改 Windows 默认路径，不发送任何输入，按顺序进行，任何一步结论为否即停：

1. **官方确认**（维护者）：上面第 1–3 项。没有肯定答复就不推进 Linux 实机。
2. **离线持续**（已具备）：每个 PR 在 WSL 跑环境 A；`test_platform_imports` 防止纯逻辑模块新增顶层 Windows 依赖。
3. **Linux 只读截图样例**（获准后）：在 Linux 桌面用系统截图工具手动保存游戏帧，离线跑现有识别和 OCR，与 Windows 同场景结果对比。不连接、不绑定、不输入。
4. **只读窗口与截图后端原型**：通过 ok-script 上游的 `os_support` 接口实现 Linux 窗口枚举和截图，只读诊断，不创建输入实例。
5. **紧急停止与守卫**：先实现并录像验证 Linux 的 F10、失焦、遮挡、人工按键检测，全部通过前不允许任何输入。
6. 以上全部有实机证据后，才考虑输入和打包。

## 下一步任务（每项可单独验证）

1. 维护者向官方或社区确认国服 Linux/Wine/Proton 支持和第三方工具授权（Issue #1 记录结论）。验收：有可引用的官方答复，或明确「暂不支持」。
2. 向 ok-script 上游反馈：`ok/ui/qt/shell/run_bar.py` 顶层 `windll` 导致 Linux 无法导入主窗口，建议按 `os_support.IS_WINDOWS` 延迟导入。验收：上游 Issue 链接；ok-sp 不本地补丁。
3. 将 `src/windows.py`、`src/estate_live.py` 顶层的 pywin32/psutil 导入收进 Windows 分支（公共接口变动，需先开卡）。验收：Windows 用例与 CI 不变，`NEEDS_PLATFORM` 缩小。
4. 新增 Linux CI 离线任务（ubuntu，环境 A），与 Windows 任务并行。验收：同一 PR 两边都绿，跳过数与本报告一致。
5. 收集获准的 Linux 游戏截图（依赖 1），离线对比识别结果。验收：同场景 Windows/Linux 识别结果对照表。
6. Linux 只读窗口/截图原型（依赖 1、2、5）。验收：只读诊断能找到唯一游戏窗口并输出帧，无输入实例。
7. Linux F10 与输入守卫（依赖 6）。验收：录像证明 F10、失焦、遮挡、人工按键均停止。
8. 打包：Linux 锁文件（分平台哈希）和发布流程（依赖 7）。验收：Linux 锁文件 `--require-hashes` 安装通过；Windows 发布产物不变。
