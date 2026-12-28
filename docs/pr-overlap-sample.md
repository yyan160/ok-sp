<!-- 离线样例：编号、标题、作者和提交均为虚构，由测试替身生成，不对应真实 PR -->

## PR 文件重叠提示

**未完整检查。** 已发现与 3 个开放 PR 有共同文件，**可能还有未列出的重叠**，原因见下。

- 本次 PR：[#902](https://github.com/Owner/ok-sp/pull/902) <code>fix&#58; 示例 B，红藤翻页（含 &#96;&#124;&#96; 和 &#60;b&#62; 等特殊字符 &#64;someone）</code>，作者 <code>author-b</code>
- 本 PR 提交 `0000038600`；目标分支 <code>main</code>，GitHub 记录的提交 `bbbbbbbbbb`（可能滞后）
- 本 PR 涉及 6 个路径，重命名按新旧两个路径计
- 比对时间：2026-12-25 12:00:00（北京时间）
- API 请求 15 次，上限 300 次，本小时剩余 975 次

### 与 [#904](https://github.com/Owner/ok-sp/pull/904) 有 1 个共同文件

- [#904](https://github.com/Owner/ok-sp/pull/904) <code>refactor&#58; 示例 D，从 B 拆出</code>，作者 <code>author-c</code>
- 参与比较的提交 `0000038800`
- #904 的正文写有「#902（拆分…」，合并顺序请打开正文核对
- 可能有拆分关系，顺序待确认。后合入的一方请同步目标分支，避免把已拆出的改动再次带入

- 业务代码 1 个
  - <code>src/daily&#95;flow/new&#95;name&#46;py</code>（重命名）

### 与 [#903](https://github.com/Owner/ok-sp/pull/903) 有 2 个共同文件

- [#903](https://github.com/Owner/ok-sp/pull/903)（草稿） <code>feat&#58; 示例 C，综合调整</code>，作者 <code>author-c</code>
- 参与比较的提交 `0000038700`
- 没有识别到可引用的依赖或拆分关系，协调顺序待确认

- 业务代码 1 个
  - <code>src/daily&#95;flow/activities&#46;py</code>
- 测试 1 个
  - <code>tests/test&#95;vine&#95;nav&#46;py</code>

### 与 [#901](https://github.com/Owner/ok-sp/pull/901) 有 3 个共同文件

- [#901](https://github.com/Owner/ok-sp/pull/901) <code>fix&#58; 示例 A，红藤结算</code>，作者 <code>author-a</code>
- 参与比较的提交 `0000038500`
- #902 的正文写有「依赖 #901」，合并顺序请打开正文核对
- 顺序待确认

- 业务代码 2 个
  - <code>src/daily&#95;flow/activities&#46;py</code>
  - <code>src/daily&#95;flow/modules/vine&#46;py</code>
- 文档 1 个
  - <code>docs/activities&#46;md</code>

### 未完整检查的 PR

以下 PR 不能当作没有重叠：

- [#906](https://github.com/Owner/ok-sp/pull/906) <code>feat&#58; 示例 F，文件数对不上</code>，作者 <code>author-e</code>，提交 `0000038a00`：共 3100 个文件，只取到 1 个（超过接口上限 3000 个）

### 没有共同文件的 PR

仅代表文件层面。

- [#905](https://github.com/Owner/ok-sp/pull/905) <code>chore&#58; 示例 E</code>，作者 <code>author-d</code>，提交 `0000038900`

---
只提示，不阻止合并，也不代表已检查实际冲突。本摘要由 PR 自身的工作流生成，PR 改了 `.github/workflows/` 时不能作准。PR 有合并冲突时 GitHub 不会运行本检查，没有看到它不代表没有重叠。
