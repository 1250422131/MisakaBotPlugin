import re
from collections.abc import Mapping
from dataclasses import dataclass
from time import time

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import ActionRow, At, BaseMessageComponent, Button, Plain
from astrbot.api.platform import MessageSession, MessageType

from ..qq_official_compat import OFFICIAL_PLATFORMS, explicitly_rejected
from .domain import Panel, key_for


BUTTON_ACTION = "misaka:academy:action"
PLATFORMS = OFFICIAL_PLATFORMS | {"aiocqhttp"}


def is_academy_button(action: str) -> bool:
    return action == BUTTON_ACTION or action.startswith(BUTTON_ACTION + ":")


def addressed(event: AstrMessageEvent, text: str, *attachments: BaseMessageComponent) -> MessageChain:
    return MessageChain([At(qq=event.get_sender_id()), Plain(f" {text}"), *attachments])


class AcademyButtonFilter(filter.CustomFilter):
    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        click = event.get_button_interaction()
        return click is not None and is_academy_button(click.action_id)


@dataclass(frozen=True)
class Room:
    platform_id: str
    group_id: str

    @property
    def key(self) -> str:
        return key_for(self.platform_id, self.group_id)

    @property
    def session(self) -> MessageSession:
        return MessageSession(self.platform_id, MessageType.GROUP_MESSAGE, self.group_id)


def read_rooms(values: object) -> set[Room]:
    rooms = set()
    if not isinstance(values, list):
        return rooms
    for value in values:
        if not isinstance(value, str):
            continue
        try:
            session = MessageSession.from_str(value.strip())
        except ValueError:
            continue
        if session.message_type == MessageType.GROUP_MESSAGE:
            group = session.session_id.rsplit("_", 1)[-1]
            if session.platform_id and group:
                rooms.add(Room(session.platform_id, group))
    return rooms


class Delivery:
    def __init__(self, config: Mapping[str, object]):
        self.buttons = config.get("academy_qq_buttons_enabled") is True

    def action(self, event: AstrMessageEvent, room: Room, player: str) -> tuple[str, str] | None:
        click = event.get_button_interaction()
        if click is None or not is_academy_button(click.action_id):
            return None
        data = click.data
        if not isinstance(data, dict) or data.get("room") != room.key or data.get("owner") not in ("", player):
            return None
        command = data.get("command")
        if not self.buttons or not isinstance(command, str) or len(command) > 135 or not click.interaction_id:
            return None
        if event.get_platform_name() in OFFICIAL_PLATFORMS:
            expires_at = data.get("expires_at")
            if type(expires_at) is not int or time() >= expires_at:
                return None
        return command, click.interaction_id

    def text(self, panel: Panel) -> str:
        if not panel.actions:
            return panel.text
        commands = "\n".join(f"御坂系统 {command}" for command in panel.actions)
        return f"{panel.text}\n\n可发送：\n{commands}"

    async def reply(self, event: AstrMessageEvent, room: Room, player: str, panel: Panel) -> None:
        if event.get_platform_name() not in OFFICIAL_PLATFORMS:
            await event.send(addressed(event, self.text(panel)))
            return
        text = panel.text if self.buttons else self.text(panel)
        markdown = re.sub(r"^【([^】\n]+)】\n?", r"**\1**\n", text, count=1, flags=re.MULTILINE)
        rows: list[ActionRow] = []
        if self.buttons and panel.actions:
            issued_at = int(time())
            for start in range(0, len(panel.actions), 3):
                commands = panel.actions[start:start + 3]
                timeout = 60 if any(command.startswith("确认作战 ") for command in commands) else 900
                buttons = [Button(
                    id=BUTTON_ACTION if index == 0 else f"{BUTTON_ACTION}:{index}",
                    label=label(command),
                    action=Button.CallbackAction(data={
                        "room": room.key, "owner": "" if panel.public else player, "command": command,
                        "expires_at": issued_at + timeout,
                    }),
                ) for index, command in enumerate(commands, start)]
                rows.append(ActionRow(buttons=buttons))
        try:
            await event.send(addressed(event, markdown, *rows).use_markdown())
        except Exception as error:
            if not explicitly_rejected(error):
                raise
            logger.info("QQ 拒绝学园都市交互消息，回退文字")
            await event.send(addressed(event, self.text(panel)).use_markdown(False))


def label(command: str) -> str:
    if command.startswith("接受委托 "):
        return f"接受委托 {command[-1]}"
    if command.startswith("完成委托 "):
        return command.rsplit(" ", 1)[-1]
    if command.startswith("入学 "):
        return command.removeprefix("入学 ")
    if command.startswith("确认作战 "):
        return "确认作战"
    if command.startswith("取消作战 "):
        return "取消作战"
    if command.startswith("事件档案 "):
        return command.rsplit(" ", 1)[-1][5:] + " 档案"
    return command[:10]
