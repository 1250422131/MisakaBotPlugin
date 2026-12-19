import asyncio
import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from sqlite3 import Connection

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Context, StarTools

from ..qq_official_compat import OFFICIAL_PLATFORMS
from .content import Content
from .delivery import PLATFORMS, Delivery, Room, addressed, read_rooms
from .domain import APPROACHES, SHANGHAI, Panel, Request, Week, board_open, daily_board, key_for
from .game import BOARD_CLOSED, Game
from .qq_button_guard import QQButtonGuard
from .world import advance


JOB_NAME = "misaka_academy_world_tick"


class Academy:
    def __init__(self, context: Context, config: Mapping[str, object], plugin_name: str):
        self.context = context
        self.config = config
        self.plugin_name = plugin_name
        self.rooms = read_rooms(config.get("academy_groups"))
        self.enabled = config.get("academy_enabled") is True and bool(self.rooms)
        self.notify = config.get("academy_notify_enabled") is True
        self.delivery = Delivery(config)
        self._qq_button_guard: QQButtonGuard | None = None
        self.game: Game | None = None
        self.content: Content | None = None
        self.job_id: str | None = None
        self.task: asyncio.Task | None = None
        self.media_tasks: set[asyncio.Task] = set()
        self.generation_slot = asyncio.Semaphore(1)
        self.image_slot = asyncio.Semaphore(1)

    async def start(self) -> None:
        self._qq_button_guard = QQButtonGuard(self.context, self.rooms, self.delivery)
        self.refresh_platforms()
        if not self.enabled:
            return
        try:
            await self._start()
        except Exception as error:
            self.game = self.content = None
            logger.error(f"御坂系统未能启动：{type(error).__name__}，其他功能不受影响")

    def refresh_platforms(self) -> None:
        if self._qq_button_guard is not None:
            self._qq_button_guard.refresh()

    async def _start(self) -> None:
        directory = StarTools.get_data_dir(self.plugin_name) / "academy"
        self.game = Game(directory)
        self.content = Content(self.context, self.config, directory)
        await asyncio.to_thread(self.game.store.initialize)
        cron = self.context.cron_manager
        for job in await cron.list_jobs(job_type="basic"):
            if job.name == JOB_NAME:
                await cron.delete_job(job.job_id)
        job = await cron.add_basic_job(name=JOB_NAME, cron_expression="*/10 * * * *", handler=self.tick,
                                       description="御坂系统委托与公共事件", timezone="Asia/Shanghai")
        self.job_id = job.job_id
        await self.tick()

    async def stop(self) -> None:
        if self._qq_button_guard is not None:
            self._qq_button_guard.stop()
            self._qq_button_guard = None
        if self.job_id:
            await self.context.cron_manager.delete_job(self.job_id)
            self.job_id = None
        tasks = list(self.media_tasks)
        if self.task is not None:
            tasks.append(self.task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.task = None
        self.media_tasks.clear()

    async def tick(self) -> None:
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.scan())

    async def handle(self, event: AstrMessageEvent, command: str = "", *, button: bool = False) -> None:
        try:
            await self._handle(event, command, button=button)
        except Exception as error:
            logger.warning(f"学园都市请求未完成：{type(error).__name__}")

    async def _handle(self, event: AstrMessageEvent, command: str, *, button: bool) -> None:
        game = self.game
        content = self.content
        group_id = event.get_group_id()
        platform_name = event.get_platform_name()
        if not game or not content or not group_id or platform_name not in PLATFORMS:
            return
        room = Room(event.get_platform_id(), str(group_id))
        sender = event.get_sender_id()
        if room not in self.rooms or not sender:
            return
        player = key_for(room.platform_id, str(sender))
        if button:
            selected = self.delivery.action(event, room, player)
            if selected is None:
                event.stop_event()
                if platform_name not in OFFICIAL_PLATFORMS:
                    await event.send(addressed(event, "这是其他人的选项，或已失效。请重新打开御坂系统。")
                                     .use_markdown(False))
                return
            command, message_id = selected
        else:
            message_id = event.message_obj.message_id
        event.stop_event()
        now = datetime.now(SHANGHAI)
        if len(command) > 220:
            await self.delivery.reply(event, room, player, Panel("内容太长，请简短描述。"))
            return
        verb, _, argument = command.strip().partition(" ")
        if verb == "事件插图":
            path = content.image_path(room.key, argument)
            if path:
                message = addressed(event, "事件插图", Image.fromFileSystem(str(path)))
            else:
                message = addressed(event, "这期暂无插图。")
            await event.send(message.use_markdown(False))
            return
        if verb == "自由行动":
            panel = await game.play(Request(room.key, player, "", "继续委托"), now)
            choices = tuple(action for action in panel.actions if action.startswith("完成委托 "))
            if choices and content.ai and not self.generation_slot.locked():
                allowed = tuple(action.rsplit(" ", 1)[-1] for action in choices if action.rsplit(" ", 1)[-1] in APPROACHES)
                async with self.generation_slot:
                    approach = await content.interpret(event.unified_msg_origin, argument, allowed)
                choice = next((action for action in choices if action.endswith(" " + approach)), "")
                if choice:
                    panel = replace(panel, text=f"御坂理解为「{approach}」。确认后才消耗体力。\n{panel.text}",
                                    actions=(choice, "继续委托"))
            await self.delivery.reply(event, room, player, panel)
            return
        receipt = key_for(room.key, player, "button" if button else "message", str(message_id)) if message_id else ""
        if not receipt:
            await self.delivery.reply(event, room, player, Panel("缺少消息标识，无法安全处理，请重发。"))
            return
        panel = await game.play(Request(room.key, player, receipt, command), now)
        if verb == "今日委托" and not board_open(datetime.now(SHANGHAI), now.date().isoformat()):
            panel = BOARD_CLOSED
        if panel.image and content.image_path(room.key, panel.image):
            panel = replace(panel, actions=(*panel.actions, f"事件插图 {panel.image}"))
        await self.delivery.reply(event, room, player, panel)

    async def scan(self) -> None:
        if not self.game or not self.content:
            return
        now = datetime.now(SHANGHAI)
        for room in sorted(self.rooms, key=lambda item: (item.platform_id, item.group_id)):
            try:
                platform = self.context.get_platform_inst(room.platform_id)
                can_send = platform is not None and platform.meta().name in PLATFORMS
                plans = await self.game.store.run(lambda connection: self._plans(connection, room, now, can_send))
                await self._execute_plans(room, plans)
            except Exception as error:
                logger.warning(f"学园都市调度未完成：{type(error).__name__}")
        await asyncio.to_thread(self._prune_cache, now.timestamp())

    def _plans(self, connection: Connection, room: Room, now: datetime, can_send: bool) -> dict:
        event = dict(advance(connection, room.key, now))
        stamp = int(now.timestamp())
        midnight = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        day = now.date().isoformat()
        event["day"] = day
        has_players = connection.execute("SELECT 1 FROM members WHERE room=? AND seen>=? LIMIT 1",
                                         (room.key, stamp - 14 * 86400)).fetchone()
        plans = {"event": event}
        if not has_players:
            return plans
        if (self.content.ai and board_open(now)
                and not connection.execute("SELECT 1 FROM boards WHERE room=? AND day=?", (room.key, day)).fetchone()
                and claim(connection, room.key, "board", day, stamp)):
            boards = connection.execute("SELECT content FROM boards WHERE room=? ORDER BY day DESC LIMIT 3", (room.key,))
            plans["recent"] = [entry["title"] for row in boards for entry in json.loads(row[0])]
        if self.content.images and event["state"] == "active":
            used = connection.execute("SELECT count(*) FROM jobs WHERE kind='art' AND created>=?", (midnight,)).fetchone()[0]
            plans["art"] = used < 3 and claim(connection, room.key, "art", event["week"], stamp)
        week = Week.current(now)
        if (self.notify and can_send and event["state"] == "active"
                and week.opens <= now < week.opens + timedelta(minutes=30)
                and claim(connection, room.key, "notice", event["week"], stamp)):
            plans["notice"] = True
        return plans

    async def _execute_plans(self, room: Room, plans: dict) -> None:
        event = plans["event"]
        if plans.get("notice"):
            text = (f"【御坂网络 · 公共事件】{event['title']}已开启。"
                    "\n北京时间周日 22:00 截止。发送「御坂系统 公共事件」查看战况。")
            await self.context.send_message(room.session, MessageChain([Plain(text)]).use_markdown(False))
        if "recent" in plans or plans.get("art"):
            task = asyncio.create_task(self._generate(room, plans))
            self.media_tasks.add(task)
            task.add_done_callback(self.media_tasks.discard)

    async def _generate(self, room: Room, plans: dict) -> None:
        event = plans["event"]
        try:
            if "recent" in plans:
                async with self.generation_slot:
                    await self._generate_board(room, event, plans["recent"])
            if plans.get("art"):
                async with self.image_slot:
                    await self.content.illustrate(room.key, event)
        except Exception as error:
            logger.info(f"学园都市内容生成未完成：{type(error).__name__}")

    async def _generate_board(self, room: Room, event: dict, recent: list[str]) -> None:
        day = event["day"]
        if not board_open(datetime.now(SHANGHAI), day):
            return
        generated = await self.content.board(str(room.session), daily_board(room.key, day), event, recent)

        def save(connection: Connection) -> None:
            if board_open(datetime.now(SHANGHAI), day):
                connection.execute("INSERT OR IGNORE INTO boards VALUES (?, ?, ?)",
                                   (room.key, day, json.dumps(generated, ensure_ascii=False)))

        await self.game.store.run(save)

    def _prune_cache(self, stamp: float) -> None:
        try:
            for path in self.content.cache.glob("*.png"):
                if path.stat().st_mtime < stamp - 30 * 86400:
                    path.unlink(missing_ok=True)
        except OSError as error:
            logger.info(f"学园都市插图缓存未能清理：{type(error).__name__}")


def claim(connection: Connection, room: str, kind: str, slot: str, stamp: int) -> bool:
    return bool(connection.execute("INSERT OR IGNORE INTO jobs VALUES (?, ?, ?, ?)",
                                   (room, kind, slot, stamp)).rowcount)
