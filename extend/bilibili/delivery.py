import asyncio
import json
import re
import secrets
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import ActionRow, At, Button, Image, Plain

from ..qq_official_compat import OFFICIAL_PLATFORMS, explicitly_rejected


BUTTON_PREFIX = "misaka:bilibili:"
AVATAR_DISPLAY_SIZE = 256
LABELS = {
    "登录": "扫码登录",
    "同意": "同意并扫码",
    "状态": "查看状态",
    "个人信息": "个人信息",
    "退出": "退出登录",
    "取消": "取消申请",
}


def _markdown_image(url: str, *, cover: bool) -> str:
    parsed = urlsplit(url)
    if not cover and parsed.hostname == "i1.hdslb.com" and parsed.path.startswith("/bfs/face/"):
        parsed = parsed._replace(netloc="i2.hdslb.com")
    image_url = quote(parsed.geturl(), safe=":/?#@!$&'*+,;=%")
    if cover:
        return f"![封面 #480px #270px]({image_url})"
    return f"![头像 #{AVATAR_DISPLAY_SIZE}px #{AVATAR_DISPLAY_SIZE}px]({image_url})"


@dataclass(frozen=True)
class Panel:
    title: str
    text: str
    actions: tuple[str, ...] = ()
    image: bytes | str | None = None
    timeout: int = 900
    video_url: str | None = None
    markdown_body: str = ""

    def _with_markdown(self, text: str) -> str:
        return f"{text}\n\n{self.markdown_body}" if self.markdown_body else text

    def tool_result(self) -> str:
        data = {"title": self.title, "text": self._with_markdown(self.text)}
        if self.video_url:
            data["video_url"] = self.video_url
        if isinstance(self.image, str):
            data["image_url"] = self.image
        return json.dumps(data, ensure_ascii=False)

    def plain(self) -> str:
        lines = [f"【哔哩哔哩 · {self.title}】", self._with_markdown(self.text)]
        if self.actions:
            lines.extend(["", *(f"哔哩哔哩 {command}" for command in self.actions)])
        return "\n".join(lines)

    def markdown(self) -> str:
        text = re.sub(r"([\\`*_{}\[\]()<>#+!|~])", r"\\\1", self.text)
        text = re.sub(r"^(硬币|大会员|性别|签名|依据|概括|局限)：", r"**\1**：", text, flags=re.MULTILINE)
        return self._with_markdown(f"**哔哩哔哩 · {self.title}**\n\n{text}")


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
        official = event.get_platform_name() in OFFICIAL_PLATFORMS
        text = panel.plain()
        if panel.video_url and not official:
            text += f"\n{panel.video_url}"
        plain = MessageChain([*prefix, Plain(text)]).use_markdown(False)
        if official:
            self._discard(owner)
        if isinstance(panel.image, bytes):
            plain.chain.append(Image.fromBytes(panel.image))
            await event.send(plain)
            return
        if not official:
            if not panel.image:
                await event.send(plain)
                return
            image = Image.fromURL(panel.image)
            try:
                await event.send(plain.derive([*plain.chain, image]))
            except Exception as error:
                if not explicitly_rejected(error):
                    raise
                await event.send(plain)
            return

        markdown = panel.markdown()
        rows = [self._row(owner, panel, group)] if panel.actions else []
        if panel.video_url:
            rows.append(ActionRow(buttons=[Button(
                id="misaka:bilibili:watch", label="打开视频",
                action=Button.UrlAction(url=panel.video_url),
            )]))
        if panel.image:
            image_markdown = _markdown_image(panel.image, cover=bool(panel.video_url))
            embedded = f"{markdown}\n\n{image_markdown}"
            try:
                await event.send(MessageChain([*prefix, Plain(embedded), *rows]).use_markdown())
                return
            except Exception as error:
                if not explicitly_rejected(error):
                    raise
                if panel.video_url:
                    rows = []
                logger.info("QQ 拒绝哔哩哔哩内嵌图片面板，回退分开发送")

        chain = MessageChain([*prefix, Plain(markdown), *rows]).use_markdown()
        try:
            await event.send(chain)
        except Exception as error:
            if not explicitly_rejected(error):
                raise
            self._discard(owner)
            logger.info("QQ 拒绝哔哩哔哩交互面板，回退文字命令")
            await event.send(plain)

        if panel.image:
            try:
                remote = Image.fromURL(panel.image)
                image = Image.fromBase64(await remote.convert_to_base64())
                await event.send(MessageChain([image]).use_markdown(False))
            except Exception as error:
                logger.info(f"哔哩哔哩图片发送失败：{type(error).__name__}")
