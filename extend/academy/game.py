import json
import secrets
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from sqlite3 import Connection, Row

from .domain import (
    ABILITIES, ACTION_LIMIT, APPROACHES, APTITUDES, BOARD_OPENS, LEVELS, MAX_ENERGY, OPERATIONS,
    Panel, Request, Week, board_open, contribution, daily_board, phase, recover,
)
from .storage import Store, reward
from .world import advance, boss_summary, event_at, event_clues, settle


MENU = Panel(
    "【御坂系统 · 学园都市】\n科学侧委托、能力测定与联合行动。",
    ("入学", "今日委托", "公共事件", "事件档案", "个人档案", "签到", "能力训练", "能力升级"),
    public=True,
)
BOARD_CLOSED = Panel(f"今日委托将在北京时间 {BOARD_OPENS:%H:%M} 开放。已接取的委托仍可继续。", ("继续委托",))


class Game:
    def __init__(self, directory: Path):
        self.store = Store(directory)

    async def play(self, request: Request, now: datetime) -> Panel:
        return await self.store.run(lambda connection: self._apply(connection, request, now))

    def _apply(self, connection: Connection, request: Request, now: datetime) -> Panel:
        closed = not board_open(now) and request.command.strip().partition(" ")[0] in {"今日委托", "接受委托"}
        if request.receipt:
            cached = connection.execute(
                "SELECT response FROM receipts WHERE id=?", (request.receipt,)
            ).fetchone()
            if cached:
                if closed:
                    return BOARD_CLOSED
                response = json.loads(cached[0])
                return Panel(**{**response, "actions": tuple(response["actions"])})
        result = BOARD_CLOSED if closed else Session(connection, request, now).run()
        if request.receipt:
            connection.execute(
                "INSERT INTO receipts VALUES (?, ?, ?)",
                (request.receipt, json.dumps(asdict(result), ensure_ascii=False), int(now.timestamp())),
            )
        return result


