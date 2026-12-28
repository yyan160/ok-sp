# 任务说明

- 需求方：维护者（#176 的拆分意见）
- 任务卡：接续 #176，相关 #97、#578、#607、#490、#192
- 目标：后来加的功能在子会话里也能用：自动悬赏转向、重案回顾按 F2、自动重案回顾从标题画面进入、QTE 长按 F
- 分支：`fix/child-session-gaps-176`
- 执行者（负责 HANDOFF.md）：yyan160
- 文件边界：`src/child_session_runtime.py`、`src/child_session_agent.py`、`src/child_title.py`、`src/daily_flow/failure.py`（一条说明）、子会话测试、`docs/child-session.md`
- 约束与不做的事：
  - 复用现有驱动和保护逻辑：窗口身份复核、单次发送、F10、失焦松键；上限与 `LiveInput` 相同
  - 不整体合并 #176，不默认开放 ChildSession，不改本机驱动；测试查出的其他缺口只记录
- 已有资料与缺口：离线替身和真实 agent 代码；没有真实子会话的实机记录
- 验收标准：四处可用；按着键时出事，每个键只松开一次，之后不再输入；共用模块新增驱动调用而子会话没有时测试失败
- 所需证据等级：合成测试；实机待测试者补
- 相关笔记：`docs/child-session.md`、`tasks/109b-child-input/`
- 交付物：代码、测试、本目录 TASK/HANDOFF
