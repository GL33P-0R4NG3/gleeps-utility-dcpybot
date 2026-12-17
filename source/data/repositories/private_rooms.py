"""Private room ownership, visibility deadlines and explicit opener grants."""

from __future__ import annotations

import aiosqlite

from data.repositories import Repository


class PrivateRoomRepository(Repository):
    async def save(
        self,
        guild_id: int,
        channel_id: int,
        owner_id: int,
        role_id: int | None = None,
        created_role: bool = False,
    ) -> None:
        async with self.connect() as db:
            await db.execute(
                "INSERT INTO semi_rooms (guild_id,channel_id,owner_id,role_id,created_role) VALUES (?,?,?,?,?)",
                (guild_id, channel_id, owner_id, role_id, int(created_role)),
            )
            await db.commit()

    async def get(self, guild_id: int, channel_id: int) -> dict | None:
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM semi_rooms WHERE guild_id=? AND channel_id=?", (guild_id, channel_id)
            ) as cur:
                row = await cur.fetchone()
                return dict(row) if row else None

    async def list(self, guild_id: int | None = None) -> list[dict]:
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            query = "SELECT * FROM semi_rooms"
            params = ()
            if guild_id is not None:
                query += " WHERE guild_id=?"
                params = (guild_id,)
            async with db.execute(query, params) as cur:
                return [dict(row) for row in await cur.fetchall()]

    async def update_state(self, channel_id: int, *, hidden: bool, expires_at: int | None) -> None:
        async with self.connect() as db:
            await db.execute(
                "UPDATE semi_rooms SET hidden=?,expires_at=? WHERE channel_id=?",
                (int(hidden), expires_at, channel_id),
            )
            await db.commit()

    async def delete(self, guild_id: int, channel_id: int) -> None:
        async with self.connect() as db:
            await db.execute(
                "DELETE FROM semi_rooms WHERE guild_id=? AND channel_id=?", (guild_id, channel_id)
            )
            await db.execute(
                "DELETE FROM room_openers WHERE guild_id=? AND channel_id=?", (guild_id, channel_id)
            )
            await db.commit()

    async def list_openers(self, guild_id: int, channel_id: int) -> set[int]:
        # Legacy user_id column also stores role IDs; Discord snowflakes are globally unique.
        async with self.connect() as db:
            async with db.execute(
                "SELECT user_id FROM room_openers WHERE guild_id=? AND channel_id=?", (guild_id, channel_id)
            ) as cur:
                return {row[0] for row in await cur.fetchall()}

    async def replace_openers(self, guild_id: int, channel_id: int, user_ids: set[int]) -> None:
        """Replace a room's opener grants atomically; callers hold its room lock."""
        async with self.connect() as db:
            await db.execute(
                "DELETE FROM room_openers WHERE guild_id=? AND channel_id=?", (guild_id, channel_id)
            )
            await db.executemany(
                "INSERT INTO room_openers VALUES (?,?,?)",
                [(guild_id, channel_id, user_id) for user_id in user_ids],
            )
            await db.commit()
