import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import TypeVar


Result = TypeVar("Result")
SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS players (
    id TEXT PRIMARY KEY, ability INTEGER NOT NULL, level INTEGER NOT NULL DEFAULT 0,
    xp INTEGER NOT NULL DEFAULT 0, coins INTEGER NOT NULL DEFAULT 0,
    energy INTEGER NOT NULL DEFAULT 120 CHECK(energy BETWEEN 0 AND 120),
    recovered INTEGER NOT NULL, enrolled TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
    room TEXT, player TEXT, seen INTEGER NOT NULL, PRIMARY KEY(room, player)
);
CREATE TABLE IF NOT EXISTS rewards (
    player TEXT, reason TEXT, xp INTEGER, coins INTEGER, awarded INTEGER,
    PRIMARY KEY(player, reason)
);
CREATE TABLE IF NOT EXISTS receipts (
    id TEXT PRIMARY KEY, response TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS boards (
    room TEXT, day TEXT, content TEXT NOT NULL, PRIMARY KEY(room, day)
);
CREATE TABLE IF NOT EXISTS missions (
    player TEXT, day TEXT, room TEXT, board_day TEXT, choice INTEGER,
    code TEXT UNIQUE, approach TEXT, PRIMARY KEY(player, day),
    UNIQUE(player, room, board_day, choice)
);
CREATE UNIQUE INDEX IF NOT EXISTS current_mission ON missions(player) WHERE approach IS NULL;
CREATE TABLE IF NOT EXISTS events (
    room TEXT, week TEXT, title TEXT, district TEXT, scene TEXT,
    state TEXT, total INTEGER, remaining INTEGER, deadline INTEGER,
    PRIMARY KEY(room, week)
);
CREATE TABLE IF NOT EXISTS clues (
    room TEXT, week TEXT, name TEXT, PRIMARY KEY(room, week, name)
);
CREATE TABLE IF NOT EXISTS operations (
    room TEXT, week TEXT, player TEXT, turn INTEGER, action TEXT, points INTEGER,
    PRIMARY KEY(room, week, player, turn)
);
CREATE TABLE IF NOT EXISTS confirmations (
    room TEXT, player TEXT, code TEXT, week TEXT, stage INTEGER, action TEXT,
    expires INTEGER, PRIMARY KEY(room, player)
);
CREATE TABLE IF NOT EXISTS jobs (
    room TEXT, kind TEXT, slot TEXT, created INTEGER, PRIMARY KEY(room, kind, slot)
);
PRAGMA user_version = 1;
COMMIT;
"""


class Store:
    def __init__(self, directory: Path):
        self.path = directory / "academy.sqlite3"

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                connection.executescript(SCHEMA)
            elif version != 1:
                raise RuntimeError(f"无法读取学园都市存档版本 {version}")

    def transact(self, operation: Callable[[sqlite3.Connection], Result]) -> Result:
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                return operation(connection)

    async def run(self, operation: Callable[[sqlite3.Connection], Result]) -> Result:
        return await asyncio.to_thread(self.transact, operation)


def reward(
    connection: sqlite3.Connection, player: str, reason: str, xp: int, coins: int, stamp: int
) -> bool:
    inserted = connection.execute(
        "INSERT OR IGNORE INTO rewards VALUES (?, ?, ?, ?, ?)",
        (player, reason, xp, coins, stamp),
    )
    if not inserted.rowcount:
        return False
    connection.execute(
        "UPDATE players SET xp=xp+?, coins=coins+? WHERE id=?", (xp, coins, player)
    )
    return True
