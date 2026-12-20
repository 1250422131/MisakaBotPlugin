from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import Plain
from astrbot.api.platform import Platform
from astrbot.api.star import Context
from astrbot.core.platform.button_interaction import BUTTON_ACTION_EXPIRED_MESSAGE

from .qq_official_compat import OFFICIAL_PLATFORMS


def _silence_expiry_notice(event: AstrMessageEvent) -> None:
    # AstrBot 在唤醒检查中先终止过期事件，再直接发送提示。保留框架的过期判定。
    send = event.send

    async def send_reply(message: MessageChain) -> None:
        if (
            event.is_stopped()
            and len(message.chain) == 1
            and isinstance(message.chain[0], Plain)
            and message.chain[0].text == BUTTON_ACTION_EXPIRED_MESSAGE
        ):
            return
        await send(message)

    event.send = send_reply


class _CommitGuard:
    def __init__(self, platform: Platform):
        self.platform = platform
        self._active = True
        self._commit = platform.commit_event
        self._previous = vars(platform).get("commit_event")
        platform.commit_event = self

    def __call__(self, event: AstrMessageEvent) -> None:
        if self._active and event.get_group_id():
            click = event.get_button_interaction()
            if click is not None and click.callback_data and click.action_id.startswith("misaka:"):
                _silence_expiry_notice(event)
        self._commit(event)

    def detach(self) -> None:
        self._active = False
        if self.platform.commit_event is self:
            if self._previous is None:
                del self.platform.commit_event
            else:
                self.platform.commit_event = self._previous


class QQButtonGuard:
    """仅静默 QQ 官方群聊中本插件按钮的框架过期提示。"""

    def __init__(self, context: Context):
        self._context = context
        self._guards: dict[str, _CommitGuard] = {}

    def refresh(self) -> None:
        platforms = {
            platform.meta().id: platform
            for platform in self._context.platform_manager.get_insts()
            if platform.meta().name in OFFICIAL_PLATFORMS
        }
        for platform_id, guard in list(self._guards.items()):
            if platforms.get(platform_id) is not guard.platform:
                self._guards.pop(platform_id).detach()
        for platform_id, platform in platforms.items():
            if platform_id not in self._guards:
                self._guards[platform_id] = _CommitGuard(platform)

    def stop(self) -> None:
        for guard in self._guards.values():
            guard.detach()
        self._guards.clear()
