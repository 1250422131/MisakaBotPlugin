# QQ 官方交互与验收

[设计档案](README.md) · [玩法与数值](gameplay.md) · [工程设计](architecture.md)

**御坂系统直接发送 QQ 原生 Markdown，不需要模板 ID。** 开通自定义按钮后，可点「调查」「支援」等按钮，不必手打指令；未开通也可照常玩。以下按 [插件最低版本](../../metadata.yaml) AstrBot **v4.30.0** 核对官方文档与源码，未在目标 QQ 应用实发。

## 先区分三个权限

| 能力 | 已查到的支持 | 接入条件与回退 |
| --- | --- | --- |
| Markdown 正文 | [main.py](../../main.py) 已对官方 QQ 使用 `MessageChain(...).use_markdown()` | 这只说明插件会请求原生 Markdown，不等于应用有按钮权限。服务端拒绝时保留纯文字正文 |
| 消息按钮 | `qq_official` 和 `qq_official_webhook` 支持 AstrBot `ActionRow`、`Button` 和点击回调 | QQ 官方区分申请的 `keyboard.id` 模板和另需开通的 `keyboard.content` 自定义按钮。AstrBot 4.30.0 通用按钮输出后者，不会自动替换成审核模板 |
| 群主动消息 | 两个官方适配器都有按会话发送路径，项目入群提醒已有示例 | 群发送权限、会话场景和额度要另验。无主动权限不影响定时结算或用户发起的查询 |

在 QQ 开放平台核对应用对应环境的 Markdown、自定义按钮、互动事件 `INTERACTION_CREATE`、群消息及主动消息能力。Webhook 需要正常接收对应事件；不要为游戏按钮另挂入群提醒使用的底层解析器。OneBot v11 不走 QQ 原生回调，提供等价文字路径。只获批模板时，御坂系统仍走文字操作；不要求填模板。

[QQ 官方 SDK 兼容层](../../extend/qq_official_compat.py)提供独立的 `try_reply_group_template`，供未来明确需要 `keyboard.id` 的业务复用，御坂系统没有调用它。该层不接管原生 Markdown、通用按钮、回调或正常发送，不自行创建官方客户端。

## 菜单和战斗示例

指令回复 @ 发令者，按钮回复 @ 实际点击者，定时公告不 @ 个人。以下 `@小明` 表示原生提及，方括号表示实际按钮。按钮版不再重复列出指令；没有按钮时，每行给出一条完整的 `御坂系统 <操作>` 指令。

```text
@小明 **御坂系统 · 学园都市**
科学侧委托、能力测定与联合行动。

[入学] [今日委托] [公共事件]
[事件档案] [个人档案] [签到]
[能力训练] [能力升级]
```

```text
@小明 **公共事件 · 失控的演算核心**
第十七学区｜停电后，实验楼的防御设备仍在自行运转。
阶段 2｜耐久 14,200 / 24,000
线索：备用电源｜已参与 6 人｜你的贡献 500
北京时间周日 22:00 截止。选择进攻、调查或支援。

[进攻] [调查] [支援]
```

公共首页只显示共享信息；详细战况会显示请求者的贡献。选「进攻」「调查」或「支援」先生成个人确认与实际消耗，只允许本人确认，不假定群回复仅本人可见。提交后返回最新战报，不承诺原地编辑旧消息。玩家从旧面板进入时重新读取状态。

| 场景 | 按钮示例 | 对应文字入口 |
| --- | --- | --- |
| 今日委托 | 接受委托一、二、三 | `接受委托 YYYY-MM-DD 1` 等，带列表日期 |
| 选择委托行动 | 现场勘察、设备检测、能力辅助 | `完成委托 短编号 现场勘察` 等 |
| 公共作战 | 进攻、支援、调查 | `进攻`、`支援`、`调查`，限本人当前作战上下文 |
| 确认扣次 | 确认作战、取消 | `确认作战 短编号`、`取消作战 短编号` |
| 历史 | 各周档案 | `事件档案 YYYY-MM-DD`，日期是该周周一 |

多份委托或多个场次并存时，编号必须能对应具体快照；不猜测消耗目标。文字入口也受相同的权限、确认、时效和幂等规则约束。

## AstrBot 接线约定

