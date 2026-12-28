# 任务说明

- 需求方：维护者（#97 方向；#176 评论同意按 A–G 拆分）
- 任务卡：Part of #97；拆分自 #176（原 #109，作者 xuan06zyx）的切片 E
- 目标：子会话任务开始前从标题画面进入游戏；唤醒和确认各最多点一次，连续两张新画面确认大世界或主菜单后才开始任务
- 分支：`feat/split-e-title-entry`，叠在切片 C `feat/split-c-capture-switch` 上
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`src/child_title.py`、`src/child_session_runtime.py`（标题识别、点击登记接口、记录字段）、对应测试、`docs/child-session.md`
- 约束与不做的事：
  - 本机 `-t` 启动（`launcher.enter_game`）行为不变，仍为 120 秒
  - 不含游戏启动、慢加载时等待标题出现、自动进入和前台恢复（切片 F）
- 验收标准：任何先后顺序下，同一游戏进程的唤醒和确认各最多一次；弹窗和相似画面不点击；缺失、过期画面不计入确认；等待有上限，可随时取消并说明原因；全量测试 0 失败
- 所需证据等级：合成测试；实机待维护者或授权测试者补
- 相关笔记：`docs/child-session.md`「标题进入」
- 交付物：代码、测试、本目录 TASK/HANDOFF
