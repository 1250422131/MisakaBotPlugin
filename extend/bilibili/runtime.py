import asyncio
import hashlib
import re
import unicodedata
from collections.abc import Callable
from weakref import WeakValueDictionary

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import StarTools
from cryptography.fernet import InvalidToken

from ..qq_official_compat import OFFICIAL_PLATFORMS
from .api import BilibiliAPI, SessionExpired, UserNotFound
from .delivery import Delivery, Panel
from .login import CONSENT, QR_TIMEOUT, LoginTasks
from .profile import render_profile, render_public_card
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
    "B站检测": "查询",
    "B站檢測": "查询",
    "退出登录": "退出",
}
ACCOUNT_OPERATIONS = {"登录", "同意", "状态", "个人信息", "退出", "取消"}
COMMAND_EDGE_MARKS = "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff"
UID_PATTERN = re.compile(r"[1-9][0-9]{0,18}")
UID_TRANSLATION = str.maketrans("０１２３４５６７８９", "0123456789", "\u200b\u2060\ufeff")
QUERY_HELP = "查公开资料请发送「哔哩哔哩 查询 2」，把 2 换成要查询的数字 UID。"
MENU = Panel(
    "个人中心", f"扫码登录后可查看本人的等级、硬币、大会员和空间资料。\n{QUERY_HELP}",
    ("登录", "个人信息", "状态"),
)
LOGIN_REQUIRED = Panel("未登录", "请先使用本人的哔哩哔哩账号扫码登录。", ("登录",))
GROUP_MENU = Panel(
    "个人中心",
    f"扫码登录请在与机器人的单独会话中操作。群内查询本人资料会公开显示。\n{QUERY_HELP}",
    ("登录", "个人信息", "状态", "取消", "退出"),
)
GROUP_LOGIN_HELP = Panel(
    "登录说明",
    "请在与机器人的单独会话中发送「哔哩哔哩 登录」，阅读授权说明后扫码。"
    "群内不展示二维码，请勿发送密码或 Cookie。",
    ("个人信息", "状态"),
)
GROUP_PENDING_CONSENT = Panel("等待授权", "请在与机器人的单独会话中确认授权。", ("取消",))


def legacy_command(operation: str) -> Callable:
    name, *aliases = [name for name, action in LEGACY_COMMANDS.items() if action == operation]
    return filter.command(name, alias=set(aliases))


def parse_command(command: str, legacy: str = "") -> tuple[str, str]:
    text = " ".join(
        word for token in command.split() if (word := token.strip(COMMAND_EDGE_MARKS))
    )
    if legacy:
        if legacy == "查询":
            return legacy, text
        return ("菜单" if text else legacy), ""
    name, _, argument = text.partition(" ")
    if LEGACY_COMMANDS.get(name, name) == "查询":
        return "查询", argument
    if name == "个人信息":
        return name, argument
    return LEGACY_COMMANDS.get(text, text), ""


def parse_uid(argument: str) -> int | None:
    digits = argument.translate(UID_TRANSLATION)
    if not UID_PATTERN.fullmatch(digits):
        return None
    uid = int(digits)
    return uid if uid <= 2**63 - 1 else None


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

    async def handle(
        self, event: AstrMessageEvent, command: str = "", *, legacy: str = "", button: bool = False
    ) -> None:
        platform = event.get_platform_name()
        if platform not in OFFICIAL_PLATFORMS and (button or platform != "aiocqhttp"):
            return
        group = not event.is_private_chat() or bool(event.get_group_id())
        owner = owner_for(event, False)
        scope = owner_for(event, True) if group else owner
        if not owner or not scope:
            event.stop_event()
            if not button:
                await self._delivery.reply(event, scope, Panel("账号不可用", "无法确认当前账号，请稍后重试。"))
            return
        async with self._locks.setdefault(owner, asyncio.Lock()):
            if button:
                event.stop_event()
                operation = self._delivery.take_action(event, scope)
                if not operation:
                    return
            else:
                operation, argument = parse_command(command, legacy)
                if legacy == "同意" and (group or not self._logins.awaiting_consent(owner)):
                    return
                event.stop_event()
                if operation == "查询" or (operation == "个人信息" and argument):
                    panel = await self._query_public_card(platform, operation, argument)
                    await self._delivery.reply(event, scope, panel)
                    return

            if group and operation in {"登录", "同意"}:
                panel = GROUP_LOGIN_HELP
            elif operation not in ACCOUNT_OPERATIONS:
                panel = GROUP_MENU if group else MENU
            elif not self._ready:
                panel = Panel("服务暂不可用", "请联系管理员。")
            else:
                try:
                    panel = await self._execute(owner, operation, event, group=group)
                except InvalidToken:
                    panel = Panel("登录态无法解密", "请退出后在单独会话中重新登录。", ("退出",))
                except Exception as error:
                    logger.warning(f"哔哩哔哩{operation}未完成：{type(error).__name__}")
                    panel = Panel("操作未完成", "请稍后重试。", ("状态",))
            if panel:
                await self._delivery.reply(event, scope, panel)

    async def _query_public_card(self, platform: str, name: str, argument: str) -> Panel:
        uid = parse_uid(argument)
        if uid is None:
            categories = sorted({unicodedata.category(char) for char in argument})
            logger.info(
                f"哔哩哔哩查询参数异常：平台={platform} 命令={name} "
                f"长度={len(argument)} 段数={len(argument.split())} 字符类别={categories}"
            )
            if name == "个人信息":
                return Panel("请确认查询命令", f"查本人资料请只发送「哔哩哔哩 个人信息」。\n{QUERY_HELP}")
            return Panel("UID 格式有误", QUERY_HELP)
        try:
            card = await BilibiliAPI.public_card(uid)
            text, face = render_public_card(card)
            return Panel("公开资料", text, image=face)
        except UserNotFound:
            return Panel("未找到用户", "请核对哔哩哔哩 UID。")
        except Exception as error:
            logger.warning(f"哔哩哔哩公开资料查询未完成：{type(error).__name__}")
            return Panel("查询未完成", "暂时无法获取公开资料，请稍后重试。")

    async def _execute(
        self, owner: str, operation: str, event: AstrMessageEvent, *, group: bool
    ) -> Panel | None:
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
            return GROUP_PENDING_CONSENT if group else CONSENT

        cookies = await self._store.load(owner)
        if not cookies:
            return self._logins.request(owner) if operation == "登录" and self._ready else LOGIN_REQUIRED
        async with BilibiliAPI(cookies) as api:
            try:
                basic, updated = await api.verified_account()
            except SessionExpired:
                await self._store.delete(owner)
                return Panel("登录已失效", "请在单独会话中重新扫码登录。", ("登录",))
            if updated != cookies:
                await self._store.save(owner, updated)
            if operation == "个人信息":
                text, face = render_profile(basic, await api.details(basic["mid"]))
                return Panel("个人信息", text, ("个人信息", "退出"), face)
            return Panel("已登录", "如需更换账号，请先退出。", ("个人信息", "退出"))
