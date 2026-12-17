"""Compose the bot repositories and enforce SQLite connection settings."""

from contextlib import asynccontextmanager

import aiosqlite

from data.migrations import initialize_schema
from data.repositories.guilds import GuildRepository
from data.repositories.lobbies import LobbyRepository
from data.repositories.private_rooms import PrivateRoomRepository
from data.repositories.ring_messages import RingMessageRepository
from data.repositories.temporary_rooms import TemporaryRoomRepository


class Database:
    """Share a database path across features without holding an open connection between events."""

    def __init__(self, path: str = "utility_bot.db"):
        self.path = path
        self.guilds = GuildRepository(self.connect)
        self.lobbies = LobbyRepository(self.connect)
        self.temporary_rooms = TemporaryRoomRepository(self.connect)
        self.private_rooms = PrivateRoomRepository(self.connect)
        self.ringing = RingMessageRepository(self.connect)

    @asynccontextmanager
    async def connect(self):
        """Every connection enforces the same referential-integrity rules."""
        async with aiosqlite.connect(self.path) as db:
            await db.execute("PRAGMA foreign_keys = ON")
            yield db

    async def init(self) -> None:
        await initialize_schema(self.path)
