import asyncio
import re
import secrets
from dataclasses import dataclass

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import ActionRow, At, Button, Image, Plain

from ..qq_official_compat import OFFICIAL_PLATFORMS, explicitly_rejected


BUTTON_PREFIX = "misaka:bilibili:"
LABELS = {
    "登录": "扫码登录",
    "同意": "同意并扫码",
    "状态": "查看状态",
    "个人信息": "个人信息",
    "退出": "退出登录",
    "取消": "取消申请",
}


@dataclass(frozen=True)
class Panel:
    title: str
    text: str
    actions: tuple[str, ...] = ()
    image: bytes | str | None = None
    timeout: int = 900

    def plain(self) -> str:
        lines = [f"【哔哩哔哩 · {self.title}】", self.text]
        if self.actions:
            lines.extend(["", *(f"哔哩哔哩 {command}" for command in self.actions)])
        return "\n".join(lines)

    def markdown(self) -> str:
        text = re.sub(r"([\\`*_{}\[\]()<>#+!|~])", r"\\\1", self.text)
        text = re.sub(r"^(硬币|大会员|性别|签名)：", r"**\1**：", text, flags=re.MULTILINE)
        return f"**哔哩哔哩 · {self.title}**\n\n{text}"


class BilibiliButtonFilter(filter.CustomFilter):
    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        click = event.get_button_interaction()
        return click is not None and click.action_id.startswith(BUTTON_PREFIX)


@dataclass
class Keyboard:
    token: str
    actions: dict[str, str]
    timer: asyncio.TimerHandle


class Delivery:
    def __init__(self):
        self._keyboards: dict[str, Keyboard] = {}

    def stop(self) -> None:
        for keyboard in self._keyboards.values():
            keyboard.timer.cancel()
        self._keyboards.clear()

    def _discard(self, owner: str) -> None:
        previous = self._keyboards.pop(owner, None)
        if previous:
            previous.timer.cancel()

    def take_action(self, event: AstrMessageEvent, owner: str) -> str | None:
        click = event.get_button_interaction()
        keyboard = self._keyboards.get(owner)
        if not click or not click.interaction_id or not keyboard or click.data != keyboard.token:
            return None
        if keyboard.timer.when() <= asyncio.get_running_loop().time():
            return None
        operation = keyboard.actions.get(click.action_id)
        if operation:
            self._discard(owner)
        return operation

    def _row(self, owner: str, panel: Panel, group: bool) -> ActionRow:
        token = secrets.token_urlsafe(16)
        actions = {f"{BUTTON_PREFIX}{index}": command for index, command in enumerate(panel.actions)}
        timer = asyncio.get_running_loop().call_later(panel.timeout, self._keyboards.pop, owner, None)
        self._keyboards[owner] = Keyboard(token, actions, timer)
        buttons = []
        for action_id, command in actions.items():
            label = LABELS[command]
            if group and command == "登录":
                label = "登录说明"
            elif command == panel.title == "个人信息":
                label = "刷新资料"
            elif group and command == "个人信息":
                label = "群内查看本人资料"
            buttons.append(Button(
                id=action_id,
                label=label,
                action=Button.CallbackAction(data=token),
            ))
        return ActionRow(buttons=buttons, action_timeout=panel.timeout)

    async def reply(self, event: AstrMessageEvent, owner: str, panel: Panel) -> None:
        group = not event.is_private_chat() or bool(event.get_group_id())
        prefix = [At(qq=event.get_sender_id()), Plain(" ")] if group else []
        plain = MessageChain([*prefix, Plain(panel.plain())]).use_markdown(False)
        official = event.get_platform_name() in OFFICIAL_PLATFORMS
        image = None
        if isinstance(panel.image, bytes):
            image = Image.fromBytes(panel.image)
        elif panel.image:
            image = Image.fromURL(panel.image)
            if official:
                try:
                    image = Image.fromBase64(await image.convert_to_base64())
                except Exception as error:
                    logger.info(f"哔哩哔哩头像加载失败：{type(error).__name__}")
                    image = None
        if official:
            self._discard(owner)
        if image:
            try:
                await event.send(plain.derive([*plain.chain, image]))
            except Exception as error:
                if not isinstance(panel.image, str) or not explicitly_rejected(error):
                    raise
                await event.send(plain)
            return
        if not official:
            await event.send(plain)
            return

        chain = MessageChain([*prefix, Plain(panel.markdown())]).use_markdown()
        if panel.actions:
            chain.chain.append(self._row(owner, panel, group))
        try:
            await event.send(chain)
        except Exception as error:
            if not explicitly_rejected(error):
                raise
            self._discard(owner)
            logger.info("QQ 拒绝哔哩哔哩交互面板，回退文字命令")
            await event.send(plain)
