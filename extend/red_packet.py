from astrbot.api.event import AstrMessageEvent, MessageChain


def check_red_packet(guess: str, answer: str) -> str:
    if not answer.strip():
        return "红包口令验证暂未开启。"
    if not guess.strip():
        return "请发送「/红包口令 你的答案」，只填写本次活动的口令。"
    if guess.strip() == answer.strip():
        return "口令正确！快去支付宝输入刚才的口令领取红包吧。"
    return "口令不对，再猜猜吧！在这里验证不会消耗支付宝的尝试次数。"


async def handle_red_packet(event: AstrMessageEvent, guess: str, answer: str) -> None:
    event.stop_event()
    if not event.is_private_chat() or event.get_group_id():
        message = "请私信我发送「/红包口令 你的答案」，别把答案发到群里哦。"
    else:
        message = check_red_packet(guess, answer)
    await event.send(MessageChain().message(message))
