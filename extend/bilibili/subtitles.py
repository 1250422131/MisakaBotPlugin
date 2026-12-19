import re
from dataclasses import dataclass
from urllib.parse import urlsplit


MAX_SECTIONS = 80
SECTION_CHARS = 150


@dataclass(frozen=True)
class SubtitleTrack:
    url: str
    automatic: bool


@dataclass(frozen=True)
class Transcript:
    sections: list[tuple[int, str]]
    sampled: bool
    automatic: bool


def video_part(video: dict, page: int) -> tuple[int, str] | None:
    pages = video.get("pages")
    if isinstance(pages, list) and pages:
        part = next((item for item in pages if isinstance(item, dict) and item.get("page") == page), None)
    else:
        part = video if page == 1 else None
    if not part or type(part.get("cid")) is not int or part["cid"] <= 0:
        return None
    title = " ".join(video["title"].split())[:160]
    if isinstance(pages, list) and len(pages) > 1:
        name = " ".join(str(part.get("part") or "").split())[:80]
        title = f"{title} · P{page} {name}".strip()
    return part["cid"], title


def _subtitle_url(value: object) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    try:
        parsed = urlsplit(f"https:{value}" if value.startswith("//") else value)
    except ValueError:
        return None
    if parsed.scheme not in {"https", "http"} or not parsed.path:
        return None
    if not re.fullmatch(r"(?:[a-z0-9-]+\.)+hdslb\.com|(?:ai)?subtitle\.bilibili\.com", parsed.netloc.lower()):
        return None
    return parsed._replace(scheme="https", fragment="").geturl()


def chinese_track(subtitle: dict) -> SubtitleTrack | None:
    candidates = []
    for item in subtitle.get("subtitles") or subtitle.get("list") or []:
        if not isinstance(item, dict):
            continue
        language = str(item.get("lan", "")).lower().replace("_", "-")
        code = language.removeprefix("ai-")
        if code != "zh" and not code.startswith("zh-"):
            continue
        url = _subtitle_url(item.get("subtitle_url")) or _subtitle_url(item.get("subtitle_url_v2"))
        if not url:
            continue
        automatic = language.startswith("ai-") or item.get("ai_type", 0) not in (None, 0, "0")
        traditional = code.startswith(("zh-hant", "zh-tw", "zh-hk", "zh-mo"))
        candidates.append(((automatic, traditional), SubtitleTrack(url, automatic)))
    return min(candidates, key=lambda entry: entry[0])[1] if candidates else None


def build_transcript(body: list, automatic: bool) -> Transcript | None:
    sections: list[tuple[int, str]] = []
    for item in body:
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            continue
        start = item.get("from")
        if type(start) not in (int, float) or not 0 <= start < 10**7:
            continue
        text = " ".join(item["content"].split())
        if not text:
            continue
        if sections:
            previous, content = sections[-1]
            if 0 <= start - previous < 30 and len(content) + len(text) < SECTION_CHARS:
                sections[-1] = (previous, f"{content} {text}")
                continue
        for offset in range(0, len(text), SECTION_CHARS):
            sections.append((int(start), text[offset:offset + SECTION_CHARS]))
    if not sections:
        return None
    sampled = len(sections) > MAX_SECTIONS
    if sampled:
        last = len(sections) - 1
        sections = [sections[index * last // (MAX_SECTIONS - 1)] for index in range(MAX_SECTIONS)]
    return Transcript(sections, sampled, automatic)
