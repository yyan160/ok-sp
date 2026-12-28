# 代码结构

本页是现有入口与代码位置索引。新增功能时先读[架构边界](../docs/architecture.md)，再核对源码。入口或接口改变时同步更新索引。

## 入口

- `main.py` + `src/config.py`：OK（ok-script 3.0.26）应用入口与配置；`--tools` 进入本地工具，`--child-session` 打开可选的 Windows 子会话，可在同一窗口切换 WGC 与 ChildSession。
- `src/child_session_runtime.py`：子会话适配器与驱动；`_install_switch_guards` 包装设备管理器的切换和 `do_start`，决定当前哪一方可以发送输入（状态说明见函数注释，用户说明见 `docs/child-session.md`）。
- `src/start_queue.py`：常驻任务不算「另一个任务正在运行」：决定点「开始」时完整启动还是只排队，以及能否自动重连。它依赖 OK 私有的 `_do_start`，升级 ok-script 时由 `tests/test_start_queue.py` 提醒复核。
- `src/child_start.py`：子会话里的游戏启动与启动后的自动进入；启动器命令只经 `StartRequest.send` 发送。从点「开始」到任务可以运行，F10 只由这里的 `F10Watch` 记录：每个环节先 `hold()`，前一环节再 `release()`，新增环节也要这样接上。`RunHandover` 接着记到任务第一次取得子会话输入驱动，任务结束时一定关闭。
- `src/title_readonly.py` 提供标题与任务起始页的只读判断。本机由 `src/launcher.py` 处理登录，子会话由 `_wrap_prepare_task_for_run` 调用 `src/child_title.py`。两端各自控制输入，调整识别时一起复核。
- `src/windows.py`：自动绑定游戏窗口；只在自动任务运行时创建带窗口校验的键鼠实例。升级 ok-script 时复核其中替换的窗口元数据查询。
- `src/tasks/` 中的任务由 OK 注册。同一文件可以有多个入口，例如 `ActivityTask.py` 中的咖啡工坊、速清空闲行程和红藤秘弈。骑术已移除，旧计划仍会被拒绝，旧待核记录仍可核对和归档。

## 启动入口的协作边界

以下是并行开发时的分工和兼容约定，正在评审的功能以各 PR 状态为准。

- 桌面界面负责显示主窗口、响应用户开始操作与连接前台游戏。直接显示主窗口不等于启动游戏。窗口身份、遮挡与紧急停止检查保持生效。
- 子会话负责会话内捕获、输入及切换。复用同一主窗口，切换时释放旧输入，初始化失败后不得继续向旧目标发送操作。
- 普通桌面 `-t 1` 只启动并登录，一键日常用 `-t DailyUnifiedTask`。旧独立地产、骑术及 `--activities -t 3` 拒绝启动。专项模式有各自的编号，不能从界面顺序推断。核对 [main.py](../main.py)、[启动说明](../README.md#普通桌面自动启动)与入口测试。
- 公共入口只保留一份模式选择和任务注册逻辑。只读诊断不启动游戏、不发送输入。改动公共入口时，连同其他模式的入口测试一起复核。

## 一键日常与功能模块

- `src/daily_flow/orchestrator.py` 的 `DailyOrchestrator` 只编排已有能力，不另建截图、OCR、输入或任务队列。
- `src/daily_flow/extras.py` 安排日常结束后追加的任务，复用各自的运行入口。设置和消费授权仍归对应任务。
- `src/daily_flow/contracts.py` 是公共协议：`EvidenceLevel`（只有 `AUTO_EVIDENCE` 中的等级允许自动输入）、`ModuleStatus`、`DailyModule`、`ModuleResult`。改这里属于公共接口变动。
- `src/daily_flow/actions.py`：输入网关与窗口租约（任务互斥）。
- `src/daily_flow/journal.py`：领取前的待核记录（`configs/daily-pending.json`，旧版地产为 `configs/estate-pending.txt`）。结果不明时保留，任何模块都不得自动清除。
- `src/daily_flow/journal_parse.py`：待核记录的只读解析（从已读出的字节解析字段、校验时间和格式）。纯函数，不读写文件；`journal.py` 继续导出原名。
- `src/daily_flow/template_match.py`、`ocr.py`、`frame_gate.py`：模板匹配、OCR 与画面确认的公共实现，功能模块复用，不重复封装。
- `src/daily_flow/modules/`：各功能模块，按前缀分组（`training_*` 历练，`coffee_*` 咖啡工坊，`vine_*` 红藤秘弈，`hotel_*` 希尔伯特旅馆，以及 `signin`、`mail`、`roam`、`detective`、`estate` 等）。
- `tests/test_architecture_interfaces.py` 检查模块间共用的接口。

## 模板与发布

- 所有玩法均可按 [模板贡献说明](../CONTRIBUTING.md#游戏识别模板) 新增、替换或补充游戏识别图。`assets/templates/` 中的 PNG 默认被忽略，请按文件名添加本次用到的图片并同步 `assets/templates.sha256`，只有清单内经核对的识别模板进入发布包。
- `tools/verify_release.py` 校验 Release 的 PyAppify 索引和公开包，其中写死了清单的哈希；清单变动时需要同时更新。
- `tools/build_portable.py` 构建便携包；`.github/workflows/` 负责 PyAppify 打包和 Mirror 酱发布。

## 测试

- 离线单测：`py -3.12 -m unittest discover -s tests -v`（Windows x64，CPython 3.12）。
- 合成窗口与回放工具在 `tools/`（如 `mail_synthetic_window.py`、`signin_synthetic_window.py`、`combat_replay.py`）。实测范围见 `TEST-RESULT.txt`。

## 本地、不入库

`configs/`、`logs/`、`screenshots/`、`reports/`、`cache/` 由 `.gitignore` 排除，可能含账号信息，不要提交或贴进 Issue。
