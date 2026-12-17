"""Compose the bot repositories and enforce SQLite connection settings."""

from contextlib import asynccontextmanager

import aiosqlite

from data.migrations import initialize_schema
from data.repositories.guilds import Guilds
from data.repositories.lobbies import Lobbies
from data.repositories.private_rooms import PrivateRooms
from data.repositories.ringing import Ringing
from data.repositories.temporary_rooms import TemporaryRooms


class Database:
    """Share a database path across features without holding an open connection between events."""

    def __init__(self, path: str = "utility_bot.db"):
        self.path = path
        self.guilds = Guilds(self.connect)
        self.lobbies = Lobbies(self.connect)
        self.temporary_rooms = TemporaryRooms(self.connect)
        self.private_rooms = PrivateRooms(self.connect)
        self.ringing = Ringing(self.connect)

    @asynccontextmanager
    async def connect(self):
        """Every connection enforces the same referential-integrity rules."""
        async with aiosqlite.connect(self.path) as db:
            await db.execute("PRAGMA foreign_keys = ON")
            yield db

    async def init(self) -> None:
        await initialize_schema(self.path)
