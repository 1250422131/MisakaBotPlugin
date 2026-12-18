import secrets

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent


OFFICIAL_PLATFORMS = {"qq_official", "qq_official_webhook"}


def explicitly_rejected(error: Exception) -> bool:
    status = getattr(error, "status", None) or getattr(error, "status_code", None)
    if status in (400, 403, 422) or type(error).__name__ == "ForbiddenError":
        return True
    return any(word in str(error).lower() for word in (
        "不允许发送", "无权限", "无该权限", "模板不存在", "按钮权限", "invalid keyboard",
    ))


async def try_reply_group_template(
    event: AstrMessageEvent, keyboard_id: str, text: str
) -> bool:
    """仅补充 AstrBot ActionRow 尚不能表达的官方审核模板。False 表示可安全走普通回复。"""
    if event.get_platform_name() not in OFFICIAL_PLATFORMS or not event.get_group_id():
        return False
    if not keyboard_id.strip():
        return False
    source = getattr(event.message_obj, "raw_message", None)
    group = getattr(source, "group_openid", None)
    api = getattr(getattr(event, "bot", None), "api", None)
    send = getattr(api, "post_group_message", None)
    if not group or str(group) != str(event.get_group_id()) or not callable(send):
        return False

    if event.get_button_interaction() is not None:
        reference = {"event_id": getattr(source, "event_id", None)}
    else:
        reference = {"msg_id": event.message_obj.message_id}
    if not all(reference.values()):
        return False
    try:
        await send(
            group_openid=group,
            msg_type=2,
            msg_seq=secrets.randbelow(10000) + 1,
            markdown={"content": text},
            keyboard={"id": keyboard_id.strip()},
            **reference,
        )
    except Exception as error:
        if not explicitly_rejected(error):
            raise
        logger.warning("QQ 官方群模板被拒绝，回退到文字回复")
        return False
    return True
