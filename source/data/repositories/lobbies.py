"""Creation channels, configuration and saved per-member Connect overrides."""

from __future__ import annotations

import json
from typing import Any

import aiosqlite

from data.repositories import Repository
from settings import normalize_settings


class LobbyRepository(Repository):
    async def save(
        self,
        guild_id: int,
        lobby_id: int,
        settings_json: dict[str, Any] | None = None,
    ) -> None:
        """Save the complete configuration without replacing the parent of existing rooms."""
        settings = json.dumps(normalize_settings(settings_json or {}))
        async with self.connect() as db:
            await db.execute(
                """
                INSERT INTO lobbies (guild_id, lobby_id, settings_json)
                VALUES (?, ?, ?)
                ON CONFLICT(guild_id, lobby_id) DO UPDATE SET settings_json = excluded.settings_json
                """,
                (guild_id, lobby_id, settings),
            )
            await db.commit()

    async def get(self, guild_id: int, lobby_id: int) -> dict[str, Any] | None:
        """Retrieve a lobby row (or None)."""
        async with self.connect() as db:
            async with db.execute(
                """
                SELECT settings_json
                FROM lobbies
                WHERE guild_id = ? AND lobby_id = ?
                """,
                (guild_id, lobby_id),
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                settings_json = row

                return {
                    "guild_id": guild_id,
                    "lobby_id": lobby_id,
                    "settings_json": normalize_settings(json.loads(settings_json[0] or "{}")),
                }

    async def get_settings(self, guild_id: int, lobby_id: int) -> dict[str, Any]:
        """Return validated lobby settings, or defaults when the lobby is missing."""
        async with self.connect() as db:
            async with db.execute(
                "SELECT settings_json FROM lobbies WHERE guild_id = ? AND lobby_id = ?", (guild_id, lobby_id)
            ) as cur:
                row = await cur.fetchone()
                if row:
                    return normalize_settings(json.loads(row[0]))

                return normalize_settings({})

    async def update_setting(self, guild_id: int, lobby_id: int, key: str, value: Any) -> None:
        """Atomically set a single JSON key for a lobby."""
        async with self.connect() as db:
            await db.execute(
                """
                UPDATE lobbies
                SET settings_json = json_set(settings_json, ?, json(?))
                WHERE guild_id = ? AND lobby_id = ?
                """,
                (f"$.{key}", json.dumps(value), guild_id, lobby_id),
            )
            await db.commit()

    async def delete(self, guild_id: int, lobby_id: int) -> None:
        """Remove a lobby entry."""
        async with self.connect() as db:
            await db.execute(
                """
                DELETE FROM lobbies
                WHERE guild_id = ? AND lobby_id = ?
                """,
                (guild_id, lobby_id),
            )
            await db.commit()

    async def list(self, guild_id):
        async with self.connect() as db:
            async with db.execute(
                "SELECT lobby_id, settings_json FROM lobbies WHERE guild_id=?", (guild_id,)
            ) as cur:
                return [
                    {"lobby_id": row[0], "settings_json": normalize_settings(json.loads(row[1]))}
                    for row in await cur.fetchall()
                ]

    async def list_locks(self, guild_id):
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM semi_lobby_locks WHERE guild_id=?", (guild_id,)) as cur:
                return [dict(row) for row in await cur.fetchall()]

    async def save_lock(self, guild_id, lobby_id, user_id, previous_connect):
        async with self.connect() as db:
            await db.execute(
                "INSERT OR IGNORE INTO semi_lobby_locks VALUES (?,?,?,?)",
                (guild_id, lobby_id, user_id, previous_connect),
            )
            await db.commit()

    async def delete_lock(self, guild_id, lobby_id, user_id):
        async with self.connect() as db:
            await db.execute(
                "DELETE FROM semi_lobby_locks WHERE guild_id=? AND lobby_id=? AND user_id=?",
                (guild_id, lobby_id, user_id),
            )
            await db.commit()
