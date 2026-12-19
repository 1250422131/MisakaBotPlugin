# MisakaBotPlugin 协作约定

使用中文沟通。只改当前任务要求的部分；先检查工作区，保留已有改动。遵守 [STYLE.md](STYLE.md)，进入子目录时检查是否有更具体的约定。

## 仓库入口

- [main.py](main.py)：`MisakaBotPlugin` 注册命令、工具、事件和生命周期；业务实现放在 [extend/](extend/)。
- [metadata.yaml](metadata.yaml)：已发布能力、平台和最低 AstrBot 版本的依据。设计文档不等于已发布功能。
- [_conf_schema.json](_conf_schema.json) 与 [requirements.txt](requirements.txt)：现有设置和直接依赖。不要因设计留档改配置、加依赖或升版本。
- [群管理](extend/group_management.py)、[官方入群提醒](extend/qq_official_join.py)、[图片生成](extend/text_to_image.py)：分别参考数据目录、主动发送和图片服务商的用法。不要把 OneBot 群管调用移植到官方 QQ 路径。

## 哔哩哔哩

- 先读 [哔哩哔哩维护说明](docs/bilibili.md)。支持本人扫码登录、登录态管理、本人资料、按 UID 查询公开名片、普通视频公开信息解析和可选的中文字幕分析。不接入 B 站私信，不允许查询其他 QQ 用户绑定的账号。
- [命令入口](extend/bilibili/runtime.py)、[Web API](extend/bilibili/api.py)、[登录任务](extend/bilibili/login.py)、[SQLite 存储](extend/bilibili/storage.py)、[资料展示](extend/bilibili/profile.py) 分层维护。不要在 `main.py` 解析 Cookie、调用接口或启动轮询。
- 文字命令使用 AstrBot `@filter.command` 和 `GreedyStr` 传递参数；旧口令只按相同操作分组，不混入主命令的别名。执行时不重读消息全文，UID 只校验归一化后的完整参数。回归时覆盖过滤后追加文本、旧口令和非法 UID；群内无效查询不得回退为本人资料。
- [视频工具](extend/bilibili/video.py) 区分 AV/BV 投稿、EP 单集和 SS 季度，后两者只识别。直接识别遵守 AstrBot 唤醒规则，在过滤阶段保存解析结果。短链由 API 层逐跳校验，仅查公开资料不使用登录态、不调用模型；[图片校验](extend/bilibili/images.py) 供封面和头像共用。
- [字幕处理](extend/bilibili/subtitles.py) 负责定位分 P、选择中文轨、分段和采样；[内容分析](extend/bilibili/analysis.py) 维护提示词、模型调用和引用校验。分析默认关闭，仅分析命令或对应 AI 工具触发，没取到中文字幕正文不调用分析模型。分析从资料查询开始使用实际发起人的绑定账号，未绑定才走游客，资料和播放器共用一次请求级会话。凭据只发给固定 API 主机；短链、字幕下载及模型不得接收账号 Cookie。遇到失效、拒绝或限流不换身份或自动重试。用模拟响应验证分 P、无字幕、账号隔离和引用越界。
- [AI 工具](docs/bilibili.md#ai-工具) 由 `@filter.llm_tool` 注册，固定操作交给 `Bilibili.call_tool`，不拼接命令。公开查询始终走游客路径；字幕分析复用文字命令的账号规则。结果交给 AI，不重复发面板。`self` 只发本人确认提示，群内明确告知公开范围；不向模型返回本人资料或提供账号操作。
- [消息与按钮](extend/bilibili/delivery.py) 在两个 QQ 官方适配器优先将 B 站头像嵌入原生 Markdown，只设置显示尺寸，不追加 CDN 缩略图参数，同条消息附可用的回调按钮；明确拒绝才回退为正文和原头像分开发送。独立头像失败不重发正文、不清除按钮。二维码仍与说明及文字命令合发。OneBot 走等价文字命令与图片。发起扫码、确认授权和发送二维码仅限单独会话；群内可查询本人资料、登录状态和公开名片，也可取消本人申请、退出本人登录。
- 公开名片走独立游客会话，只使用 B 站下发的游客 Cookie，不读写 SQLite 登录态，不持久化资料和游客 Cookie。禁止跨用户共享 HTTP 会话、公开登录二维码、记录凭据或登录响应。改动后用模拟响应验证回调归属、重复点击、权限回退、并发隔离、失效与网络错误的区别、重启恢复和卸载取消，不使用真实账号或群聊做自动化测试。

## 学园都市文档导航

| 任务 | 先读 |
| --- | --- |
| 确认范围、开发顺序、待验证项 | [设计档案](docs/academy/README.md) |
| 能力、经济、随机委托、公共 BOSS 与留档 | [玩法与数值](docs/academy/gameplay.md) |
| Python 分层、存档、定时任务、模型与插图 | [工程设计](docs/academy/architecture.md) |
| 官方 QQ、按钮回调、主动推送、OneBot 兼容 | [交互与验收](docs/academy/qq-interactions.md) |

新文档在对应索引中登记相对链接；规则只在负责该主题的文档维护一份。

## QQ 官方 SDK 兼容边界

- 优先用 AstrBot 的公共 API。普通发送、主动会话、原生 Markdown、`ActionRow`、`Button` 和 `@filter.button_action` 不经过 SDK 补丁，不为普通平台重建消息框架。
- [qq_official_compat.py](extend/qq_official_compat.py) 是跨业务复用的增量兼容层，**仅放 AstrBot 尚未支持的 QQ 官方 SDK 能力**，例如显式发送已审核的 `keyboard.id`。御坂系统不需要模板 ID；原生 Markdown 不走 SDK 补充路径。不要在游戏模块中导入 `botpy`、直接调用 QQ SDK 或另建客户端。
- 新增能力先核对最低支持版本，写明平台、权限、回退和验证方式。复用当前官方实例，不能用 SDK 绕过平台权限。明确不适用或被拒绝时才允许文字回退；超时等结果未知时不重复发送。框架原生支持后优先移除对应补丁。

## 交付前

- 仅文档改动：检查相对链接、设计与现状标注、`git diff --check` 和 `git status --short`，包括未跟踪的新文件。
- Python 改动：至少做相关文件的语法检查，针对受影响的适配器验证命令、回调与卸载。没有 AstrBot 或真实 QQ 权限时，说明未验证的环境，不把源码核对当成实机测试。
- 修改结算或调度时，覆盖重复投递、并发、跨日和重启恢复。未经明确授权不向真实群发测试消息，不触发付费生成。
- 不提交运行存档、Cookie、密钥、原始群消息或本机绝对路径。未被要求时不提交 Git；需要提交时按仓库历史格式，提交信息底部保留 `Codex`。
