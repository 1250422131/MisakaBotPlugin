import asyncio
import hashlib
import re
import unicodedata
from collections.abc import Callable, Mapping
from typing import Literal
from weakref import WeakValueDictionary

from aiohttp import ClientResponseError
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, StarTools
from cryptography.fernet import InvalidToken

from ..qq_official_compat import OFFICIAL_PLATFORMS
from .analysis import VideoAnalyzer, model_failure, subtitle_text
from .api import (
    BilibiliAPI,
    BilibiliError,
    SessionExpired,
    SubtitleLoginRequired,
    UserNotFound,
    VideoUnavailable,
)
from .delivery import Delivery, Panel
from .login import CONSENT, QR_TIMEOUT, LoginTasks
from .profile import render_profile, render_public_card
from .storage import BilibiliStore
from .subtitles import SubtitleTrack, video_part
from .video import ShortLink, VideoSource, parse_video, render_video, video_url


SUPPORTED_PLATFORMS = OFFICIAL_PLATFORMS | {"aiocqhttp"}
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
VIDEO_HELP = "发送 BV/AV 号或视频链接查资料；发送「分析视频 BV号」将标题和中文字幕交给聊天模型分析。"
ANALYSIS_HELP = "请在「分析视频」后加一个 BV 号、AV 号或视频链接，例如「分析视频 av170001」。"
VIDEO_EXTRA = "misaka:bilibili:video"
MENU = Panel(
    "个人中心", f"扫码登录后可查看本人的等级、硬币、大会员和空间资料。\n{QUERY_HELP}\n{VIDEO_HELP}",
    ("登录", "个人信息", "状态"),
)
LOGIN_REQUIRED = Panel("未登录", "请先使用本人的哔哩哔哩账号扫码登录。", ("登录",))
GROUP_MENU = Panel(
    "个人中心",
    f"扫码登录请在与机器人的单独会话中操作。群内查询本人资料会公开显示。\n{QUERY_HELP}\n{VIDEO_HELP}",
    ("登录", "个人信息", "状态", "取消", "退出"),
)
GROUP_LOGIN_HELP = Panel(
    "登录说明",
    "请在与机器人的单独会话中发送「哔哩哔哩 登录」，阅读授权说明后扫码。"
    "群内不展示二维码，请勿发送密码或 Cookie。",
    ("个人信息", "状态"),
)
GROUP_PENDING_CONSENT = Panel("等待授权", "请在与机器人的单独会话中确认授权。", ("取消",))


class BilibiliVideoFilter(filter.CustomFilter):
    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        if not event.is_at_or_wake_command or event.get_button_interaction():
            return False
        if event.get_platform_name() not in SUPPORTED_PLATFORMS:
            return False
        source = parse_video(event.get_message_str())
        if source is None:
            return False
        event.set_extra(VIDEO_EXTRA, source)
        return True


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
    if name in {"分析视频", "分析"}:
        return "分析视频", argument
    if name in {"解析", "视频"}:
        return "解析", argument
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


def session_for(event: AstrMessageEvent) -> tuple[bool, str, str]:
    group = not event.is_private_chat() or bool(event.get_group_id())
    owner = owner_for(event, False)
    return group, owner, owner_for(event, True) if group else owner


def log_video_failure(stage: str, error: Exception) -> None:
    status = ""
    if isinstance(error, ClientResponseError):
        status = f" HTTP={error.status}"
    elif isinstance(error, BilibiliError) and error.code is not None:
        status = f" B站错误码={error.code}"
    logger.warning(f"哔哩哔哩{stage}未完成：{type(error).__name__}{status}")


