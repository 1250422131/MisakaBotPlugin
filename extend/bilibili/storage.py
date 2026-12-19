import asyncio
import json
import os
from pathlib import Path

import aiosqlite
from cryptography.fernet import Fernet, InvalidToken


class BilibiliStore:
    def __init__(self, directory: Path):
        self._directory = directory
        self._database = directory / "accounts.sqlite3"
        self._cipher: Fernet

    def _prepare_files(self) -> Fernet:
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._directory.chmod(0o700)
        key_path = self._directory / "accounts.key"
        if not key_path.exists() and not self._database.exists():
            with os.fdopen(os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as key_file:
                key_file.write(Fernet.generate_key())
        key_path.chmod(0o600)
        os.close(os.open(self._database, os.O_WRONLY | os.O_CREAT, 0o600))
        self._database.chmod(0o600)
        return Fernet(key_path.read_bytes())

    async def initialize(self) -> None:
        self._cipher = await asyncio.to_thread(self._prepare_files)
        async with aiosqlite.connect(self._database) as connection:
            async with connection.execute("PRAGMA user_version") as cursor:
                version = (await cursor.fetchone())[0]
            if version == 0:
                await connection.executescript(
                    "BEGIN IMMEDIATE;"
                    "CREATE TABLE accounts (owner TEXT PRIMARY KEY, cookies BLOB NOT NULL);"
                    "PRAGMA user_version = 1;"
                    "COMMIT;"
                )
            elif version != 1:
                raise RuntimeError(f"无法读取哔哩哔哩存档版本 {version}")

    async def load(self, owner: str) -> dict[str, str] | None:
        async with aiosqlite.connect(self._database) as connection:
            async with connection.execute("SELECT cookies FROM accounts WHERE owner = ?", (owner,)) as cursor:
                row = await cursor.fetchone()
        if not row:
            return None
        account = json.loads(self._cipher.decrypt(row[0]))
        if account["owner"] != owner:
            raise InvalidToken()
        return account["cookies"]

    async def save(self, owner: str, cookies: dict[str, str]) -> None:
        ciphertext = self._cipher.encrypt(json.dumps({"owner": owner, "cookies": cookies}).encode())
        async with aiosqlite.connect(self._database) as connection:
            await connection.execute(
                "INSERT INTO accounts VALUES (?, ?) ON CONFLICT(owner) DO UPDATE SET cookies = excluded.cookies",
                (owner, ciphertext),
            )
            await connection.commit()

    async def delete(self, owner: str) -> bool:
        async with aiosqlite.connect(self._database) as connection:
            cursor = await connection.execute("DELETE FROM accounts WHERE owner = ?", (owner,))
            await connection.commit()
            return cursor.rowcount == 1
