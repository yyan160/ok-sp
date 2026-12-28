# 任务说明

- 需求方：@Xicheng-Z（#176 评审同意按 A–G 拆分）
- 任务卡：#97，拆分自 #176（原 #109，作者 @xuan06zyx）
- 目标：切片 A，统一启动参数。普通启动只走一条流程，任务编号不变。
- 分支：feat/split-a-startup-args
- 文件边界：`main.py`、`tests/test_main_cli_routing.py`、README 和 `docs/child-session.md` 的参数说明
- 约束与不做的事：
  - 普通启动不显示、不加载 ChildSession，默认显示留给切片 G。
  - 除参数冲突、残留参数和无界面弹窗外，`--child-session` 与 main 相同。
  - 不带入 `connect_unified`、`unified_config`、`_use_child_backend`。
- 验收标准：
  - 无参数、`-h`、`--tools`、`-t`、`-e`、`--combat`、`--activities` 的路由与 main 相同，`-t 2`、`-t 5` 仍拒绝。
  - `--no-child-session` 可用且不传给 OK；与 `--child-session` 同时使用时拒绝启动。
  - 提权后的进程保留 `--combat`、`--activities`。
- 所需证据等级：代码已实现、合成测试；启动与提权需实机确认
