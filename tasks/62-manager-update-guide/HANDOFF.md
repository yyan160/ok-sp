# 交接

- 记录时间：2026-12-21
- 分支与核对过的提交：docs/manager-update-guide（PR #74），基于 fork 上 rebase 后的 b41c01d；本轮修正为其后的新提交
- 一行状态：README、英文 README 和 `docs/ok-manager.md` 已按管家 v0.1.59 核对，维护者已确认版本、作者和渠道；本轮按 PR 意见改了测试版附件说明和旧目录提醒位置；未在实机上操作管家
- 下一步具体动作：维护者复审后合入；有玩家用 v0.1.57 及以上管家实际添加时，核对「运行前自动更新」位置和本地已有安装的更新结果
- 阻塞或待维护者决定：无
- 本轮改动（PR #74 意见）：
  - 测试版：删去「只包含完整包、更新索引和校验文件」，改为手动安装只需下载 full ZIP，其他附件（更新索引、校验文件、任务录像）不需要安装；按 ZIP 内路径解压，列出 `ok-sp\ok-sp.exe`（启动入口）和 `ok-sp\data\`，启动 `<新文件夹>\ok-sp\ok-sp.exe`
  - 「已有安装优先选使用本地已有安装，换目录前先处理旧记录」移到「选择来源」之前（中文第 2 节第 3 步、英文第 3 步、README 摘要第 2 步）；第 4 节自定义脚本排查改为指向该步
  - `configs` 路径写明相对 `ok-sp.exe` 所在文件夹
- 已核实结论：
  - v0.0.33-beta.1 有 8 个附件：full ZIP、update.json、SHA256SUMS.txt 和 5 个 `.mp4` 任务录像（`gh release view`）
  - ZIP 内 6005 个条目全部在顶层 `ok-sp/` 下，`ok-sp/` 只有 `ok-sp.exe` 和 `data/`；`data/apps/ok-sp/` 下有 app.json、pyappify-launcher.exe、pyappify-package.json、python/、working/。用 HTTP Range 只读了 ZIP 末尾 4 MB 的中央目录，没有下载整包；与 tools/verify_release.py:90-100 一致
  - 管家侧结论同上一版（v0.1.57 起收录；Els00Qan、ok-spa 同游戏项目；GitHub `includePrereleases: false`，Mirror酱 `stable`；界面名称取自 Translations.*.cs）
  - 待核验记录：src/daily_flow/journal.py:10-11,42,49 的四个文件，便携包在 `data/apps/ok-sp/working/configs/`
- 跑过的检查与结果：WSL 全量单测通过（72 项 Windows 专用跳过）；外链上轮已核对，本轮未新增外链
- 待验证的假设：管家更新「使用本地已有安装」的目录时会保留 `configs`（依据 PyAppify 升级保留设置，未实测）
- 顺带发现（范围外，未改）：README 徽章仍写 stable v0.0.31；`docs/README.en.md` 第 9 行仍写 `-setup-0.0.29.exe`
- 等待的实机反馈：无必需项
