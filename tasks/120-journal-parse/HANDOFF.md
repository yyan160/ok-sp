# 交接

- 记录时间：2026-12-21
- 分支与核对过的提交：refactor/journal-parse，基于 origin/main d522055
- 一行状态：只读解析已拆到 src/daily_flow/journal_parse.py，拆分前后结果逐项相同；未在 Windows 实测
- 下一步具体动作：维护者在 Windows 跑全量测试
- 阻塞或待维护者决定：无。journal.py 其余部分（读写、租约、标记、归档、崩溃恢复）未动，后续是否继续拆分待定
- 已做改动：
  - 新增 journal_parse.py：记录类型常量、begin 写出的字段集、时间格式与真实日期校验（valid_time）、咖啡与红藤商店记录判定、JSON 记录解析（json_record_fields）、地产记录解析（legacy_fields）。只依赖 datetime、json、re
  - journal.py 删去这些定义，从 journal_parse 导入并保留原名（_json_record_fields、_legacy_fields、_valid_time、_UNSENT_FIELDS、_CREATED 等，以及 DAILY/COFFEE/VINE_SHOP/LEGACY_ESTATE/BLOCKER）；ActionJournal._is_vine_shop_record、_is_coffee_reward_record 改为指向同一函数的 staticmethod，迁移逻辑不变
  - context/architecture.md 增加一行
- 对照方法：tests/test_journal_parse.py 确定性生成合成输入（9 类正常记录及其后续字段、缺字段、类型错误、令牌和标识异常、22 个时间值、含账号、UID、本机路径的字段、截断、损坏、BOM、咖啡与红藤形状变体、17 条地产文本），在拆分前的 origin/main 上生成 tests/journal_parse_golden.json（每项结果的 SHA-256 前 16 位）。拆分后新模块和 journal.py 原名都与之逐项相同，并经 list_pending_records、record_summary、核对提示的完整只读路径对照（含脱敏）
- 已核实结论：完整结果（非摘要）也在临时文件中逐项比较：JSON 459、地产 17、时间 27、判定 153、列表 476 项全部相同
- 跑过的检查与结果：
  - 待核验、咖啡隔离、日常恢复、架构接口、平台导入、动作派发与新测试：WSL 和离屏环境均通过；全量 WSL 1472 项（跳过 109）、离屏 1477 项（跳过 73）通过。WSL 全量第一次与离屏全量并行时有 1 项失败，输出未保留，之后单独连跑 3 次均通过
  - 子进程只导入解析模块：没有带进 pathlib、shutil、tempfile、Qt、ok-script、游戏驱动或 journal 本体；审计钩子确认解析调用不打开、改名或列目录
  - 9 个故意改坏（时间偏移不限、地产不校验日期、拒绝说明改字、咖啡判定放宽、导入 pathlib、打开文件、导入 actions、journal 重新导出不一致、状态文字改动）全部被拦下
  - 故障注入第一阶段四种变体 500/530/530/530 次、加 os.scandir 注入的第二阶段 81468 次，「未受保护」和「永久锁住」均为 0
- 待验证的假设：无
- 等待的实机反馈：无（证据等级为合成数据和临时目录回归）
