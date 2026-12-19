import asyncio
from enum import IntEnum
from urllib.parse import urlsplit

import aiohttp
from yarl import URL


PASSPORT = "https://passport.bilibili.com/x/passport-login/web/qrcode"
API = "https://api.bilibili.com"
NAV = f"{API}/x/web-interface/nav"
CARD = f"{API}/x/web-interface/card"
COOKIE_NAMES = {"SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid", "buvid3", "buvid4"}


class ScanState(IntEnum):
    WAITING = 86101
    SCANNED = 86090
    EXPIRED = 86038
    CONFIRMED = 0


class BilibiliError(Exception):
    pass


class SessionExpired(BilibiliError):
    pass


class UserNotFound(BilibiliError):
    pass


class BilibiliAPI:
    def __init__(self, cookies: dict[str, str] | None = None):
        self._session = aiohttp.ClientSession(
            cookies=cookies,
            timeout=aiohttp.ClientTimeout(total=10),
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/140.0",
                "Referer": "https://www.bilibili.com/",
            },
        )

    async def __aenter__(self) -> "BilibiliAPI":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self._session.close()

    async def _get(self, url: str, **params: str) -> dict:
        async with self._session.get(url, params=params, allow_redirects=False) as response:
            response.raise_for_status()
            if response.status != 200:
                raise BilibiliError("响应状态异常")
            body = await response.json()
            if not isinstance(body, dict):
                raise BilibiliError("接口响应无效")
            if body.get("code") == -101:
                raise SessionExpired()
            if url == CARD and body.get("code") in (-404, -626):
                raise UserNotFound()
            if body.get("code") != 0 or not isinstance(body.get("data"), dict):
                raise BilibiliError("接口返回失败")
            return body["data"]

    @classmethod
    async def public_card(cls, mid: int) -> dict:
        async with cls() as guest:
            spi = await guest._get(f"{API}/x/frontend/finger/spi")
            cookies = {"buvid3": spi.get("b_3"), "buvid4": spi.get("b_4")}
            if not all(isinstance(value, str) and value for value in cookies.values()):
                raise BilibiliError("游客会话不可用")
            guest._session.cookie_jar.update_cookies(cookies, URL(API))
            data = await guest._get(CARD, mid=str(mid))
        card = data.get("card")
        if not isinstance(card, dict) or str(card.get("mid")) != str(mid):
            raise BilibiliError("公开名片与查询 UID 不符")
        if not isinstance(card.get("name"), str) or not card["name"].strip():
            raise BilibiliError("公开名片缺少昵称")
        return card

    async def generate(self) -> tuple[str, str]:
        data = await self._get(f"{PASSPORT}/generate", source="main-fe-header")
        url, key = data.get("url"), data.get("qrcode_key")
        if not isinstance(url, str) or not isinstance(key, str) or not key:
            raise BilibiliError("二维码响应不完整")
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
            raise BilibiliError("二维码链接无效")
        return url, key

    async def poll(self, key: str) -> ScanState:
        data = await self._get(f"{PASSPORT}/poll", qrcode_key=key)
        if type(data.get("code")) is not int:
            raise BilibiliError("扫码状态无效")
        return ScanState(data["code"])

    async def verified_account(self) -> tuple[dict, dict[str, str]]:
        data = await self._get(NAV)
        if data.get("isLogin") is False:
            raise SessionExpired()
        if data.get("isLogin") is not True or type(data.get("mid")) is not int or data["mid"] <= 0:
            raise BilibiliError("登录信息无效")
        jar = self._session.cookie_jar.filter_cookies(URL(NAV))
        cookies = {name: item.value for name, item in jar.items() if name in COOKIE_NAMES and item.value}
        if not cookies.get("SESSDATA") or cookies.get("DedeUserID", str(data["mid"])) != str(data["mid"]):
            raise BilibiliError("会话校验失败")
        return data, cookies

    async def details(self, mid: int) -> dict | None:
        try:
            details = await self._get(f"{API}/x/space/myinfo")
        except (BilibiliError, aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None
        return details if details.get("mid") == mid else None
