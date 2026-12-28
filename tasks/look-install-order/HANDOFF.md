# 新界面安装交接

- 基于 `67db791`，分支 `refactor/look-install-order`。安装时由 `look._patches` 汇总，`shell.patches` 只返回窗口外框负责的部分。
- `patching.py` 维护共享的还原栈、控件有效性保护、回调引用和日志。继续用 `src.look` 记录错误。导入包时无需 Qt。
- 旧版的函数内导入会让 `tests.test_look.LookImports` 检出页面与外框互相依赖。修改前后 35 处替换、22 处追加的对象、方法和回调顺序一致。
- Windows 原生 Qt、175% 缩放下验证三轮安装与撤销、失效控件跳过、半途回滚和旧控件重绘。未连接游戏。
