from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import Platform
from astrbot.api.star import Context

from ..qq_official_compat import OFFICIAL_PLATFORMS
from .delivery import Delivery, Room, is_academy_button
from .domain import key_for


class _CommitGuard:
    def __init__(self, platform: Platform, rooms: dict[str, Room], delivery: Delivery):
        self.platform = platform
        self._rooms = rooms
        self._delivery = delivery
        self._commit = platform.commit_event
        self._previous = vars(platform).get("commit_event")
        platform.commit_event = self

    def __call__(self, event: AstrMessageEvent) -> None:
        room = self._rooms.get(event.get_group_id())
        if room is not None:
            click = event.get_button_interaction()
            if click is not None and click.callback_data and is_academy_button(click.action_id):
                sender = event.get_sender_id()
                if not sender or self._delivery.action(event, room, key_for(room.platform_id, str(sender))) is None:
                    return
        self._commit(event)

    def detach(self) -> None:
        self._rooms = {}
        if self.platform.commit_event is self:
            if self._previous is None:
                del self.platform.commit_event
            else:
                self.platform.commit_event = self._previous


class QQButtonGuard:
    """在 QQ 官方应答后、AstrBot 唤醒检查前过滤无效的御坂按钮。"""

    def __init__(self, context: Context, rooms: set[Room], delivery: Delivery):
        self._context = context
        self._delivery = delivery
        self._rooms: dict[str, dict[str, Room]] = {}
        for room in rooms:
            self._rooms.setdefault(room.platform_id, {})[room.group_id] = room
        self._guards: dict[str, _CommitGuard] = {}

    def refresh(self) -> None:
        for platform_id, rooms in self._rooms.items():
            platform = self._context.get_platform_inst(platform_id)
            guard = self._guards.get(platform_id)
            if guard is not None:
                if guard.platform is platform:
                    continue
                self._guards.pop(platform_id).detach()
            if platform is not None and platform.meta().name in OFFICIAL_PLATFORMS:
                self._guards[platform_id] = _CommitGuard(platform, rooms, self._delivery)

    def stop(self) -> None:
        for guard in self._guards.values():
            guard.detach()
        self._guards.clear()