class Session:
    def __init__(self, connection: Connection, request: Request, now: datetime):
        self.db = connection
        self.room = request.group
        self.player_id = request.player
        self.now = now
        self.stamp = int(now.timestamp())
        self.day = now.date().isoformat()
        self.week = Week.current(now).code
        self.command, _, self.argument = request.command.strip().partition(" ")
        self.argument = self.argument.strip()
        self.player = self.db.execute("SELECT * FROM players WHERE id=?", (self.player_id,)).fetchone()

    def run(self) -> Panel:
        if not self.command or self.command in {"帮助", "菜单"}:
            return MENU
        if self.command == "入学":
            return self.enroll()
        if self.command == "公共事件":
            return self.boss()
        if self.command == "事件档案":
            return self.archive()
        if self.command == "今日委托":
            return self.board()
        if self.player is None:
            return Panel("还没登记入学。先进行能力适性测定吧。", ("入学",))
        if self.command in {"个人档案", "个人信息"}:
            return self.profile()
        if self.command == "签到":
            granted = self.grant(f"签到:{self.day}", 20, 80)
            if granted:
                self.touch()
            return Panel("今天的签到：经验 +20，学园币 +80。" if granted else "今天已经签到，奖励已入账。")
        if self.command == "能力训练":
            return self.train()
        if self.command == "能力升级":
            return self.promote()
        if self.command == "接受委托":
            return self.accept()
        if self.command == "继续委托":
            return self.mission_panel(self.active_mission())
        if self.command == "完成委托":
            return self.finish_mission()
        if self.command in OPERATIONS:
            return self.prepare_boss()
        if self.command == "确认作战":
            return self.attack()
        if self.command == "取消作战":
            self.db.execute("DELETE FROM confirmations WHERE room=? AND player=? AND code=?",
                            (self.room, self.player_id, self.argument))
            return Panel("已退出确认，未消耗行动次数。", ("公共事件",))
        if self.command == "余波调查":
            return self.aftermath()
        return Panel("御坂没认出这个操作。输入「御坂系统」查看菜单。")

    def touch(self) -> None:
        self.db.execute(
            "INSERT INTO members VALUES (?, ?, ?) ON CONFLICT(room, player) DO UPDATE SET seen=excluded.seen",
            (self.room, self.player_id, self.stamp),
        )

    def grant(self, reason: str, xp: int, coins: int) -> bool:
        return reward(self.db, self.player_id, reason, xp, coins, self.stamp)

    def enroll(self) -> Panel:
        if self.player is not None:
            return self.profile()
        if self.argument not in APTITUDES:
            return Panel("【入学测定】遇到异常设备，你想先做什么？\n测定结果对应起始能力方向。",
                         tuple(f"入学 {choice}" for choice in APTITUDES))
        ability = APTITUDES.index(self.argument)
        self.db.execute(
            "INSERT INTO players(id, ability, recovered, enrolled) VALUES (?, ?, ?, ?)",
            (self.player_id, ability, self.stamp, self.day),
        )
        self.touch()
        return Panel(f"入学登记完成！适性方向：{ABILITIES[ability]}。当前 LV0，仍可调查与支援。",
                     ("个人档案", "今日委托", "能力训练"))

    def energy(self) -> tuple[int, int]:
        return recover(self.player["energy"], self.player["recovered"], self.stamp)

    def charge(self, cost: int, energy: int, updated: int) -> None:
        self.db.execute(
            "UPDATE players SET energy=?, recovered=? WHERE id=?",
            (energy - cost, updated, self.player_id),
        )

    def profile(self) -> Panel:
        level = self.player["level"]
        target = f" / {LEVELS[level + 1]}" if level + 1 < len(LEVELS) else "（进入应用研究）"
        return Panel(f"【个人档案】\n适性：{ABILITIES[self.player['ability']]}｜LV{level}"
                     f"\n经验 {self.player['xp']}{target}｜学园币 {self.player['coins']}"
                     f"\n体力 {self.energy()[0]} / {MAX_ENERGY}",
                     ("签到", "能力训练", "能力升级"))

    def train(self) -> Panel:
        energy, updated = self.energy()
        if self.db.execute(
            "SELECT 1 FROM rewards WHERE player=? AND reason=?", (self.player_id, f"训练:{self.day}")
        ).fetchone():
            return Panel("今天的训练已经完成，不再消耗体力。")
        if energy < 10:
            return Panel(f"训练需要 10 体力，目前 {energy}。")
        self.grant(f"训练:{self.day}", 20, 30)
        self.charge(10, energy, updated)
        self.touch()
        return Panel(f"训练完成：体力 −10，剩余 {energy - 10}，经验 +20，学园币 +30。")

    def promote(self) -> Panel:
        level = self.player["level"] + 1
        if level >= len(LEVELS):
            return Panel("当前已达到常规开发上限，不能直接升级 LV5。")
        if self.player["xp"] < LEVELS[level]:
            return Panel(f"LV{level} 测定门槛：{LEVELS[level]} 经验；目前 {self.player['xp']}。")
        self.db.execute("UPDATE players SET level=? WHERE id=?", (level, self.player_id))
        return Panel(f"能力测定通过：LV{level}。累计经验不扣除。")

    def load_board(self, day: str) -> list[dict]:
        row = self.db.execute("SELECT content FROM boards WHERE room=? AND day=?", (self.room, day)).fetchone()
        if row:
            return json.loads(row[0])
        board = daily_board(self.room, day)
        self.db.execute("INSERT INTO boards VALUES (?, ?, ?)",
                        (self.room, day, json.dumps(board, ensure_ascii=False)))
        return board

    def board(self) -> Panel:
        lines = ["【御坂网络 · 今日委托】每天可完成一份主要委托，机会最多保留三天。"]
        entries = self.load_board(self.day)
        actions = []
        for number, entry in enumerate(entries, 1):
            lines.append(f"{number}｜{entry['title']}（{entry['cost']} 体力）\n{entry['scene']}")
            actions.append(f"接受委托 {self.day} {number}")
        existing = self.active_mission() if self.player is not None else None
        if existing:
            lines.append("你还有一份未完成的委托。")
            actions.append("继续委托")
        return Panel("\n".join(lines), tuple(actions), public=False)

    def active_mission(self) -> Row | None:
        self.db.execute("DELETE FROM missions WHERE player=? AND approach IS NULL AND board_day<?",
                        (self.player_id, (self.now.date() - timedelta(days=2)).isoformat()))
        return self.db.execute(
            "SELECT * FROM missions WHERE player=? AND approach IS NULL", (self.player_id,)
        ).fetchone()

    def accept(self) -> Panel:
        existing = self.active_mission()
        if existing:
            return self.mission_panel(existing)
        args = self.argument.split()
        if len(args) != 2 or args[0] != self.day or args[1] not in {"1", "2", "3"}:
            return Panel("请从今天的委托面板选择，旧面板不能领取。", ("今日委托",))
        recent_days = ((self.now.date() - timedelta(days=days)).isoformat() for days in (2, 1, 0))
        available = [day for day in recent_days if day >= self.player["enrolled"]]
        used = {row[0] for row in self.db.execute("SELECT day FROM missions WHERE player=? AND day>=?",
                                                  (self.player_id, available[0]))}
        slot = next((day for day in available if day not in used), None)
        if slot is None:
            return Panel("最近三天的主要委托机会已用完。")
        choice = int(args[1]) - 1
        if self.db.execute("SELECT 1 FROM missions WHERE player=? AND room=? AND board_day=? AND choice=?",
                           (self.player_id, self.room, self.day, choice)).fetchone():
            return Panel("这份委托已完成，请换一份。", ("今日委托",))
        entry = self.load_board(self.day)[choice]
        if self.energy()[0] < entry["cost"]:
            return Panel(f"这份委托需要 {entry['cost']} 体力，目前 {self.energy()[0]}。")
        self.db.execute("INSERT INTO missions VALUES (?, ?, ?, ?, ?, ?, NULL)",
                        (self.player_id, slot, self.room, self.day, choice, secrets.token_hex(4)))
        return self.mission_panel(self.active_mission())

    def mission_panel(self, mission: Row | None) -> Panel:
        if mission is None:
            return Panel("没有正在进行的委托。", ("今日委托",))
        if mission["room"] != self.room:
            return Panel("你还有一份在其他群领取的委托，请回原群完成。")
        entry = self.load_board(mission["board_day"])[mission["choice"]]
        return Panel(f"【{entry['title']}】\n{entry['scene']}\n执行消耗 {entry['cost']} 体力。"
                     "可点选行动，也可输入「御坂系统 自由行动 描述」。",
                     tuple(f"完成委托 {mission['code']} {approach}" for approach in APPROACHES))

    def finish_mission(self) -> Panel:
        code, _, approach = self.argument.partition(" ")
        mission = self.active_mission()
        if not mission or mission["room"] != self.room or code != mission["code"] or approach not in APPROACHES:
            return Panel("委托动作已失效，请重新查看当前委托。", ("继续委托",))
        entry = self.load_board(mission["board_day"])[mission["choice"]]
        cost = entry["cost"]
        energy, updated = self.energy()
        if energy < cost:
            return Panel(f"需要 {cost} 体力，目前 {energy}。")
        if approach == "能力辅助" and not self.player["level"]:
            return Panel("LV0 尚不能稳定使用能力，试试现场勘察或设备检测。",
                         tuple(f"完成委托 {code} {item}" for item in APPROACHES[:2]))
        self.charge(cost, energy, updated)
        self.db.execute("UPDATE missions SET approach=? WHERE player=? AND day=?",
                        (approach, self.player_id, mission["day"]))
        self.grant(f"委托:{mission['day']}", 40, 120)
        self.touch()
        event = advance(self.db, self.room, self.now)
        clue = entry["clue"]
        if event["state"] in {"investigating", "active"} and mission["board_day"] >= self.week:
            self.db.execute("INSERT OR IGNORE INTO clues VALUES (?, ?, ?)", (self.room, self.week, clue))
            note = f"\n线索已同步到本群：{clue}。"
        else:
            note = "\n这条调查记录已随委托存档。"
        return Panel(f"委托完成（{approach}）：体力 −{cost}，经验 +40，学园币 +120。{note}",
                     ("公共事件", "个人档案"))

    def boss(self, week: str = "") -> Panel:
        event = event_at(self.db, self.room, week) if week else advance(self.db, self.room, self.now)
        if event is None:
            return Panel("没有这期事件。", ("事件档案",))
        week = event["week"]
        count, points = self.db.execute(
            "SELECT count(DISTINCT player), coalesce(sum(CASE WHEN player=? THEN points ELSE 0 END), 0)"
            " FROM operations WHERE room=? AND week=?", (self.player_id, self.room, week),
        ).fetchone()
        text = boss_summary(event, event_clues(self.db, self.room, week), count, points)
        actions = {"active": OPERATIONS, "investigating": ("今日委托",), "resolved": ("余波调查",)}
        return Panel(text, actions.get(event["state"], ("事件档案",)) if week == self.week else (), image=week)

    def archive(self) -> Panel:
        advance(self.db, self.room, self.now)
        if self.argument:
            return self.boss(self.argument)
        rows = self.db.execute(
            "SELECT week, title, state FROM events WHERE room=? ORDER BY week DESC LIMIT 6", (self.room,)
        ).fetchall()
        states = {"investigating": "调查中", "active": "作战中", "resolved": "已解决", "failed": "未完全解决"}
        text = "\n".join(f"{row['week']}｜{row['title']}｜{states[row['state']]}" for row in rows)
        return Panel(f"【本群事件档案】\n{text}", tuple(f"事件档案 {row['week']}" for row in rows), public=True)

    def turns(self) -> int:
        return self.db.execute("SELECT count(*) FROM operations WHERE room=? AND week=? AND player=?",
                               (self.room, self.week, self.player_id)).fetchone()[0]

    def prepare_boss(self) -> Panel:
        event = advance(self.db, self.room, self.now)
        if event["state"] != "active":
            return self.boss()
        turns = self.turns()
        if turns >= ACTION_LIMIT:
            return Panel("本场作战行动次数已用完。", ("公共事件",))
        stage = phase(event["remaining"], event["total"])
        code = secrets.token_hex(4)
        self.db.execute("INSERT OR REPLACE INTO confirmations VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (self.room, self.player_id, code, self.week, stage, self.command, self.stamp + 60))
        return Panel(f"{self.command}会消耗 1 次本场行动，你还剩 {ACTION_LIMIT - turns} 次。60 秒内确认。",
                     (f"确认作战 {code}", f"取消作战 {code}"))

    def attack(self) -> Panel:
        pending = self.db.execute("SELECT * FROM confirmations WHERE room=? AND player=? AND code=?",
                                  (self.room, self.player_id, self.argument)).fetchone()
        event = advance(self.db, self.room, self.now)
        if not pending or pending["expires"] <= self.stamp or pending["week"] != self.week:
            return Panel("确认已处理或过期，请重新选择作战行动。", ("公共事件",))
        self.db.execute("DELETE FROM confirmations WHERE room=? AND player=?", (self.room, self.player_id))
        if event["state"] != "active" or pending["stage"] != phase(event["remaining"], event["total"]):
            return Panel("战况已变化，未扣除行动次数。", ("公共事件",))
        turns = self.turns()
        if turns >= ACTION_LIMIT:
            return Panel("本场作战行动次数已用完。", ("公共事件",))
        clues = event_clues(self.db, self.room, self.week)
        action = pending["action"]
        points = min(event["remaining"], contribution(action, pending["stage"], clues,
                                                      self.player["level"], self.player["ability"]))
        remaining = event["remaining"] - points
        self.db.execute("INSERT INTO operations VALUES (?, ?, ?, ?, ?, ?)",
                        (self.room, self.week, self.player_id, turns + 1, action, points))
        self.db.execute("UPDATE events SET remaining=? WHERE room=? AND week=?", (remaining, self.room, self.week))
        self.touch()
        daily = self.grant(f"公共行动:{self.day}", 20, 50)
        if not remaining:
            settle(self.db, event, "resolved", self.stamp)
        change = "核心已关闭，已结算参与奖励。" if not remaining else (
            f"进入阶段 {phase(remaining, event['total'])}。"
            if phase(remaining, event["total"]) != pending["stage"] else ""
        )
        bonus = "\n今日首次行动：经验 +20，学园币 +50。" if daily else ""
        return Panel(f"{action}完成：有效贡献 +{points}，目标剩余 {remaining:,}，"
                     f"本场还可行动 {ACTION_LIMIT - turns - 1} 次。{change}{bonus}", ("公共事件",))

    def aftermath(self) -> Panel:
        event = advance(self.db, self.room, self.now)
        if event["state"] != "resolved" or self.turns() or self.stamp >= event["deadline"]:
            return Panel("余波调查只在事件提前解决后、原截止时间前向未参与者开放。")
        given = self.grant(f"boss:{self.room}:{self.week}", 25, 70)
        if given:
            self.touch()
        return Panel("余波报告已归档：经验 +25，学园币 +70。" if given else "余波调查奖励已领取。")
