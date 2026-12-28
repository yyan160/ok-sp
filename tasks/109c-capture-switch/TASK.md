# 任务说明

- 需求方：维护者（#97 方向；#176 评论同意按 A–G 拆分）
- 任务卡：Part of #97；拆分自 #176（原 #109，作者 xuan06zyx）的切片 C
- 目标：`--child-session` 启动后可在同一窗口切换 WGC 与 ChildSession；任何时刻最多一方能发送输入，切换失败后可以重试
- 分支：`feat/split-c-capture-switch`
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`src/child_session_runtime.py`（适配器、切换保护、安装钩子）、`src/child_session_agent.py`（标题核对）、`src/windows.py`、`src/estate_live.py`、`src/config.py`、`main.py`、对应测试、`docs/child-session.md`
- 约束与不做的事：
  - ChildSession 仍只能由 `--child-session` 打开；默认启动不安装、不提供（切片 G）
  - 任务运行中切换：提示并拒绝，选项恢复原值，任务保留原来的驱动（维护者已确认）
  - 不含标题进入的改动（切片 E）和游戏启动、自动进入、前台恢复（切片 F）
- 验收标准：切换失败后没有驱动能发送，刷新后恢复；连续切换只留最后一个驱动；旧驱动的键先松开、之后的调用被拒绝；标题不重复点击；全量测试 0 失败
- 所需证据等级：合成测试；实机待维护者或授权测试者补
- 相关笔记：`docs/child-session.md`「切换截图方式」
- 交付物：代码、测试、本目录 TASK/HANDOFF
