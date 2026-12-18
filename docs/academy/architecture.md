# 学园都市工程设计

[设计档案](README.md) · [玩法与数值](gameplay.md) · [交互与验收](qq-interactions.md)

首版在当前 AstrBot 插件中运行，不引入独立后端或 SQV8 解释器。实施范围和启用入口见[设计档案](README.md)。

## Python 边界

`main.py` 保持现有 `Star` 注册方式。[extend/academy/](../../extend/academy/) 按职责切文件，不为每张表或每个指令预建类。

| 位置 | 负责 | 不负责 |
| --- | --- | --- |
| [runtime.py](../../extend/academy/runtime.py) | AstrBot 生命周期、命令、调度及请求转接 | 计算伤害、直接展示平台卡片 |
| [domain.py](../../extend/academy/domain.py) | 纯规则、数值、能力和本地内容；接收明确时间与随机种子 | AstrBot、网络、数据库 |
| [game.py](../../extend/academy/game.py) | 玩家动作、权限、事务、去重与结果 | 平台消息格式 |
| [world.py](../../extend/academy/world.py) | 周期事件、群战状态、过期恢复和归档 | 为每位玩家各建一个定时器 |
| [storage.py](../../extend/academy/storage.py) | SQLite、版本、事务、奖励流水与请求回执 | 生成剧情 |
| [content.py](../../extend/academy/content.py) | 文本模型、结构校验、图像模型和插画缓存 | 执行任意脚本或决定奖励 |
| [delivery.py](../../extend/academy/delivery.py) | AstrBot 群会话、文字、原生 Markdown 与按钮 | 直接调用 QQ SDK 或改变游戏状态 |

先定义请求和结果：输入包含来源实例、群、操作者、操作 ID、目标、预期阶段和请求标识；输出包含结算编号、实际消耗、收益、最新状态、合法下一步。**发送失败时重做展示，不重做结算。**

## 身份、存档与回放

- [AstrBot 插件存储指南](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/docs/zh/dev/star/guides/storage.md)建议简单设置用插件 KV。它不提供联动领取、扣资源、更新多人状态所需的事务接口；游戏使用独立 SQLite，不写 AstrBot 主库。沿用 [群规图数据目录](../../extend/group_management.py) 的 `StarTools.get_data_dir(plugin_name)`，存档在 `data/plugin_data/<插件名>/academy/academy.sqlite3`，由 `PRAGMA user_version` 区分版本。
- [AstrBot 备份导出器](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/astrbot/core/backup/exporter.py)包含 `plugin_data`，跳过 `cache`。要取一致的 RPG 备份，先停止游戏写入再备份或由 SQLite 做一致快照；上传前确认备份包含 `academy.sqlite3`。插画缓存丢失不影响文字档案；后续纪念图若要求随备份保存，应单独存放，不放进缓存。
- 玩家内部 ID 关联「身份命名空间 + 平台用户标识」，群内部 ID 独立关联群标识。外部 ID 均用字符串。默认隔离机器人应用/实例、OneBot 与官方 OpenID，不按昵称或 QQ 号猜测关联。同一已确认身份的个人成长可跨群，公共事件、历史与贡献按群隔离。会话来源用于模型选择和路由，不直接当玩家主键。
- 首版存个人状态、每日领取、委托快照、群事件、贡献、奖励流水、请求回执和调度占位。已结算的伤害与奖励存实际值，后续改公式不改旧记录。公开档案不展示真实平台标识或群聊原文。
- 写操作在短事务中核验目标归属、阶段、截止时间、行动余额、足额体力与前置条件，扣除资源、变更状态、写流水和回执一起提交。用唯一约束防同一投递重放；用业务键防不同消息重复领奖，例如「玩家 + 游戏日期 + 奖励类型」「场次 + 玩家 + 奖励档位」。
- BOSS 结算以状态和版本做条件更新。并发最后一击仅一人完成状态转换，其他请求重新读取战况，未生效不扣次数。大规模结算可按玩家分批补发，逐人有唯一回执。模型、图片和发送一律在写事务外执行。

## 定时任务与恢复

参考 [main.py](../../main.py) 的 `initialize()`、`terminate()` 和 `context.cron_manager.add_basic_job()`。建议只注册一个游戏专属的 `basic` 扫描任务，`*/10 * * * *`、`Asia/Shanghai`。初始化先对账再补扫，卸载仅移除自身任务并取消等待中的工作。调度器负责唤醒，数据库负责判断该做什么。命令进入时也核验时限，不因扫描延迟多开放十分钟。

| 北京时间 | 计划动作 | 对群表现 |
| --- | --- | --- |
| 每日 10:00 至次日 00:00 前 | 为活跃群预生成当日委托池，排队或生成期间跨日则丢弃旧任务结果 | 不主动推送；开放后查询先于生成时锁定本地委托，不替换已展示的内容 |
| 新一周启动或首次查询 | 建立本周调查主题 | 使用本地主题轮换，未解决的事件可在新一周背景中留下后果 |
| 周五 18:00 | 根据调查结果开放 BOSS | 与普通随机广播冲突时优先 BOSS |
| 周日 22:00 | 到期结算与归档 | 不主动发送，下一次查询展示 |

首版状态为 `investigating → active → resolved / failed`，终态直接可在档案查询。每群每周只有一条公共事件。生成、插图和发送各自占位，不阻塞开放；重启后未完成的生成直接使用本地内容或无图展示，不盲目重复付费请求。周五 18:00 后最多半小时内尝试一次公告，不补发历史公告。

## 文本与图片模型

1. **先定规则。** 程序从允许的学区、事件、难度、线索和动作中选出骨架。模型只生成标题、背景、选项文案、演出与插图描述。校验结构、长度、ID 引用、合法分支和可达结局；无效、超时或未配置时使用本地内容。自由输入只映射允许的动作，不授予模型工具或数据库权限。
2. **选聊天模型。** 参照 [AstrBot 4.30.0 Context](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/astrbot/core/star/context.py)，优先使用可选的 RPG 服务商 ID，否则 `await context.get_current_chat_provider_id(umo=...)`，再 `await context.llm_generate(chat_provider_id=..., system_prompt=..., prompt=...)`。用户交互用 `event.unified_msg_origin`；定时任务没有 `event`，用已授权目标群的会话来源，无法解析则回退本地。只传必要世界摘要，不拼接普通聊天历史。
3. **先存内容，再画图。** 复用 [_conf_schema.json](../../_conf_schema.json) 的 `text_to_image_provider_id` 和 [TextToImageGenerator.from_config](../../extend/text_to_image.py)，调用 `generate()`。不调用依赖真实事件并发送进度的 [ImageGenerationService.handle](../../extend/image_generation.py)。重要阶段可用已保存的原创插图作为 `input_images` 保持连续性。
4. **插图与信息分离。** 生成无字场景，按群与周缓存，处理 URL 与 Base64，不长期依赖临时 URL。首版通过战况面板单独查看图片；血量与倒计时信息由文字输出。动态叠字和阶段图后续再做。查询和普通攻击不重新生图。
5. **留档。** 插图缓存保留 30 天；清理只处理游戏缓存，失图仍可读历史。后续纪念图按单独保留策略实现。

## 配置边界

游戏总开关、游戏群白名单、AI 调用、插图和主动通知独立控制；默认关闭新增付费与推送路径，空名单不启用。活跃群才预生成，普通查询本地完成。每实例每天最多 3 次游戏生图，每群每周最多 1 条开战公告，不代表 QQ 官方额度。群路由和权限处理见 [交互与验收](qq-interactions.md)。
