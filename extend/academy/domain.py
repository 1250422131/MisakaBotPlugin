import hashlib
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


SHANGHAI = ZoneInfo("Asia/Shanghai")
BOARD_OPENS = time(10)
LEVELS = (0, 200, 700, 2000, 5000)
ABILITIES = ("电磁干涉", "热量操纵", "空间感知", "气流操纵", "念动力", "演算强化")
APTITUDES = ("测量电流", "寻找热源", "还原轨迹", "检查通风", "移开障碍", "比对日志")
CLUES = ("异常频率", "巡逻记录", "内部地图", "备用电源")
APPROACHES = ("现场勘察", "设备检测", "能力辅助")
OPERATIONS = ("进攻", "调查", "支援")
MAX_ENERGY = 120
ACTION_LIMIT = 4
RECOVERY_SECONDS = 600
INCIDENTS = (
    ("失控的演算核心", "第十七学区", "停电后，实验楼的防御设备仍在自行运转。"),
    ("逆行的轨道检测车", "第七学区", "一列无人检测车在封闭轨道反复折返。"),
    ("过载的人工气流塔", "第十八学区", "无风的午后，观测塔附近的树叶却在向上飘。"),
    ("失联的救援机群", "第十学区", "废弃训练场不断传来早已结束的求救信号。"),
)
REPORTS = (
    ("不肯熄灭的指示灯", "控制箱断电后仍在闪烁，记录它的节奏。"),
    ("绕路的清扫车", "三台清扫车都避开了同一块地砖，检查原因。"),
    ("晚了七秒的时钟", "校门口的电子钟反复跳回同一刻，比对时间源。"),
    ("消失的巡逻路线", "地图上出现了一段空白，核对附近路标。"),
    ("地底的回声", "维护井传出有规律的嗡鸣，采集声纹。"),
    ("发热的储物柜", "空置的储物柜温度持续上升，排查热源。"),
    ("无人签收的包裹", "配送无人机带回了一枚旧传感器，查明来源。"),
)


def key_for(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Request:
    group: str
    player: str
    receipt: str
    command: str


@dataclass(frozen=True)
class Panel:
    text: str
    actions: tuple[str, ...] = ()
    public: bool = False
    image: str = ""


@dataclass(frozen=True)
class Week:
    start: date

    @classmethod
    def current(cls, now: datetime) -> "Week":
        return cls(now.date() - timedelta(days=now.weekday()))

    @property
    def code(self) -> str:
        return self.start.isoformat()

    @property
    def opens(self) -> datetime:
        return datetime.combine(self.start + timedelta(days=4), time(18), SHANGHAI)

    @property
    def closes(self) -> datetime:
        return datetime.combine(self.start + timedelta(days=6), time(22), SHANGHAI)


def recover(energy: int, updated: int, now: int) -> tuple[int, int]:
    ticks = max(0, now - updated) // RECOVERY_SECONDS
    energy = min(MAX_ENERGY, energy + ticks)
    return energy, now if energy == MAX_ENERGY else updated + ticks * RECOVERY_SECONDS


def board_open(now: datetime, day: str | None = None) -> bool:
    return now.time() >= BOARD_OPENS and (day is None or now.date().isoformat() == day)


def daily_board(group: str, day: str) -> list[dict]:
    rng = random.Random(key_for(group, day))
    clues = rng.sample(CLUES, 3)
    return [
        {"title": title, "scene": scene, "cost": rng.randint(10, 15), "clue": clue}
        for (title, scene), clue in zip(rng.sample(REPORTS, 3), clues)
    ]


def phase(remaining: int, total: int) -> int:
    return 1 + int(remaining * 100 <= total * 70) + int(remaining * 100 <= total * 35)


def effective_hp(active: int) -> int:
    return max(1, round(active * 0.6)) * ACTION_LIMIT * 500


def contribution(action: str, stage: int, clues: set[str], level: int, ability: int) -> int:
    preferred = ("进攻", "调查", "支援")[stage - 1]
    specialty = ("进攻", "进攻", "调查", "支援", "支援", "调查")[ability]
    bonus = 30 if level and action == specialty else 0
    if action == "调查" and "内部地图" in clues:
        bonus += 80
    if action == "支援" and "备用电源" in clues:
        bonus += 80
    return 500 + 10 * level + 10 * len(clues) + bonus + (60 if action == preferred else 0)
