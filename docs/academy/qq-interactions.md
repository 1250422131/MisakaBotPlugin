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

以下方括号表示实际按钮，非正文字符。菜单尽量每行两至三个按钮，关键动作同时给文字指令。所有示例指令以 `御坂系统` 加空格开头。

```text
御坂系统 · 第十七学区
调查进度 2/4 · 本周五 18:00 开放联合行动
文字入口：今日委托 / 公共事件 / 个人档案

[今日委托] [公共事件] [个人档案]
[能力训练] [事件档案]
```

```text
联合行动 · 自主防御演算核心
剩余耐久 14,200 / 24,000 · 第二阶段
已发现：备用电源 · 周日 22:00 截止
文字入口：参与作战 / 调查弱点 / 战况

[参与作战] [调查弱点] [战况]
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

1. **发送**：正文 `Plain` 和一至数个 `ActionRow` 组成 `MessageChain`。QQ 优先走已验证的 Markdown + 键盘路径；图片是独立增强项。适配器上传图片时可能移除 Markdown，不能假设图片、Markdown、键盘可任意同发。没有验证时优先交互正文，插图按需查看。
2. **按钮**：使用 `Button.CallbackAction(data=...)`；操作 ID 加前缀，例如 `misaka:academy:boss_open`，同一条消息内 ID 唯一。回调仅传短引用、选择编号或版本，不传可信价格、奖励、玩家 ID 或完整剧情。`Button.UrlAction` 只负责打开链接，不用来结算。v4.30.0 QQ 适配器上限为 5 行、每行 5 个、标签截到 10 字符、编码后动作数据不超过 1024 字节。
3. **接收**：游戏注册 `@filter.button_action()` 与静默的 `AcademyButtonFilter`，只匹配自己的 `misaka:academy:action` 系列；同条消息每个按钮 ID 唯一。`event.get_button_interaction()` 读取 `action_id`、`interaction_id` 和 `data`。框架应答点击；插件用实际发送者和群重新鉴权，不能把点击应答当成结算成功。文字和回调进入同一个业务服务。
4. **过期和重复点击**：个人作战确认行 60 秒，其他面板 15 分钟。框架过期可能在进插件前被拦截；服务层仍查活动时间、归属、阶段和余额。相同回调按交互 ID 去重，不同点击还要原子消费一次性确认编号。阶段变化时返回新选择，不扣次数。
5. **发送回退**：`fallback_text` 供不支持按钮的平台使用，不保证 QQ 拒绝键盘时自动重发。已知无权时直接发送正文和文字指令；明确被拒绝时最多补一次无键盘文字，发送状态不明时不循环重发。不要把业务请求再执行一次。
6. **定时推送**：使用授权群的 AstrBot 实例和群会话，通过 `context.send_message` 发送。参考 [QQOfficialJoinReminder](../../extend/qq_official_join.py) 的会话处理思路，但使用独立名单。重启后群场景未知、无权限、静默或额度不足时，暂存摘要供下次查询；调用返回不视为用户已收到。不要伪造消息事件或借用过期的消息 ID。

## 测试群验收清单

- [ ] 分别用目标官方适配器验证 `@机器人 御坂系统`：正文可读，点击只读按钮只触发对应处理器，不重复唤起聊天模型。
- [ ] 先确认自定义按钮实发，再验证点击、原生 Markdown、图片这三种能力的组合；仅有模板或权限不足时全流程仍能走文字。
- [ ] 甲打开个人委托，乙点击不能代领；公共入口则两人都能用。两次确认只扣一次，过期和跨阶段面板不扣次数。
- [ ] 关闭主动通知、用空名单、静默时段、重启后无群会话分别验证：事件仍按计划结算，无错误群推送或延迟轰炸。
- [ ] 在获准的测试群单独验证一条定时主动消息及按钮回调；不以普通回复成功代替主动消息测试。
- [ ] OneBot 只用文字完成同一委托，结果与 QQ 回调一致；检查现有群规、入群提醒和 Markdown 工具未受影响。

## 核对依据

- QQ 开放平台：[消息按钮、模板与自定义按钮](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/trans/msg-btn.html) · [互动事件](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/interaction_create.html)
- AstrBot v4.30.0：[发送消息与交互按钮](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/docs/zh/dev/star/guides/send-message.md) · [独立的视图卡片机制](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/docs/zh/dev/star/guides/plugin-views/chat-message.md)
- 官方适配器：[键盘转换与媒体处理](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/astrbot/core/platform/sources/qqofficial/qqofficial_message_event.py) · [主动发送和回调](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/astrbot/core/platform/sources/qqofficial/qqofficial_platform_adapter.py) · [Webhook 路径](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/astrbot/core/platform/sources/qqofficial_webhook/qo_webhook_adapter.py) · [按钮测试](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/tests/test_qqofficial_buttons.py)
