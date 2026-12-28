# 架构边界

谁有足够的画面证据做判断？换一个玩法，这段逻辑还成立吗？例如「见到选门提示就交还控制」由旅馆判断。结束战斗时松开按键是所有入口的共同责任。

[代码位置索引](../context/architecture.md)记录现有入口。本页说明变更时怎样分工。[开发规范](../AGENTS.md)中的输入、消费和核验要求始终适用。

## 改动放在哪里

| 改动 | 负责位置 | 交接方式 |
| --- | --- | --- |
| 任务显示、勾选和排序 | [任务界面](../src/look/desk.py)、各功能页 | 编辑已有配置，展示进度，通过任务入口启动。页面不直接发游戏按键，也不因勾选任务授予消费权限。 |
| 任务注册和启动 | [任务登记表](../src/task_registry.py)、[启动程序](../main.py)、[任务类](../src/tasks/) | 复用现有登记来源。保留类名、旧编号和下线项的拒绝行为。原版、新版、命令行、诊断与子会话分别核对。 |
| 多项任务的先后和结果 | [编排器](../src/daily_flow/orchestrator.py)、[追加任务](../src/daily_flow/extras.py) | 按已有开关调度，接收状态与证据。单独运行和日常接力共用玩法入口，不在队列里再写一份领奖流程。 |
| 进场、识别目标、过门、结算 | [玩法模块](../src/daily_flow/modules/) | 玩法决定何时调用公共能力、何时接回控制。接回后用新画面复核，不把一次按键或页面消失当作完成。 |
| 画面、输入与核验 | [帧检查](../src/daily_flow/frame_gate.py)、[输入网关](../src/daily_flow/actions.py)、[待核记录](../src/daily_flow/journal.py) | 由调用方提供现场信息和核验条件。保留窗口租约、人工接管、F10、异常松键、提交前留记录和结果不明不重试。 |

沿用已验证的入口。遇到旧代码把两个职责写在一起时，先用测试记录改动前的行为，只迁移本次需要的部分。只有两个调用方的输入含义、停止条件和结果语义都一致，才适合直接共用实现。

## 三个接入例子

### 战斗

[旅馆的 RoomPlayer](../src/daily_flow/modules/hotel_fight.py) 识别战后页面，通过 `player` 交给 [run_combat](../src/daily_flow/modules/combat.py)。战斗停止并松键后，旅馆重新检查画面再选卡或走门。新增玩法沿用同一方向，由玩法传入识别器，不在公共循环里导入新玩法或加 `if 任务名`。

改出招时同时检查 [打轴入口](../src/tasks/AxisTask.py) 的 `choose_attack` 和人工接管。用 [跨入口对照](../tests/test_combat_entries.py) 检查已有按键时序，用 [打轴测试](../tests/test_axis_task.py) 检查自定义出招。新增调用点要补对应的交接测试。

### 移动

- **旅馆没有小地图。** [旅馆寻路](../src/daily_flow/modules/hotel_walk.py) 自己维护选门目标、门标丢失后的绕行、过门确认及人工接管。可共享转角校准和松键等基础能力，不依赖探索地图包、路线编辑器或大世界定位。
- [页面动作会话](../src/daily_flow/page_run.py) 共享已绑定窗口的取帧、连续复核、短暂失焦恢复与动作确认；返回大世界不应借用悬赏整套地图导航。
- [目标标记跟随](../src/daily_flow/modules/marker_walk.py) 接收相对镜头的角度和距离。大世界[定位结果](../src/daily_flow/modules/exploration/locate.py)给出地图像素，小地图旋转不一定等于镜头朝向。转换和校准归探索侧。定位失效时先松键，禁止照搬标记暂时被挡住时的侧移。
- 录制和预览不发游戏输入。实机接入前保留[定位隔离](../tests/test_explore_map.py)与[开箱保护](../tests/test_chest_open.py)。试走到达、交互发出、开箱到账分别验收。

### 工坊

[工坊页面](../src/workshop_page.py) 展示目录，[客户端](../src/workshop_cloud.py) 处理请求和校验。扩展作品类型时，必须由可信的类型和版本校验选择处理器。作者填写的分类、标签或文件后缀不能决定是否执行代码。

