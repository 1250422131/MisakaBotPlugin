import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from io import BytesIO
from time import monotonic

import aiohttp
import qrcode
from astrbot.api import logger

from .api import BilibiliAPI, ScanState
from .delivery import Panel
from .storage import BilibiliStore


POLL_INTERVAL = 3
QR_TIMEOUT = 180
CONSENT_TIMEOUT = 120
CONSENT = Panel(
    "登录授权",
    "扫码将授权机器人登录你的哔哩哔哩账号，用于查询本人资料。\n"
    "当你发送「分析视频 使用登录态」，或请 AI 分析视频且 B 站要求登录时，会使用本人账号查询字幕。视频标题和中文字幕将交给聊天模型分析。\n"
    "如果你主动在群里查询，资料会发到该群，其他群成员也能看到。\n"
    "登录凭据会加密保存在机器人服务器上，服务器管理者有能力解密。"
    "请仅在信任此服务时使用，不要发送密码或 Cookie。\n"
    "请在 2 分钟内确认。登录后可随时退出并删除本地授权。",
    ("同意", "取消"), timeout=CONSENT_TIMEOUT,
)
EXPIRED = Panel("二维码已过期", "请重新申请登录。", ("登录",))
Notify = Callable[[Panel], Awaitable[None]]


def qr_png(url: str) -> bytes:
    buffer = BytesIO()
    qrcode.make(url).save(buffer, format="PNG")
    return buffer.getvalue()


@dataclass
class Login:
    task: asyncio.Task[None]
    status: str = "正在生成二维码，请稍候。"


class LoginTasks:
    def __init__(self, store: BilibiliStore):
        self._store = store
        self._requests: dict[str, asyncio.TimerHandle] = {}
        self._active: dict[str, Login] = {}

    def request(self, owner: str) -> Panel:
        previous = self._requests.pop(owner, None)
        if previous:
            previous.cancel()
        self._requests[owner] = asyncio.get_running_loop().call_later(
            CONSENT_TIMEOUT, self._requests.pop, owner, None
        )
        return CONSENT

    def awaiting_consent(self, owner: str) -> bool:
        return owner in self._requests

    def status(self, owner: str) -> str | None:
        login = self._active.get(owner)
        return login.status if login else None

    def confirm(self, owner: str, notify: Notify) -> bool:
        timer = self._requests.pop(owner, None)
        if not timer or timer.when() <= asyncio.get_running_loop().time():
            return False
        timer.cancel()
        task = asyncio.create_task(self._run(owner, notify))
        self._active[owner] = Login(task)
        return True

    async def cancel(self, owner: str) -> bool:
        timer = self._requests.pop(owner, None)
        if timer:
            timer.cancel()
        login = self._active.pop(owner, None)
        if login:
            login.task.cancel()
            await asyncio.gather(login.task, return_exceptions=True)
        return bool(timer or login)

    async def stop(self) -> None:
        for timer in self._requests.values():
            timer.cancel()
        self._requests.clear()
        tasks = [login.task for login in self._active.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._active.clear()

    async def _run(self, owner: str, notify: Notify) -> None:
        try:
            try:
                result = await self._scan(owner, notify)
            except Exception as error:
                logger.warning(f"哔哩哔哩扫码未完成：{type(error).__name__}")
                result = Panel("登录未完成", "请稍后重新申请登录。", ("登录",))
            await notify(result)
        except Exception as error:
            logger.warning(f"哔哩哔哩登录结果回复失败：{type(error).__name__}")
        finally:
            self._active.pop(owner, None)

    async def _scan(self, owner: str, notify: Notify) -> Panel:
        login = self._active[owner]
        async with BilibiliAPI() as api:
            url, key = await api.generate()
            deadline = monotonic() + QR_TIMEOUT
            login.status = "等待扫码。请在哔哩哔哩客户端扫码并确认。"
            await notify(Panel(
                "扫码登录",
                "请用哔哩哔哩客户端扫码并确认，勿转发二维码。\n确认后将自动登录，最多等待 3 分钟。",
                ("状态", "取消"), await asyncio.to_thread(qr_png, url), QR_TIMEOUT,
            ))
            failures = 0
            while monotonic() + POLL_INTERVAL < deadline:
                await asyncio.sleep(POLL_INTERVAL)
                try:
                    state = await api.poll(key)
                except (aiohttp.ClientConnectionError, asyncio.TimeoutError):
                    failures += 1
                    if failures >= 3:
                        raise
                    continue
                failures = 0
                if state == ScanState.EXPIRED:
                    return EXPIRED
                if state == ScanState.SCANNED:
                    login.status = "已扫码，请在哔哩哔哩客户端确认登录。"
                if state == ScanState.CONFIRMED:
                    login.status = "已确认，正在校验登录状态。"
                    _, cookies = await api.verified_account()
                    await self._store.save(owner, cookies)
                    return Panel("登录成功", "现在可以查看本人资料。", ("个人信息", "退出"))
            return EXPIRED
