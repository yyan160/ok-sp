<p align="center">
  <img src="assets/ok-sp.png" width="160" height="160" alt="ok-sp 金色侦探图标">
</p>
<h1 align="center">ok-sp</h1>

<p align="center">QQ 交流群 <strong>698130590</strong></p>
<p align="center">想参与 ok-sp 开发，建议先加入 QQ 交流群联系维护者。项目已整理好资源库，进群后可以先沟通开发方向和所需资料。</p>

<p align="center">
  基于 <a href="https://github.com/ok-oldking/ok-script">ok-script</a> 的《白银之城》国服 PC 日常助手<br>
  A visual daily assistant for Silver Palace on Windows, built with <a href="https://github.com/ok-oldking/ok-script">ok-script</a>.
</p>

<p align="center">
  <img alt="Windows x64" src="https://img.shields.io/badge/platform-Windows%20x64-3777af">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-76a9ce">
  <img alt="ok-script 3.0.26" src="https://img.shields.io/badge/ok--script-3.0.26-b56c26">
  <img alt="v0.0.35 正式版" src="https://img.shields.io/badge/stable-v0.0.35-238636">
</p>

<p align="center"><a href="docs/README.en.md">English</a> · <strong>简体中文</strong></p>
<p align="center">
  <a href="#下载与更新">下载与更新</a> ·
  <a href="https://github.com/Xicheng-Z/ok-sp/releases/latest">最新正式版</a> ·
  <a href="docs/unified-daily.md">日常使用说明</a> ·
  <a href="TEST-RESULT.txt">测试记录</a> ·
  <a href="docs/launch.md">公测研究</a> ·
  <a href="THIRD_PARTY.md">版权与许可</a>
</p>

## 下载与更新

### OK-SP v0.0.35 正式版

