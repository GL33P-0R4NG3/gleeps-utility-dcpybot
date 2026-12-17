"""Temporary voice rooms and per-member settings saved between visits."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any

import aiosqlite

from data.repositories import Repository


class TemporaryRoomRepository(Repository):
    async def get_user_settings(self, guild_id: int, lobby_id: int, user_id: int) -> None | dict[str, Any]:
        """Fetch settings_json for a (guild_id, lobby_id, user_id) key. Returns None if missing."""
        async with self.connect() as db:
            async with db.execute(
                """
                SELECT settings_json FROM users
                WHERE guild_id = ? AND lobby_id = ? AND user_id = ?
                """,
                (guild_id, lobby_id, user_id),
            ) as cur:
                row = await cur.fetchone()
                if row:
                    return json.loads(row[0])

                return None

    async def save_user_settings(
        self, guild_id: int, lobby_id: int, user_id: int, settings: dict[str, Any]
    ) -> None:
        """
        Replace settings for a user in a specific lobby.
        If the row does not exist, yet it will be created.
        """
        async with self.connect() as db:
            await db.execute(
                """
                INSERT INTO users (guild_id, lobby_id, user_id, settings_json)
                VALUES (?, ?, ?, ?) ON CONFLICT(guild_id, lobby_id, user_id) DO
                UPDATE
                    SET settings_json = excluded.settings_json
                """,
                (guild_id, lobby_id, user_id, json.dumps(settings)),
            )
            await db.commit()

    async def delete_user_settings(self, guild_id: int, lobby_id: int, user_id: int) -> None:
        async with self.connect() as db:
            await db.execute(
                "DELETE FROM users WHERE guild_id=? AND lobby_id=? AND user_id=?",
                (guild_id, lobby_id, user_id),
            )
            await db.commit()

    async def save(
        self,
        *,
        channel_id: int,
        guild_id: int,
        lobby_id: int,
        owner_id: int,
        channel_name: str,
        save_settings: bool = True,
        purpose: str = "general",
        private: bool = False,
        extra: dict[str, Any] | None = None,
    ) -> int:
        """
        Insert a new temporary voice‑channel row.
        Returns the SQLite rowid; channel_id is the Discord identifier.
        """
        settings = json.dumps(extra or {})

        async with self.connect() as db:
            cursor = await db.execute(
                """
                INSERT INTO voice_channels
                (channel_id, guild_id, lobby_id, owner_id, private, purpose,
                 channel_name, save_settings, settings_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    channel_id,
                    guild_id,
                    lobby_id,
                    owner_id,
                    int(private),
                    purpose,
                    channel_name,
                    save_settings,
                    settings,
                ),
            )
            await db.commit()
            return cursor.lastrowid

    async def get(self, guild_id: int, channel_id: int) -> dict[str, Any] | None:
        """Fetch a voice‑channel row by its Discord ``channel_id``."""
        async with self.connect() as db:
            async with db.execute(
                """
                SELECT *
                FROM voice_channels
                WHERE channel_id = ?
                AND guild_id = ?
                """,
                (channel_id, guild_id),
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None

                cols = [d[0] for d in cur.description]
                data = dict(zip(cols, row))
                # Decode the JSON payload
                data["settings_json"] = json.loads(data.pop("settings_json") or "{}")
                return data

    async def count_by_member(self, guild_id: int, member_id: int, lobby_id: int) -> int:
        """Fetch a voice‑channel row by its Discord ``channel_id``."""
        async with self.connect() as db:
            async with db.execute(
                """
                SELECT COUNT(channel_id) FROM voice_channels
                WHERE owner_id = ?
                AND guild_id = ?
                AND lobby_id = ?
                """,
                (member_id, guild_id, lobby_id),
            ) as cur:
                row = await cur.fetchone()
                return row[0]

    async def count(self, guild_id: int, lobby_id: int) -> int:
        """
        :param guild_id:
        :param lobby_id:
        :return: The number of active voice channels in given guild.
        """
        async with self.connect() as db:
            async with db.execute(
                """
                SELECT COUNT(channel_id) FROM voice_channels
                WHERE guild_id = ?
                AND lobby_id = ?
                """,
                (guild_id, lobby_id),
            ) as cur:
                row = await cur.fetchone()
                return row[0]

    async def set_settings(self, channel_id: int, settings: dict[str, Any]) -> None:
        """
        Replace the whole ``settings_json`` for a temporary voice channel.
        """
        async with self.connect() as db:
            await db.execute(
                """
                UPDATE voice_channels
                SET settings_json = ?
                WHERE channel_id = ?
                """,
                (json.dumps(settings), channel_id),
            )
            await db.commit()

    async def set_expiry(self, guild_id: int, channel_id: int, timestamp: int | None = None) -> None:
        """
        Update the ``last_dc_time`` column (used for expiry or “when did it close”).
        If ``timestamp`` is omitted, the expiry is cleared.
        """
        async with self.connect() as db:
            await db.execute(
                """
                UPDATE voice_channels
                SET last_dc_time = ?
                WHERE channel_id = ?
                AND guild_id = ?
                """,
                (timestamp, channel_id, guild_id),
            )
            await db.commit()

    async def iterate(self) -> AsyncGenerator[tuple, None]:
        """Snapshot rows and release the read connection before callers write."""
        async with self.connect() as db:
            async with db.execute("""
                SELECT guild_id, channel_id, lobby_id, owner_id, channel_name,
                       purpose, last_dc_time, save_settings, settings_json
                FROM voice_channels
            """) as cur:
                rows = await cur.fetchall()
        for row in rows:
            yield row

    async def delete(self, guild_id: int, lobby_id: int, channel_id: int) -> None:
        """
        Remove one voice-channel entry by its guild, lobby and channel IDs.
        """
        async with self.connect() as db:
            await db.execute(
                """
                DELETE
                FROM voice_channels
                WHERE guild_id = ?
                AND lobby_id = ?
                AND channel_id = ?
                """,
                (guild_id, lobby_id, channel_id),
            )
            await db.execute(
                "DELETE FROM room_openers WHERE guild_id=? AND channel_id=?", (guild_id, channel_id)
            )
            await db.commit()

    async def list_by_owner(self, guild_id: int, owner_id: int) -> list[dict]:
        """Return all temporary rooms for a member across this server's lobbies."""
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM voice_channels WHERE guild_id=? AND owner_id=?",
                (guild_id, owner_id),
            ) as cur:
                return [dict(row) for row in await cur.fetchall()]
