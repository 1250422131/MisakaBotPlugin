from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit


SHANGHAI = timezone(timedelta(hours=8))


def _text(value: object) -> str:
    return " ".join(str(value).split())[:160] if value is not None else ""


def _experience(level: dict) -> str:
    target = level.get("next_exp")
    if target == "--" or level.get("current_level") == 6:
        return "已满级"
    try:
        remaining = int(target) - int(level.get("current_exp"))
    except (TypeError, ValueError):
        return "暂无经验数据"
    return f"距升级还差 {max(remaining, 0)} 经验"


def _membership(basic: dict) -> str:
    vip = basic.get("vip") or {}
    status = vip.get("status", basic.get("vipStatus"))
    if status != 1:
        return "未开通" if status == 0 else "暂无数据"
    kind = vip.get("type", basic.get("vipType"))
    label = (vip.get("label") or {}).get("text") or {1: "月度大会员", 2: "年度大会员"}.get(kind, "大会员")
    due = vip.get("due_date", basic.get("vipDueDate"))
    if isinstance(due, int) and 0 < due < 253402214400000:
        return f"{label}（至 {datetime.fromtimestamp(due / 1000, SHANGHAI):%Y-%m-%d}）"
    return label


def _birthday(value: object) -> str:
    text = _text(value)
    if not text or text == "0000-00-00":
        return "未设置"
    try:
        seconds = int(text)
    except ValueError:
        return text
    if seconds == 0:
        return "未设置"
    try:
        return datetime.fromtimestamp(seconds, SHANGHAI).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return "未设置"


def _avatar_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme in {"http", "https"}
            and parsed.hostname and parsed.hostname.endswith(".hdslb.com")
            and parsed.username is None and parsed.port in {None, 443}
            and parsed.path
        ):
            return parsed._replace(scheme="https").geturl()
    except ValueError:
        return None
    return None


def render_public_card(card: dict) -> tuple[str, str | None]:
    level = card.get("level_info") or {}
    lines = [
        f"{_text(card['name'])}  ·  UID {card['mid']}",
        f"LV{level.get('current_level', '—')}  ·  性别：{_text(card.get('sex')) or '保密'}",
        f"粉丝：{card.get('fans', '—')}  ·  关注：{card.get('attention', '—')}",
        f"签名：{_text(card.get('sign')) or '未设置'}",
    ]
    return "\n".join(lines), _avatar_url(card.get("face"))


def render_profile(basic: dict, details: dict | None) -> tuple[str, str | None]:
    level = basic.get("level_info") or {}
    lines = [
        f"{_text(basic.get('uname'))}  ·  UID {basic['mid']}",
        f"LV{level.get('current_level', '—')}  ·  {_experience(level)}",
        f"硬币：{basic.get('money', '—')}",
        f"大会员：{_membership(basic)}",
    ]
    if details is None:
        lines.append("暂时无法获取空间资料。")
    else:
        birthday = _birthday(details.get("birthday"))
        lines.extend([
            f"性别：{_text(details.get('sex')) or '保密'}  ·  生日：{birthday}",
            f"签名：{_text(details.get('sign')) or '未设置'}",
        ])
    return "\n".join(lines), _avatar_url(basic.get("face"))
