# 交接

- 基线：34089a62c974a3fe051a6a5c9b477e05222ef714；Part of #444，未完成整卡。
- 状态：两项常量、标签/矩形只读函数已原样迁移；普通端及诊断的冷导入不再加载 Agent。保留旧 Agent 模块别名及直接脚本入口。启动器点击函数刻意保持现有调用，未改输入、登录或窗口保护。
- 静态对照：共享两项常量及两项函数的 AST 等价，Agent 剩余函数 AST 与基线逐项一致。
- Windows Python 3.13.5：tests.test_launcher_readonly + tests.test_architecture 共 10 项通过；tests.test_game_start + tests.test_launcher_start 共 99 项，98 通过、1 跳过。
- tests.test_launcher 在原基线和本分支均报 39 个子用例失败、2 个错误，原因含缺少 ok 运行库及 cv2.dnn.DictValue；原基线的 tests.test_close_launcher 也因缺少 ok 无法导入。未跑完整套件、实际窗口或游戏；保留原保护，不据模拟按键断言实机成功。
- 下一步：维护者确认 #317/#349/#176 合并顺序后，在最新主线上继续迁移标题页只读判断并用兼容运行库复跑标题页、子会话测试。
