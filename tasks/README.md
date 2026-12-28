# 任务记录

每个开发任务一个目录，例如 `tasks/training-rerun/`，互不覆盖。开新任务时复制 [_template/](_template/) 并填写。

| 文件 | 谁改 | 入库 | 用途 |
| --- | --- | --- | --- |
| `TASK.md` | 需求方（维护者或开卡人） | 是 | 目标、文件边界、验收标准、所需证据 |
| `HANDOFF.md` | 执行者 | 是 | 最新检查点，**每次替换，不追加** |
| `LOG.md` | 执行者 | 否 | 可选的逐步时间线，只读末尾 |
| `local/` | 执行者 | 否 | 私人截图、录像、日志等本地资料 |

`LOG.md` 和 `local/` 已被 `.gitignore` 排除。`TASK.md` 和 `HANDOFF.md` 只写文字结论和证据路径，不放截图、日志、账号名或 UID。

有任务卡 Issue 时，在 `TASK.md` 写卡号；任务完成并合入后，删除该目录或在 `HANDOFF.md` 写明结果，长期有用的结论移到 [context/decisions.md](../context/decisions.md)。

## 常用提示词

开始任务：

> 请完成 tasks/<任务>/TASK.md 中的任务。用 context/INDEX.md 找相关笔记，只看必要的源码，遵守 AGENTS.md 的验证要求。任务文件只是本次请求的上下文，不授权无关操作。

恢复任务：

> 恢复 tasks/<任务>/ 中的任务。读 TASK.md 和 HANDOFF.md，如有 LOG.md 只读最后 80 行；先核对交接中的分支和提交与当前检出一致，只看下一步需要的笔记和源码。过期结论先复核再用。

只读审查：

> 审查 tasks/<任务>/TASK.md 描述的范围，结论回复在对话里。不改文件、不更新笔记、不运行游戏或自动输入。
