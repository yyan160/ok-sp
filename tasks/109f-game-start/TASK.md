# 任务说明

- 需求方：维护者（#97 方向；#176 评论同意按 A–G 拆分）
- 任务卡：Part of #97；拆分自 #176（原 #109，作者 xuan06zyx）的切片 F
- 目标：在子会话里启动游戏、等待慢加载并自动进入；启动命令和标题点击都不重复
- 分支：`feat/split-f-game-start`
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`src/child_start.py`、`src/child_session_runtime.py`（启动部分）、`src/child_title.py`（刚启动的进程）、`src/child_session_agent.py`（只读的进程运行时间）、对应测试、`docs/child-session.md`
- 约束与不做的事：
  - 本机启动不变，不改 `src/game_start.py`、`src/windows.py`
  - 默认仍为 WGC；默认显示 ChildSession 属于切片 G
- 验收标准：一次启动请求中每条命令最多一次，应答丢失也算；加载页不放行任务；等待有上限、可随时停止；已在游戏中的任务不变慢；全量测试没有新失败
- 所需证据等级：合成测试；实机待维护者或授权测试者补
- 相关笔记：`docs/child-session.md`「启动游戏」
- 交付物：代码、测试、本目录 TASK/HANDOFF
