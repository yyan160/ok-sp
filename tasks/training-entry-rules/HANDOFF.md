# 历练入场交接

- 导航原先经 `training_run` 导入战斗和领奖模块。现在从 `training_vision` 取画面定义，从 `training_entry` 取入场检查。原执行入口保留所有旧名称。
- 旧导入、真实授权值与伪真值、未知倍率、超时异常由 `test_training_entry` 核对。冷启动依赖由 `test_training_vision_boundary` 核对。
- 共享预算继续由执行层处理。后续迁移 #353 的消耗计划时，倍率与授权需同时覆盖导航和执行，避免额外维护一份规则。
- 只含离线验证，未改变或实测游戏内消费。