- 插件保留来源、摘要、清单、安装确认和更新检查。框架私有方法限制在适配处。
- 战斗轴、日常方案和路线只允许校验、预览和用户确认后另存。不得落入插件安装流程、执行脚本、继承授权或自动开跑。旧客户端按列表和分享码查询都应只收到可处理的类型。

## 自动检查与人工复核

运行 `python -S -m unittest tests.test_architecture tests.test_import_cycles tests.test_architecture_entries -v`，核对分层、循环导入和入口冷启动。Windows 第一组在安装依赖前运行这三项检查。

[循环检查](../tests/test_import_cycles.py) 扫描 `main.py` 与 `src`，覆盖函数内导入、相对导入和直接写出模块名的动态导入。发现任何循环都会失败，沿最短路径列出文件、行号和符号。先查哪一层应该拥有共享定义，再调整引用方向。根据配置拼出的模块名和回调仍需入口测试。

[领奖模块检查](../tests/test_reward_imports.py) 单独核对读图与执行的分工，保留旧接口的兼容验证。[分层检查](../tests/test_architecture.py) 另行核对各层职责，即使没有形成循环也会检查越界引用。

- `daily_flow` 不引入任务入口、指定桌面页面或 Qt。测试中列出的公共核心只能引用 `modules` 中登记的公共组件。旅馆模块不得引入探索包。
- 受检页面不得引入列出的游戏输入驱动。总览、断点恢复和日常方案对话框属于界面层；日志叠层与设置表单也按展示侧处理。工坊数据与传输模块、独立任务登记表不得引用页面、Qt、输入驱动或任务类。公共战斗入口不得恢复 `hotel` 模式开关。
- 城市地产、地产协助和只读任务共用 [地产识别](../src/estate_reader.py) 的 `read_estate`。流程只在需要读画面时加载 OK 模板。流程和识别模块都不得反向导入任务入口。历练观察器由历练入口传入，公共战斗不再直接导入它。
- 抽卡的 `page/board/paint/poster` 负责显示；`names/sheets/records/stats` 是数据层；`record_ui` 只读画面；`importer` 对接任务队列和输入，页面只经 `run`/返回类型 `Result` 交接。不要把整个 `src.gacha` 归入界面，也不要把读取画面当成可以发输入。
- 日常方案和设置表单从 [任务登记表](../src/task_registry.py) 共用 `ADVANCED` 设置键。抽卡导入和停止说明从 [抽卡包](../src/gacha/__init__.py) 共用 `PROGRESS` 进度键。原有 `task_settings.ADVANCED`、`gacha.importer.PROGRESS` 仍可用，流程层直接读取数据定义。
- 旅馆流程判断何时等待玩家过门、何时恢复自动操作。任务入口通过 `HotelTask.show_hotel_handoff` 把状态显示在游戏画面上。没有显示回调时仍保留任务进度和停止保护。
- 检查显示文件、行号和静态导入链。遇到未分层的辅助模块会沿依赖继续找，已分层模块按各自规则单独检查。任务登记和平台组装入口不会被当成页面的直接输入。当前没有历史导入豁免。间接导入不等于实际运行时调用，回调、字符串分派仍需要行为测试。
- [冷启动入口检查](../tests/test_architecture_entries.py) 在独立解释器里分别先登记再分派、先分派再登记。具体活动的按需导入由 [activity_dispatch](../tests/test_activity_dispatch.py) 验证；替身的模块缓存/父包清理由 [#421](https://github.com/Xicheng-Z/ok-sp/pull/421) 和 [#439](https://github.com/Xicheng-Z/ok-sp/issues/439) 各自的回归负责，本检查不改测试顺序或放宽断言。两份架构测试均匹配现有 Windows PR 和便携发布测试的 `unittest discover` 分组，不需要改工作流。

改共享接口时，在 [PR 模板](../.github/pull_request_template.md) 说明入口、交接、失败时如何停手、对照测试和未测项。协作方式见[贡献说明](../CONTRIBUTING.md#架构自检)。