class Bilibili:
    def __init__(
        self, plugin_name: str, context: Context | None = None, config: Mapping[str, object] | None = None,
    ):
        self._analyzer = None
        if context is not None and config and config.get("bilibili_analysis_enabled") is True:
            provider = config.get("bilibili_chat_provider_id")
            self._analyzer = VideoAnalyzer(context, provider if isinstance(provider, str) else "")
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

    async def call_tool(
        self, event: AstrMessageEvent, operation: Literal["视频信息", "视频分析", "用户信息"], argument: str,
    ) -> str:
        platform = event.get_platform_name()
        if platform not in SUPPORTED_PLATFORMS:
            return "当前平台不支持哔哩哔哩工具。"
        group, owner, scope = session_for(event)
        if not owner or not scope:
            return "无法确认当前会话和发起人，未执行查询。"
        if operation == "用户信息" and type(argument) is int:
            argument = str(argument)
        if not isinstance(argument, str) or not argument.strip():
            return "请提供明确的 B 站数字 UID。" if operation == "用户信息" else VIDEO_HELP
        argument = argument.strip()
        async with self._locks.setdefault(owner, asyncio.Lock()):
            if operation == "用户信息":
                if argument == "self":
                    return await self._confirm_profile(event, scope, group)
                panel = await self._query_public_card(platform, "查询", argument)
            elif operation in {"视频信息", "视频分析"}:
                panel = await self._query_video(
                    parse_video(argument), analysis_owner=owner if operation == "视频分析" else None,
                )
            else:
                return "不支持该查询。"
            return panel.tool_result()

    async def _confirm_profile(self, event: AstrMessageEvent, scope: str, group: bool) -> str:
        visibility = "资料会公开显示在当前群，不想公开请改用单独会话。" if group else "资料仅在当前会话显示。"
        panel = Panel(
            "确认查看本人资料", f"{visibility}确认后将查询你绑定的 B 站账号，资料不会作为工具结果返回给 AI。",
            ("个人信息",),
        )
        try:
            await self._delivery.reply(event, scope, panel)
        except Exception as error:
            logger.warning(f"哔哩哔哩本人资料确认提示发送未完成：{type(error).__name__}")
            return f"未查询本人资料。{visibility}如需查看，请用户自行发送「哔哩哔哩 个人信息」。"
        event.stop_event()
        return "已发送本人资料确认提示，尚未查询账号。不要重复发送或代替用户确认。"

    async def handle(
        self, event: AstrMessageEvent, command: str = "", *, legacy: str = "", button: bool = False
    ) -> None:
        platform = event.get_platform_name()
        if platform not in SUPPORTED_PLATFORMS or (button and platform not in OFFICIAL_PLATFORMS):
            return
        group, owner, scope = session_for(event)
        if not owner or not scope:
            event.stop_event()
            if not button:
                await self._delivery.reply(event, scope, Panel("账号不可用", "无法确认当前账号，请稍后重试。"))
            return
        async with self._locks.setdefault(owner, asyncio.Lock()):
            argument = ""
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
            elif operation == "解析":
                panel = await self._query_video(event.get_extra(VIDEO_EXTRA) or parse_video(argument))
            elif operation == "分析视频":
                option, _, rest = argument.partition(" ")
                use_login = option == "使用登录态"
                panel = await self._query_video(
                    parse_video(rest if use_login else argument), analysis_owner=owner,
                    command_origin=event.unified_msg_origin, require_login=use_login,
                )
            elif group and operation in {"登录", "同意"}:
                panel = GROUP_LOGIN_HELP
            elif operation not in ACCOUNT_OPERATIONS:
                source = parse_video(operation)
                panel = await self._query_video(source) if source else (GROUP_MENU if group else MENU)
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

    async def _query_video(
        self, source: VideoSource | None, *, analysis_owner: str | None = None, command_origin: str | None = None,
        require_login: bool = False,
    ) -> Panel:
        if source is None:
            return Panel("未识别视频", ANALYSIS_HELP if analysis_owner is not None else VIDEO_HELP)
        stage = "短链解析" if isinstance(source, ShortLink) else "视频资料查询"
        login_hint = "请在单独会话发送「哔哩哔哩 登录」。"
        cookies = None
        url = None
        try:
            if isinstance(source, ShortLink):
                async with BilibiliAPI() as guest:
                    source = await guest.resolve_video(source)
            if source.key in {"ep_id", "season_id"}:
                kind = f"EP{source.value} 是单集编号" if source.key == "ep_id" else f"SS{source.value} 是季度编号"
                return Panel("番剧编号", f"{kind}。目前仅分析普通投稿，请提供 BV/AV 号。")
            if analysis_owner is not None:
                if not self._analyzer:
                    return Panel("视频分析未开启", "请管理员在插件设置中开启「哔哩哔哩：中文字幕分析」。")
                if not self._ready or not analysis_owner:
                    return Panel("账号服务不可用", "暂时无法读取本人的登录状态，未查询视频资料。")
                stage = "登录态读取"
                cookies = await self._store.load(analysis_owner)
                if require_login and not cookies:
                    return Panel("字幕需要登录", f"当前未绑定 B 站账号。{login_hint}")
            stage = "视频资料查询"
            async with BilibiliAPI(cookies) as api:
                video = await api.video_detail(source)
                if analysis_owner is None:
                    text, cover, url = render_video(video)
                    return Panel("视频信息", text, image=cover, video_url=url)
                part = video_part(video, source.page)
                if not part:
                    return Panel("分 P 不可用", f"未找到第 {source.page} P，请检查视频链接。")
                cid, title = part
                url = video_url(video["bvid"], source.page)
                stage = "登录态字幕轨查询" if cookies else "游客字幕轨查询"
                track = await api.subtitle_track(video, cid)
        except VideoUnavailable:
            return Panel("视频不可用", "请确认链接指向公开的 B 站视频，或直接发送 BV/AV 号。")
        except (SessionExpired, SubtitleLoginRequired):
            if cookies:
                return Panel("登录态不可用", f"{stage}未能使用当前登录态，请在单独会话检查登录状态。", video_url=url)
            if analysis_owner is None:
                return Panel("无法获取公开资料", "B 站要求登录才能查询该视频。公开资料查询不使用账号。")
            subject = "字幕" if url else "视频资料"
            return Panel(f"{subject}需要登录", f"当前未绑定 B 站账号。{login_hint}", video_url=url)
        except InvalidToken:
            return Panel("登录态不可用", "无法解密本人保存的登录态，请在单独会话检查登录状态。", video_url=url)
        except Exception as error:
            log_video_failure(stage, error)
            restriction = None
            if isinstance(error, ClientResponseError) and error.status in {412, 429}:
                restriction = f"HTTP {error.status}"
            elif isinstance(error, BilibiliError) and error.code == -412:
                restriction = f"B 站错误码 {error.code}"
            if restriction:
                return Panel(f"{stage}受限", f"B 站限制了本次请求（{restriction}），未自动重试。", video_url=url)
            message = "未能查询字幕轨，不能据此判断视频没有中文字幕。" if url else "尚未查询字幕，请稍后再试。"
            return Panel(f"{stage}失败", message, video_url=url)
        if not track:
            message = "当前分 P 未获取到可读取的中文字幕，未调用模型。"
            if not cookies:
                message += "\n当前使用游客身份，部分 AI 字幕只有登录后才可读取。"
            return Panel("未获取中文字幕", message, video_url=url)
        return await self._analyze_video(command_origin, title, url, track)

    async def _analyze_video(self, command_origin: str | None, title: str, url: str, track: SubtitleTrack) -> Panel:
        try:
            transcript = await BilibiliAPI.transcript(track)
        except Exception as error:
            log_video_failure("字幕正文读取", error)
            return Panel("字幕正文读取失败", "已取得视频资料和中文字幕轨，但字幕文件暂时无法读取，未调用模型。", video_url=url)
        if not transcript:
            return Panel("字幕为空", "没有可用的中文字幕正文，未调用模型。")
        label = "自动生成的中文字幕" if transcript.automatic else "中文字幕"
        if transcript.sampled:
            label += "节选"
        header = f"{title}\n依据：{label}"
        if command_origin is None:
            return Panel("视频分析", f"{header}\n\n{subtitle_text(transcript)}", video_url=url)
        try:
            result = await self._analyzer.analyze(command_origin, title, transcript)
        except Exception as error:
            source = "插件指定" if self._analyzer.provider else "当前会话"
            logger.warning(f"哔哩哔哩字幕分析未完成：{type(error).__name__}，模型来源：{source}")
            return Panel("分析未完成", f"已取得中文字幕，但{model_failure(error)}")
        if not result:
            return Panel("分析未完成", "已取得中文字幕，但模型返回了空内容。")
        return Panel("视频分析", header, video_url=url, markdown_body=result)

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
