# 任务说明

- 需求方：维护者（任务卡 #211，本文按卡面转录）
- 分支：fix/taptap-launcher-211；执行者（负责 HANDOFF.md）：yyan160
- 目标：游戏未运行时从界面运行一键日常，经 TapTap 或独立版打开官方启动器后，能核实并调用「开始游戏」，等到游戏窗口和有效画面后再交回任务。首次使用、没有保存路径时也要可用
- 文件边界：src/windows.py、src/game_start.py 和启动测试；连续新帧复用 src/startup_resize.py；诊断命令为新增的 src/launcher_check.py
- 约束与不做的事：
  - 不改注册表优先级、国际服（#49）、管家和子会话；不改命令行 `-t` 的启动方式
  - 不凭进程名、按钮文字或固定坐标单独操作；登录、验证码、更新、修复一律不点
  - 一次启动最多调用一次「开始游戏」，结果不明不补点
  - UI Automation 读不到按钮时，模板加 OCR 是第二步，本次不做，只在诊断中显示
- 已有资料与缺口：
  - v0.0.35 实机反馈：TapTap 已拉起启动器，`pc_full_path` 为空，日志没有调用「开始游戏」
  - 子会话有一次独立版实机成功记录：窗口类 `Qt693QWindowOwnDCIcon`，按钮类名 `GameStatusButton`，文字在子元素上（docs/child-session.md、src/child_session_agent.py）
  - 缺 TapTap 渠道启动器的窗口类、按钮类型，以及按钮是否支持 Invoke
- 验收标准：见卡面五条
- 所需证据等级：Windows 离线替身测试 + TapTap 实机启动
- 交付物：修复、测试、只读诊断命令、待维护者实测的步骤
