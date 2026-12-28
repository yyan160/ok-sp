# 任务说明

- 需求方：Kaiserunix（#673 反馈）
- 任务卡：#673 的「附带小发现」，国际服启动器和标题页部分已由 #675 合入
- 目标：`configs/child_session.json` 里的 `auto_start_game: false` 重开助手后仍然有效，子会话连接后不自动启动游戏
- 分支：`claude/funny-davinci-x7brxm`
- 执行者：yyan160
- 文件边界：`src/child_session_runtime.py` 的 `install()` 和新增的 `keep_auto_start_game()`、`tests/test_child_session_runtime.py`、`docs/child-session.md`
- 约束与不做的事：不改框架安装目录，不改默认值（仍为自动启动），不新增界面开关，不动启动器、标题和输入逻辑
- 已有资料与缺口：ok-script 3.0.26 源码；没有子会话实机
- 验收标准：写入 `false` 后读取两次仍为 `false`，文件里保留该项；其他设置不受影响
- 所需证据等级：合成测试；实机确认连接后不启动游戏
