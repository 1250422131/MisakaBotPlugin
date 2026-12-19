import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from .images import cdn_image_url


BVID = re.compile(r"[Bb][Vv]([A-Za-z0-9]{10})")
NUMBER_ID = re.compile(r"(av|ep|ss)([1-9][0-9]{0,18})", re.ASCII | re.IGNORECASE)
SHORT_CODE = re.compile(r"[A-Za-z0-9]{6,32}")
SHARE = re.compile(r"【[^\n]+】\s*(?:[-—]?哔哩哔哩\s*)?(\S+)")


@dataclass(frozen=True)
class VideoId:
    key: Literal["bvid", "aid", "ep_id", "season_id"]
    value: str
    page: int = 1

    @classmethod
    def parse(cls, text: str, page: int = 1) -> "VideoId | None":
        if match := BVID.fullmatch(text):
            return cls("bvid", f"BV{match[1]}", page)
        if (match := NUMBER_ID.fullmatch(text)) and int(match[2]) <= 2**63 - 1:
            if match[1].lower() == "av":
                return cls("aid", match[2], page)
            return cls("ep_id" if match[1].lower() == "ep" else "season_id", match[2])
        return None


@dataclass(frozen=True)
class ShortLink:
    host: str
    code: str

    def __post_init__(self) -> None:
        if self.host not in {"b23.tv", "bili2233.cn"} or not SHORT_CODE.fullmatch(self.code):
            raise ValueError("短链接格式无效")


VideoSource = VideoId | ShortLink


def parse_video_url(url: str) -> VideoSource | None:
    if not url or len(url) > 4096 or any(char.isspace() or ord(char) < 32 for char in url):
        return None
    try:
        has_scheme = url.lower().startswith(("http://", "https://", "//"))
        parsed = urlsplit(url if has_scheme else f"//{url}")
        host = parsed.netloc.lower()
        path = parsed.path.removesuffix("/")
        if host in {"www.bilibili.com", "m.bilibili.com", "bilibili.com"}:
            if path.startswith("/bangumi/play/"):
                source = VideoId.parse(path.removeprefix("/bangumi/play/"))
                return source if source and source.key in {"ep_id", "season_id"} else None
            if path.startswith("/video/"):
                pages = parse_qs(parsed.query, keep_blank_values=True).get("p", ["1"])
                if len(pages) != 1 or not re.fullmatch(r"[1-9][0-9]{0,4}", pages[0]):
                    return None
                source = VideoId.parse(path.removeprefix("/video/"), int(pages[0]))
                return source if source and source.key in {"aid", "bvid"} else None
            return None
        return ShortLink(host, path.removeprefix("/"))
    except ValueError:
        return None


def parse_video(text: str) -> VideoSource | None:
    text = text.strip()
    if not text or len(text) > 4096:
        return None
    if "/" not in text:
        return VideoId.parse(text)
    if match := SHARE.fullmatch(text):
        return parse_video_url(match[1])
    return parse_video_url(text)


def duration_text(seconds: object) -> str:
    if type(seconds) is not int or seconds < 0:
        return "—"
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def render_video(video: dict) -> tuple[str, str | None, str]:
    title = " ".join(video["title"].split())[:160]
    author = " ".join(str((video.get("owner") or {}).get("name") or "未知").split())[:64]
    stats = video.get("stat") or {}
    lines = [
        title,
        f"UP主：{author}  ·  时长：{duration_text(video.get('duration'))}",
        f"{video['bvid']}  ·  av{video['aid']}",
        f"播放：{stats.get('view', '—')}  ·  弹幕：{stats.get('danmaku', '—')}",
        f"点赞：{stats.get('like', '—')}  ·  投币：{stats.get('coin', '—')}  ·  收藏：{stats.get('favorite', '—')}",
    ]
    url = video_url(video["bvid"])
    return "\n".join(lines), cdn_image_url(video.get("pic")), url


def video_url(bvid: str, page: int = 1) -> str:
    url = f"https://www.bilibili.com/video/{bvid}/"
    return f"{url}?p={page}" if page > 1 else url
