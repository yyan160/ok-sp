# #444 第一阶段：分离启动器只读信息

关联 [#444](https://github.com/Xicheng-Z/ok-sp/issues/444)，Part of #444。
把普通桌面与子会话共享的启动器名称和直接子控件标签/矩形读取、中心计算移动到不加载会话、Windows 输入驱动或 Qt 的中立模块。

- 文件边界：src/launcher_readonly.py、src/child_session_agent.py、src/game_start.py、src/launcher_check.py；隔离测试的依赖清单和专项单测。
- 保留两端原有判定标准、唯一候选、窗口身份、签名校验、遮挡、失焦、点击额度、取消和 F10；不改登录或输入策略。
- 验收：冷导入、脚本入口兼容、标签读取/异常与矩形计算原行为等价；现有启动器回归不退化。
- 后续标题页与输入执行拆分需与 #317、#349、#176 协调；本阶段不接管这些 PR。
