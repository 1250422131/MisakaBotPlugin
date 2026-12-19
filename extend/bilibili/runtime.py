import asyncio
import hashlib
from weakref import WeakValueDictionary

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.star import StarTools
from cryptography.fernet import InvalidToken

from ..qq_official_compat import OFFICIAL_PLATFORMS
from .api import BilibiliAPI, SessionExpired
from .delivery import Delivery, Panel
from .login import CONSENT, QR_TIMEOUT, LoginTasks
from .profile import render_profile
from .storage import BilibiliStore


LEGACY_COMMANDS = {
    "哔哩哔哩菜单": "菜单",
    "个人模块": "菜单",
    "哔哩哔哩登录": "登录",
    "哔哩哔哩登录申请": "登录",
    "同意协议": "同意",
    "哔哩哔哩登录完成": "状态",
    "哔哩哔哩个人信息": "个人信息",
    "个人中心": "个人信息",
    "个人空间": "个人信息",
    "退出登录": "退出",
}
MENU = Panel(
    "个人中心", "扫码登录后可查看本人的等级、硬币、大会员和空间资料。",
    ("登录", "个人信息", "状态"),
)
LOGIN_REQUIRED = Panel("未登录", "请先使用本人的哔哩哔哩账号扫码登录。", ("登录",))


def group_panel(operation: str) -> Panel:
    if operation == "个人信息":
        return Panel(
            "个人信息说明",
            "登录后，在与机器人的单独会话中发送「哔哩哔哩 个人信息」。群内不展示资料。",
            ("登录",),
        )
    if operation in {"登录", "同意", "退出", "取消", "状态"}:
        return Panel(
            "登录说明",
            "请在与机器人的单独会话中发送「哔哩哔哩 登录」，阅读授权说明后扫码。"
            "群内不展示二维码，请勿发送密码或 Cookie。",
            ("个人信息",),
        )
    return Panel("个人中心", "请在与机器人的单独会话中操作。群内仅提供使用说明。", ("登录", "个人信息"))


def owner_for(event: AstrMessageEvent, group: bool) -> str:
    platform = event.get_platform_name()
    identity = [platform, event.get_platform_id()]
    if platform not in OFFICIAL_PLATFORMS:
        identity.append(event.get_self_id())
    identity.append(event.get_sender_id())
    if group:
        identity.append(event.get_group_id())
    return hashlib.sha256("\0".join(identity).encode()).hexdigest() if all(identity) else ""


class Bilibili:
    def __init__(self, plugin_name: str):
        self._store = BilibiliStore(StarTools.get_data_dir(plugin_name) / "bilibili")
        self._logins = LoginTasks(self._store)
        self._delivery = Delivery()
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._ready = False

    async def start(self) -> None:
        try:
            await self._store.initialize()
            self._ready = True
        except Exception as error:
            logger.error(f"哔哩哔哩账号存储初始化失败：{type(error).__name__}")

    async def stop(self) -> None:
        self._ready = False
        await self._logins.stop()
        self._delivery.stop()

    async def handle(self, event: AstrMessageEvent, *, button: bool = False) -> None:
        platform = event.get_platform_name()
        if platform not in OFFICIAL_PLATFORMS and (button or platform != "aiocqhttp"):
            return
        group = not event.is_private_chat() or bool(event.get_group_id())
        owner = owner_for(event, group)
        if not owner:
            event.stop_event()
            if not button:
                await self._delivery.reply(event, owner, Panel("账号不可用", "无法确认当前账号，请稍后重试。"))
            return
        async with self._locks.setdefault(owner, asyncio.Lock()):
            if button:
                event.stop_event()
                operation = self._delivery.take_action(event, owner)
                if not operation:
                    return
            else:
                message = " ".join(event.get_message_str().split())
                if message == "同意协议" and not self._logins.awaiting_consent(owner):
                    return
                event.stop_event()
                command = message.removeprefix("哔哩哔哩 ")
                operation = LEGACY_COMMANDS.get(command, command)

            if group:
                panel = group_panel(operation)
            elif operation not in {"登录", "同意", "状态", "个人信息", "退出", "取消"}:
                panel = MENU
            elif not self._ready:
                panel = Panel("服务暂不可用", "请联系管理员。")
            else:
                try:
                    panel = await self._execute(owner, operation, event)
                except InvalidToken:
                    panel = Panel("登录态无法解密", "请退出后重新登录。", ("退出",))
                except Exception as error:
                    logger.warning(f"哔哩哔哩{operation}未完成：{type(error).__name__}")
                    panel = Panel("操作未完成", "请稍后重试。", ("状态",))
            if panel:
                await self._delivery.reply(event, owner, panel)

    async def _execute(self, owner: str, operation: str, event: AstrMessageEvent) -> Panel | None:
        if operation in {"取消", "退出"}:
            cancelled = await self._logins.cancel(owner)
            if operation == "取消" and await self._store.load(owner):
                return Panel("已完成登录", "取消申请不会删除已登录的账号。", ("个人信息", "退出"))
            if operation == "退出" and await self._store.delete(owner):
                return Panel("已退出", "已删除机器人保存的登录态，不影响其他设备。", ("登录",))
            return Panel("未登录", "已取消登录申请。", ("登录",)) if cancelled else LOGIN_REQUIRED

        status = self._logins.status(owner)
        if status:
            return Panel("登录进度", status, ("状态", "取消"), timeout=QR_TIMEOUT)
        if operation == "同意":
            lock = self._locks[owner]

            async def notify(panel: Panel) -> None:
                async with lock:
                    await self._delivery.reply(event, owner, panel)

            if self._logins.confirm(owner, notify):
                return None
            return Panel("没有待确认的申请", "请先重新申请登录。", ("登录",))
        if operation != "登录" and self._logins.awaiting_consent(owner):
            return CONSENT

        cookies = await self._store.load(owner)
        if not cookies:
            return self._logins.request(owner) if operation == "登录" and self._ready else LOGIN_REQUIRED
        async with BilibiliAPI(cookies) as api:
            try:
                basic, updated = await api.verified_account()
            except SessionExpired:
                await self._store.delete(owner)
                return Panel("登录已失效", "请重新扫码登录。", ("登录",))
            if updated != cookies:
                await self._store.save(owner, updated)
            if operation == "个人信息":
                text, face = render_profile(basic, await api.details(basic["mid"]))
                return Panel("个人信息", text, ("个人信息", "退出"), face)
            return Panel("已登录", "如需更换账号，请先退出。", ("个人信息", "退出"))
