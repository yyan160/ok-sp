# 交接

- 下一步：开 PR 等待审查；需要授权的 Windows 实机按下方清单确认
- 记录时间：2026-12-24
- 分支与核对过的提交：`feat/split-c-capture-switch`，已合并 origin/main 35e8139；代码来源 #176 da6e89b
- 一行状态：离线完成，未做实机验证
- 来源：第一个提交取自 xuan06zyx 的代码，第二个提交是本方修复
- 与 #176 的差别：
  - 未带入：默认显示 ChildSession（G）、标题唤醒与回执（E）、自动进入和前台恢复（F）、`_child_game_path_notice`（路径配错在本切片仍直接终止启动，提示用不到，留给 G）、
    `CHILD_SESSION_CAPTURE_CONFIG`、`GAME_TITLE_PATTERN`（main 的 `GAME_TITLE_RE` 已够用）、启动器枚举窗口的 `return True`（未确认是缺陷，留给 F）
  - 切换改为逐个执行并以序号判断是否生效，替换原来的合并与重排逻辑。新用例在第一个提交上有 8 项失败：
    切走时不松键、不等在途点击、任务中刷新会中断驱动、并发刷新丢弃刚连上的窗口、宿主没有游戏被当成切换失败且「开始」被拒、
    失败时不松键也不提示、启动中和排队中仍可切换
- 独立审查后修复（用例均先在修复前失败）：
  - 切走时 agent 没应答，未松开的键随适配器丢失，切回后一直被当成人工按键。现在记录跟到下一个适配器（切走途中又选回时沿用的旧适配器也一样），沿用 B 的身份规则，并提示
  - 新适配器建好后出错，空记录会覆盖「标题已点击」；点击等应答时断开，稍后写入的记录会丢。现在各适配器共用一份记录，不再复制
  - 任务中刷新失败会让 OK 的 sleep 一直等待。现在提示原因并结束任务和排队任务
  - 切换排队期间旧的宿主驱动仍可发送；任务已取出但未设为 `current_task` 的瞬间仍可切换（改查公开的 `task.enabled`）
- 与主线常驻任务（#162 模糊保持、#204/#205 实时辅助）合并后的修复：
  - `current_task` 几乎总是常驻任务，不能当作「忙」。普通任务看 `onetime_tasks`；常驻任务看是否持有窗口租约（`default_lease_manager().held`）
  - 切换失败后 `interaction` 是 `_Disconnected` 而不是 None；它和失效的驱动对常驻任务抛 OK 的停止异常（`refused`），只结束这一次，不会把开关存成关闭
  - 自动和手动启动游戏的 `launch`、`launcher_start` 在发送前都核对切换已生效
- 主线已有、不在本切片处理：模糊保持常驻后，`StartController._do_start` 认为另有任务在运行，第二次点「开始」不再刷新、启动游戏；`windows._task_running` 恒为真，WGC 不再自动重连
- 状态与可发送方（`_install_switch_guards`）：
  - 宿主一侧由 `src.config.host_input_ready` 判断，规则相同；默认启动总是可用
  - `seq == applied` 且未失败：只有当前截图对应的一方；`seq != applied`（排队或执行中）：都不能；`_ok_switch_failed`：都不能
  - 松开（`key_up`/`mouse_up`）始终放行；驱动创建后只要切换过就失效，切回来也不恢复
- 跑过的检查与结果（Linux，限内存 Docker）：
  - 全量 ok：150 个文件 2864 项，跳过 130；plain：2858 项，跳过 411。失败文件均来自主线，在主线上同样失败，因为 Linux 缺少 pywin32 等模块：`test_assist_task`、`test_hotel_flow`，plain 另有 `test_screen_read_privacy`
  - 相关模块同一进程运行：1620 项，跳过 113，失败 0
  - 只在 Windows 运行的用例用 win32 替身试跑：剩余 4 项失败与 main 完全相同，都因为 Linux 缺少对应 API
  - 首轮 22 项、审查修复后 11 项、复审修复后 2 项、标题记录 6 项、常驻任务 10 项定向变异全部被捕获
- 给后续切片：
  - E：阻止重复点击的字段加进 `TITLE_RECORD` 即成为各适配器共用的记录，照常按属性读写；允许放行的字段（如 `_ok_title_entered_pid`）不要放进去，它由切换保护核对 agent 后传递
  - F：启动命令沿用 `start_game_via_launcher` 里的 `stopped()`；自动进入期间要在 `_ok_switch_busy` 返回原因；页面对象在 `dm._ok_child_tab`；启动前先判断 `child_selected(dm)`；驱动只经 `adapter._new` 创建
  - G：默认入口加上 `child_session` 配置后，`create_app` 不能再无条件调用 `activate_initial_capture`；路径配错改为使用时提示
- 待验证（实机）：WGC → ChildSession → WGC → ChildSession 每次切换后各跑一个短任务；任务中切换的提示和选项恢复；
  宿主没有游戏时切到 WGC 再点「开始」；切换后没有键保持按下；标题不重复点击
- 已知限制：
  - agent 卡住时松键会失败，切换可能需要一分钟左右；记录保留到切回后再松开，agent 或会话更换时按 B 的规则处理
  - 在 agent 内停顿超过 15 秒的输入可能在切换后才落到子会话（单独的桌面，不与宿主输入混合）
  - 刷新期间恰好切换时，宿主会先连接，旧驱动随后松键；这段时间两边都不能发送
  - `task.enable()` 先标为启用再调用 interaction；切换失败后直接调用会报错并留下启用状态，此后算忙。界面的开始都走 `StartController`，不经过它
  - `-t` 命令行入口仍会导入 `child_session_runtime` 中的标题识别函数（main 相同），不安装子会话
  - `--child-session` 下使用 WGC 时没有 OK 原生的画面比例检查（与 main 的子会话配置相同），由启动流程和 `LiveInput` 的尺寸检查负责