[下载 Windows x64 便携包](https://github.com/Xicheng-Z/ok-sp/releases/download/v0.0.35/ok-sp-win32-Windows-full-v0.0.35.zip) · [安装包与更新说明](https://github.com/Xicheng-Z/ok-sp/releases/tag/v0.0.35)

### 旧版 v0.0.33 网盘下载

| Windows x64 便携版 | 提取码 |
| --- | :---: |
| [夸克网盘](https://pan.quark.cn/s/796e3aef804b) | 无需提取码 |
| [百度网盘](https://pan.baidu.com/s/1Ya26YE4gIcwUilZ0oNEgTw) | `4gxp` |
| [迅雷云盘](https://pan.xunlei.com/s/VP9MIPKtEh9ybKczME4GjALpA1?pwd=9y5t) | `9y5t` |

任选一个网盘下载 ZIP，完整解压后双击 `ok-sp.exe`。请勿直接在压缩包内运行。

### 其他下载方式

- [GitHub 最新正式版](https://github.com/Xicheng-Z/ok-sp/releases/latest) 提供免费安装包和便携包。[查看历史版本与更新记录](https://github.com/Xicheng-Z/ok-sp/releases)。
- [Mirror 酱](https://mirrorchyan.com/zh/projects?rid=Xicheng-Z_ok-sp) 下载需要有效 CDK。

图形启动器版在启动器里更新。HTTP 安装版和便携版可在助手「关于」页检查更新。

### 用 OK 脚本管家安装和自动更新

[OK 脚本管家](https://github.com/ok-oldking/ok-manager/releases/latest)从 **v0.1.57** 起收录本项目，版本在管家「关于」页查看，较旧时先在「关于」→「检查更新」更新管家。

1. 「项目管理」→「添加项目」→「内置项目…」→「白银之城 ok-sp（Xicheng-Z）」。同名的 ok-sp 请按括号里的作者区分，本项目是 Xicheng-Z。
2. 选来源前先看电脑上有没有 ok-sp：已有时优先选「使用本地已有安装」并选原目录，配置和待核验记录保留在原处。原目录未处理的待核验记录不会随新安装迁移；改用新目录或试用测试版前，先在原目录处理完并确认到账，否则可能重复领取。
3. 「选择来源」：「从 GitHub 下载」免费；「从 Mirror酱 下载」需要 CDK；已有 ok-sp 时选「使用本地已有安装」。
4. 展开项目卡片，勾选「运行前自动更新」，再打开「加入队列」开关。

管家只跟随正式版，看不到测试版。用「自定义脚本」添加的 ok-sp 不能自动更新。旧版管家、同名项目、已有本地安装的排查顺序，以及手动试用测试版的方法见[管家安装与更新说明](docs/ok-manager.md)。

## 快速开始

1. 启动 `ok-sp.exe` 即可打开助手。简中 PC 客户端建议使用无黑边的 16:9 窗口，优先 1920×1080。
2. 在「任务 → 手动」选任务并点击运行。游戏未打开时，助手会尝试通过官方启动器启动并连接，启动器位于前台时会点击一次「开始游戏」。需要登录或更新时请手动完成。
3. 运行时不要遮挡游戏窗口或操作键鼠；按住 **F10** 可停止当前任务。想在游戏里看进度，可在「高级」打开 **日志小窗** 或按 **F8**；小窗开着时长按 F10 再松开，可以开启最近用过的任务。

![ok-sp 一键日常任务页](docs/daily-ui.png)

### 命令行自动启动

任务页的手动任务按一键日常、自动历练、咖啡工坊、红藤秘弈、希尔伯特旅馆、自动悬赏排列，顺序不代表命令行编号。自动战斗在「实时辅助」分类里，是常驻开关；单场的自动战斗只能从命令行启动。旧计划任务沿用 v0.0.33 的编号：`-t 1` 一键日常，`-t 3`、`-t 4` 咖啡工坊和红藤秘弈，`-t 6`、`-t 7`、`-t 8` 自动战斗、自动历练和希尔伯特旅馆。独立地产入口和骑术任务已下线，旧版的 `-t 2`、`-t 5`、`--activities -t 3` 及其任务名会停止并提示调整计划任务，地产收益请用一键日常领取。新建计划可直接用任务类名，例如 `-t TrainingTask`。

普通桌面运行 `python main.py -t 1` 时，若当前权限不足，Windows 会先请求管理员授权。确认后，助手会连接已有游戏，或通过官方启动器启动游戏，再运行一键日常。可搭配 `--combat` 或 `--activities`。带 `-h` 或 `--headless` 时，启动失败只写入 `logs/startup.log`，不弹窗。只想打开游戏时请直接使用官方启动器。

**国际服（实验性）** 在普通桌面上，可通过图形界面或命令行启动简中 PC 客户端，也可连接手动启动的游戏。实测大部分内置任务可正常运行，尚未覆盖全部任务。国际服暂不支持 Windows 子会话。

助手优先使用已打开的启动器。若国服和国际服启动器同时可见，请先关闭不使用的那个。需要助手代为启动时，可将环境变量 `OK_SP_LAUNCHER_PATH` 设为启动器的完整路径。国服可指定 `SilverPalaceLauncherCN.exe` 或 `Launcher.exe`，国际服请指定 `SilverPalaceLauncherGlobal\Launcher.exe`。

未指定路径时，助手会查询当前用户和本机的注册表卸载项，先查国服 `SilverPalaceLauncherCN`，再查国际服 `SilverPalaceLauncherGlobal`。每个卸载项依次检查 `InstallLocation` 和 `DisplayIcon`。若都未找到可用路径，最后尝试缓存 `configs/official_launcher.txt`。自动查找和手动指定的启动器都需通过数字签名、发布者和产品名核验。

账号认证、验证码和更新需手动完成。助手最多等待启动器 10 分钟，识别到「开始游戏」后会移动鼠标并点击一次，移动前和按下前都会检查 F10、前台窗口和遮挡，再等待游戏窗口尺寸稳定 8 秒，最长等待 10 分钟。

截图连接后，助手会尝试将游戏切到前台。游戏已运行且未识别到标题页时，跳过登录流程。各受支持分辨率的截图统一缩放到 1920×1080 进行识别，标题页会等 3 秒复核再点击。10 秒后仍能确认标题页时最多补点一次。登录期间短暂失焦会暂停并等待原窗口恢复，连续两次确认大世界或主菜单后才开始日常。请保持游戏在前台，加载期间不要操作键鼠。

## 功能

- **一键日常**：城市地产、邮件、城中漫游与足迹，可选侦探行令、每日送礼及历练。
- **独立任务**：[自动战斗、历练](docs/combat.md)，以及[咖啡工坊、红藤秘弈](docs/activities.md)，[自动悬赏](docs/bounty.md)。
- **实验与可选**：[希尔伯特旅馆（实验）](docs/combat.md) 可从大世界、主菜单或「待办事项」进入，也可从旅馆大厅启动。自动选人默认关闭。[Windows 子会话](docs/child-session.md)是可选功能，默认关闭。

> 本项目为非官方工具，通过截图、模板和本地 OCR 识别画面。自动化可能受游戏规则限制，请先核实使用授权。诊断截图会模糊左下 UID 区域，画面有留边时可能遮挡不全。反馈问题前请检查昵称和账号信息，不要公开个人配置或原始日志。

## 反馈与开发

问题可以发到 [Issues](https://github.com/Xicheng-Z/ok-sp/issues)。

[开发约定](AGENTS.md) · [测试记录](TEST-RESULT.txt) · [依赖清单](DEPENDENCIES.md)

## ❤️ 致谢

### 贡献者

<a href="https://github.com/Xicheng-Z/ok-sp/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Xicheng-Z/ok-sp" alt="ok-sp 贡献者头像，点击查看贡献记录">
</a>

感谢每一位提交代码、补充文档、参与实测和反馈问题的朋友。

### 特别感谢

- [ok-oldking/ok-script](https://github.com/ok-oldking/ok-script) 提供任务调度、窗口捕获、画面识别和键鼠操作框架。
- [Gloaming02/silverpalace-auto](https://github.com/Gloaming02/silverpalace-auto) 提供红藤秘弈的策略、识别和自动挑战流程，以及部分咖啡工坊逻辑。详见[移植说明](docs/silverpalace-auto.md)和[上游 MIT 许可证](licenses/silverpalace-auto-MIT.txt)。

### 第三方项目

- [PyAppify](https://github.com/ok-oldking/pyappify) 用于 Windows 打包、启动和更新。
- [OpenCV](https://opencv.org/) 用于图像处理与模板匹配。
- [onnxocr-ppocrv6](https://pypi.org/project/onnxocr-ppocrv6/) 提供本地文字识别模型。

## 📄 许可证

本项目自有且有权授权的代码采用 [AGPL-3.0](LICENSE) 许可证开源。第三方代码、依赖和游戏素材不因本项目的许可而改变授权范围，详见[版权与第三方声明](THIRD_PARTY.md)。
