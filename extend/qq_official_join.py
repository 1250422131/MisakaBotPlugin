import asyncio
from collections.abc import Mapping
from time import monotonic

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import MessageChain
from astrbot.api.platform import MessageSession, MessageType
from astrbot.api.star import Context

from .group_management import GroupRulesImageService, new_member_reminder


JOIN_EVENT = "group_member_add"


def _get_group_openid(value: object, platform_id: str) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if ":" not in value:
        return value
    try:
        session = MessageSession.from_str(value)
    except ValueError:
        return ""
    if (
        session.platform_id != platform_id
        or session.message_type != MessageType.GROUP_MESSAGE
    ):
        return ""
    return session.session_id.rsplit("_", 1)[-1].strip()


class QQOfficialJoinReminder:
    """在指定 AstrBot Webhook 实例的验签后解析阶段接收入群事件。"""

    def __init__(
        self, context: Context, config: AstrBotConfig, image_service: GroupRulesImageService
    ):
        self._context = context
        self._image_service = image_service
        self._enabled = config.get("qq_official_join_enabled", False)
        platform_id = config.get("qq_official_join_platform_id")
        self._platform_id = platform_id.strip() if isinstance(platform_id, str) else ""
        groups = config.get("qq_official_join_groups")
        if not isinstance(groups, list):
            groups = []
        self._groups = {
            group_id
            for value in groups
            if (group_id := _get_group_openid(value, self._platform_id))
        }
        self._parser: dict | None = None
        self._watcher: asyncio.Task[None] | None = None
        self._pending: set[asyncio.Task[None]] = set()
        self._recent: dict[tuple[str, str], float] = {}

    def start(self) -> None:
        if not self._enabled or self._watcher:
            return
        if not self._platform_id or not self._groups:
            logger.warning("QQ 官方入群提醒未启动，请填写 Webhook 实例 ID 并配置群白名单")
            return
        self._watcher = asyncio.create_task(self._watch_connection())

    async def _watch_connection(self) -> None:
        """适配器可能晚于插件启动，也可能在插件运行时被重载。"""
        previous_status = None
        while True:
            platform = self._context.get_platform_inst(self._platform_id)
            helper = getattr(platform, "webhook_helper", None)
            connection = getattr(helper, "_connection", None)
            parser = getattr(connection, "parser", None)
            if self._parser is not parser:
                self._detach()

            if platform is None:
                status = "等待机器人实例加载"
            elif platform.meta().name != "qq_official_webhook":
                status = "实例不是 QQ 官方 Webhook，请检查机器人实例 ID"
            elif connection is None:
                status = "等待 Webhook 连接初始化"
            elif not isinstance(parser, dict) or not callable(
                getattr(platform, "remember_session_scene", None)
            ):
                status = "当前 AstrBot 适配器接口不兼容"
            elif parser.setdefault(JOIN_EVENT, self._on_join) != self._on_join:
                status = "已有入群事件解析器，未覆盖"
            else:
                self._parser = parser
                status = "已监听群成员加入事件"
            if status != previous_status:
                logger.info(f"QQ 官方入群提醒 [{self._platform_id}]：{status}")
                previous_status = status
            await asyncio.sleep(2 if self._parser is not None else 0.5)

    def _detach(self) -> None:
        if self._parser is not None and self._parser.get(JOIN_EVENT) == self._on_join:
            del self._parser[JOIN_EVENT]
        self._parser = None

    def _on_join(self, payload: dict) -> None:
        data = payload.get("d")
        if not isinstance(data, Mapping):
            return
        group = data.get("group_openid")
        member = data.get("member_openid")
        if not isinstance(group, str) or group not in self._groups:
            return
        if not isinstance(member, str) or not member.strip() or member == "all":
            return

        now = monotonic()
        self._recent = {
            key: expiry for key, expiry in self._recent.items() if expiry > now
        }
        key = (group, member)
        if key in self._recent:
            return
        self._recent[key] = now + 60
        task = asyncio.create_task(self._send(group, member))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _send(self, group: str, member: str) -> None:
        try:
            platform = self._context.get_platform_inst(self._platform_id)
            helper = getattr(platform, "webhook_helper", None)
            connection = getattr(helper, "_connection", None)
            if self._parser is None or getattr(connection, "parser", None) is not self._parser:
                return
            platform.remember_session_scene(group, "group")
            session = MessageSession(self._platform_id, MessageType.GROUP_MESSAGE, group)
            chain = MessageChain(new_member_reminder(member, self._image_service))
            if not await self._context.send_message(session, chain):
                logger.warning("QQ 官方入群提醒发送失败：未找到机器人实例")
        except Exception as exc:
            logger.warning(f"QQ 官方入群提醒发送失败：{exc}")

    async def stop(self) -> None:
        self._detach()
        tasks = list(self._pending)
        if self._watcher:
            tasks.append(self._watcher)
            self._watcher = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._recent.clear()