1. **发送**：[展示层](../../extend/academy/delivery.py) 用 `At`、带加粗标题的 `Plain` 和可选的 `ActionRow` 组成同一条 `MessageChain`。提及使用当前事件的 `get_sender_id()`，不从按钮归属推断回复对象。QQ 上传图片时可能移除 Markdown，插图按需单独回复。
2. **按钮**：使用 `Button.CallbackAction(data=...)`；操作 ID 加前缀，例如 `misaka:academy:boss_open`，同一条消息内 ID 唯一。回调仅传短引用、选择编号或版本，不传可信价格、奖励、玩家 ID 或完整剧情。`Button.UrlAction` 只负责打开链接，不用来结算。v4.30.0 QQ 适配器上限为 5 行、每行 5 个、标签截到 10 字符、编码后动作数据不超过 1024 字节。
3. **接收**：游戏注册 `@filter.button_action()` 与静默的 `AcademyButtonFilter`，只匹配自己的 `misaka:academy:action` 系列；同条消息每个按钮 ID 唯一。`event.get_button_interaction()` 读取 `action_id`、`interaction_id` 和 `data`。框架应答点击；插件用实际发送者和群重新鉴权，不能把点击应答当成结算成功。文字和回调进入同一个业务服务。
4. **过期和重复点击**：个人作战确认行 60 秒，其他面板 15 分钟。新面板按 `expires_at` 校验，不设置 `ActionRow.action_timeout`。旧面板没有 `expires_at`，而 AstrBot 4.30.0 会在运行插件过滤器前对过期回调发送群提示。[通用处理](../../extend/qq_button_guard.py)仅对 QQ 官方群聊中带有 `misaka:` 前缀的回调生效。框架照常校验并终止过期事件，仅静默该事件的标准过期提示。新增按钮沿用此前缀即可，无需逐个注册。业务层仍校验归属和有效期。私信和其他插件不受影响。适配器重载时重新挂载，插件卸载时移除，不修改 QQ SDK。需重新打开菜单才能继续使用旧面板上的操作。服务层仍查活动时间、归属、阶段和余额；相同回调按交互 ID 去重，不同点击还要原子消费一次性确认编号。阶段变化时返回新选择，不扣次数。
5. **发送回退**：`fallback_text` 供不支持按钮的平台使用，不保证 QQ 拒绝键盘时自动重发。已知无权时直接发送正文和文字指令；明确被拒绝时最多补一次无键盘文字，发送状态不明时不循环重发。不要把业务请求再执行一次。
6. **定时推送**：使用授权群的 AstrBot 实例和群会话，通过 `context.send_message` 发送。参考 [QQOfficialJoinReminder](../../extend/qq_official_join.py) 的会话处理思路，但使用独立名单。重启后群场景未知、无权限、静默或额度不足时，暂存摘要供下次查询；调用返回不视为用户已收到。不要伪造消息事件或借用过期的消息 ID。

## 测试群验收清单

- [ ] 分别用目标官方适配器验证：甲发送 `@机器人 御坂系统`，同一条消息内显示 @甲、加粗标题和按钮，不重复列指令。乙点公共菜单的「入学」，测定面板只 @乙，不重复唤起聊天模型。
- [ ] 先确认自定义按钮实发，再验证点击、原生 Markdown、图片这三种能力的组合；仅有模板或权限不足时全流程仍能走文字。
- [ ] 甲打开个人委托，乙点击不能代领且不发群消息；分别点击升级前已发的旧面板和已过期的新面板，确认都不发群消息。有效的公共入口两人都能用且正常回复 @ 实际点击者；两次确认只扣一次，过期和跨阶段面板不扣次数。重载适配器后重复验证。
- [ ] 关闭主动通知、用空名单、静默时段、重启后无群会话分别验证：事件仍按计划结算，无错误群推送或延迟轰炸。
- [ ] 在获准的测试群单独验证一条定时主动消息及按钮回调；不以普通回复成功代替主动消息测试。
- [ ] OneBot 只用文字完成同一委托，结果与 QQ 回调一致；检查现有群规、入群提醒和 Markdown 工具未受影响。

## 核对依据

- QQ 开放平台：[消息按钮、模板与自定义按钮](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/trans/msg-btn.html) · [互动事件](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/interaction_create.html)
- AstrBot v4.30.0：[发送消息与交互按钮](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/docs/zh/dev/star/guides/send-message.md) · [独立的视图卡片机制](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/docs/zh/dev/star/guides/plugin-views/chat-message.md)
- 官方适配器：[键盘转换与媒体处理](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/astrbot/core/platform/sources/qqofficial/qqofficial_message_event.py) · [主动发送和回调](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/astrbot/core/platform/sources/qqofficial/qqofficial_platform_adapter.py) · [Webhook 路径](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/astrbot/core/platform/sources/qqofficial_webhook/qo_webhook_adapter.py) · [按钮测试](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/tests/test_qqofficial_buttons.py)
