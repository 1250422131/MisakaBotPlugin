import asyncio
import json
from enum import IntEnum
from urllib.parse import urlsplit

import aiohttp
from yarl import URL

from .subtitles import SubtitleTrack, Transcript, build_transcript, chinese_track
from .video import ShortLink, VideoId, parse_video_url


PASSPORT = "https://passport.bilibili.com/x/passport-login/web/qrcode"
API = "https://api.bilibili.com"
NAV = f"{API}/x/web-interface/nav"
CARD = f"{API}/x/web-interface/card"
VIEW = f"{API}/x/web-interface/view"
PLAYER = f"{API}/x/player/v2"
MAX_SUBTITLE_BYTES = 2 * 1024 * 1024
COOKIE_NAMES = {"SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid", "buvid3", "buvid4"}


class ScanState(IntEnum):
    WAITING = 86101
    SCANNED = 86090
    EXPIRED = 86038
    CONFIRMED = 0


class BilibiliError(Exception):
    def __init__(self, message: str = "", *, code: int | None = None):
        super().__init__(message)
        self.code = code


class SessionExpired(BilibiliError):
    pass


class UserNotFound(BilibiliError):
    pass


class VideoUnavailable(BilibiliError):
    pass


class SubtitleLoginRequired(BilibiliError):
    pass


class BilibiliAPI:
    def __init__(self, cookies: dict[str, str] | None = None):
        cookie_jar = aiohttp.CookieJar()
        if cookies:
            cookie_jar.update_cookies(cookies, URL(API))
        self._session = aiohttp.ClientSession(
            cookie_jar=cookie_jar,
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
            if url == VIEW and body.get("code") in (-404, 62002, 62004):
                raise VideoUnavailable()
            code = body.get("code")
            if code != 0 or not isinstance(body.get("data"), dict):
                raise BilibiliError("接口返回失败", code=code if type(code) is int else None)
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

    async def resolve_video(self, source: ShortLink | VideoId) -> VideoId:
        visited: set[ShortLink] = set()
        while isinstance(source, ShortLink):
            if source in visited or len(visited) >= 2:
                raise VideoUnavailable()
            visited.add(source)
            url = f"https://{source.host}/{source.code}"
            async with self._session.get(url, allow_redirects=False) as response:
                if response.status == 404:
                    raise VideoUnavailable()
                response.raise_for_status()
                if response.status not in {301, 302, 303, 307, 308}:
                    raise VideoUnavailable()
                target = parse_video_url(response.headers.get("Location", ""))
            if target is None:
                raise VideoUnavailable()
            source = target
        return source

    async def video_detail(self, video_id: VideoId) -> dict:
        if video_id.key not in {"bvid", "aid"}:
            raise VideoUnavailable()
        data = await self._get(VIEW, **{video_id.key: video_id.value})
        bvid, aid = data.get("bvid"), data.get("aid")
        if (
            not isinstance(bvid, str) or VideoId.parse(bvid) != VideoId("bvid", bvid)
            or type(aid) is not int or not 0 < aid <= 2**63 - 1
            or str(data[video_id.key]) != video_id.value
        ):
            raise BilibiliError("视频编号与查询不符")
        if not isinstance(data.get("title"), str) or not data["title"].strip():
            raise BilibiliError("视频缺少标题")
        return data

    async def subtitle_track(self, video: dict, cid: int) -> SubtitleTrack | None:
        player = await self._get(PLAYER, aid=str(video["aid"]), cid=str(cid))
        if player.get("aid") != video["aid"] or player.get("cid") != cid:
            raise BilibiliError("播放器返回的分 P 与查询不符")
        track = chinese_track(player.get("subtitle") or {})
        if not track and cid == video.get("cid"):
            track = chinese_track(video.get("subtitle") or {})
        if not track and player.get("need_login_subtitle") is True and not player.get("login_mid"):
            raise SubtitleLoginRequired()
        return track

    @classmethod
    async def transcript(cls, track: SubtitleTrack) -> Transcript | None:
        async with cls() as guest:
            async with guest._session.get(track.url, allow_redirects=False) as response:
                response.raise_for_status()
                if response.status != 200:
                    raise BilibiliError("字幕文件不可用")
                content = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(content) + len(chunk) > MAX_SUBTITLE_BYTES:
                        raise BilibiliError("字幕文件过大")
                    content.extend(chunk)
        document = json.loads(content)
        if not isinstance(document, dict) or not isinstance(document.get("body"), list):
            raise BilibiliError("字幕文件格式异常")
        return build_transcript(document["body"], track.automatic)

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
