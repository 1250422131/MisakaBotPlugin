from datetime import datetime, timedelta
from sqlite3 import Connection, Row

from .domain import CLUES, INCIDENTS, Week, effective_hp, phase
from .storage import reward


def event_at(connection: Connection, room: str, week: str) -> Row | None:
    return connection.execute(
        "SELECT * FROM events WHERE room=? AND week=?", (room, week)
    ).fetchone()


def event_clues(connection: Connection, room: str, week: str) -> set[str]:
    return {row[0] for row in connection.execute(
        "SELECT name FROM clues WHERE room=? AND week=?", (room, week)
    )}


def settle(connection: Connection, event: Row, state: str, stamp: int) -> None:
    room, week = event["room"], event["week"]
    changed = connection.execute(
        "UPDATE events SET state=? WHERE room=? AND week=? AND state='active'",
        (state, room, week),
    ).rowcount
    if not changed:
        return
    for row in connection.execute(
        "SELECT player, sum(points) AS score FROM operations WHERE room=? AND week=? GROUP BY player",
        (room, week),
    ):
        xp, coins = (60, 150) if state == "resolved" else (25, 70)
        if row["score"] >= 1000:
            xp, coins = xp + 20, coins + 50
        reward(connection, row["player"], f"boss:{room}:{week}", xp, coins, stamp)


def advance(connection: Connection, room: str, now: datetime) -> Row:
    week = Week.current(now)
    stamp = int(now.timestamp())
    for old in connection.execute(
        "SELECT * FROM events WHERE room=? AND state='active' AND deadline<=?", (room, stamp)
    ).fetchall():
        settle(connection, old, "failed", stamp)
    connection.execute(
        "UPDATE events SET state='failed' WHERE room=? AND state='investigating' AND deadline<=?",
        (room, stamp),
    )
    current = event_at(connection, room, week.code)
    if current is None:
        title, district, scene = INCIDENTS[(week.start.toordinal() // 7) % len(INCIDENTS)]
        last = connection.execute(
            "SELECT state FROM events WHERE room=? ORDER BY week DESC LIMIT 1", (room,)
        ).fetchone()
        if last and last["state"] == "failed":
            scene = "上次异常尚未完全解除，御坂网络发现了新的记录。" + scene
        state = "failed" if now >= week.closes else "investigating"
        connection.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?)",
            (room, week.code, title, district, scene, state, int(week.closes.timestamp())),
        )
        current = event_at(connection, room, week.code)
    if current["state"] == "investigating" and week.opens <= now < week.closes:
        cutoff = int((week.opens - timedelta(days=14)).timestamp())
        active = connection.execute(
            "SELECT count(*) FROM members WHERE room=? AND seen>=?", (room, cutoff)
        ).fetchone()[0]
        total = effective_hp(active)
        connection.execute(
            "UPDATE events SET state='active', total=?, remaining=? WHERE room=? AND week=?",
            (total, total, room, week.code),
        )
        current = event_at(connection, room, week.code)
    return current


def boss_summary(event: Row, clues: set[str], participants: int, points: int) -> str:
    title = f"【公共事件 · {event['title']}】\n{event['district']}｜{event['scene']}"
    known = "、".join(name for name in CLUES if name in clues) or "暂无"
    if event["state"] == "investigating":
        return f"{title}\n线索：{known}\n完成当周委托可贡献线索。周五 18:00 开放联合行动。"
    if event["state"] == "active":
        stage = phase(event["remaining"], event["total"])
        return (f"{title}\n阶段 {stage}｜耐久 {event['remaining']:,} / {event['total']:,}"
                f"\n线索：{known}｜已参与 {participants} 人｜你的贡献 {points}"
                "\n北京时间周日 22:00 截止。选择进攻、调查或支援。")
    outcome = "已解决" if event["state"] == "resolved" else "未完全解决"
    return f"{title}\n{outcome}｜参与 {participants} 人｜你的贡献 {points}｜线索：{known}"
