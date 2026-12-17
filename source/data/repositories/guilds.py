"""Server settings and playback role configuration."""

from __future__ import annotations

import json
from typing import Any

from data.repositories import Repository
from settings import normalize_settings


class GuildRepository(Repository):
    async def get_settings(self, guild_id: int) -> dict[str, Any]:
        """Return the JSON dict stored in guilds.settings_json. Creates row if missing."""
        async with self.connect() as db:
            async with db.execute("SELECT settings_json FROM guilds WHERE guild_id = ?", (guild_id,)) as cur:
                row = await cur.fetchone()
                if row:
                    return normalize_settings(json.loads(row[0]))

                # No row yet – create a default one
                await db.execute("INSERT OR IGNORE INTO guilds (guild_id) VALUES (?)", (guild_id,))
                await db.commit()
                return normalize_settings({})

    async def set_settings(self, guild_id: int, settings: dict[str, Any]) -> None:
        """
        Replace the whole ``settings_json`` for a guild with the supplied dict.
        """
        async with self.connect() as db:
            await db.execute(
                """
                INSERT INTO guilds (guild_id, settings_json)
                VALUES (?, ?)
                ON CONFLICT(guild_id) DO UPDATE
                SET settings_json = excluded.settings_json
                """,
                (guild_id, json.dumps(normalize_settings(settings))),
            )
            await db.commit()

    async def set_play_role(self, guild_id: int, role_id: int | None) -> None:
        async with self.connect() as db:
            await db.execute(
                """INSERT INTO guilds (guild_id, settings_json) VALUES (?, json_object('PlayRoleID', ?))
                   ON CONFLICT(guild_id) DO UPDATE SET
                   settings_json = json_set(guilds.settings_json, '$.PlayRoleID', ?)""",
                (guild_id, role_id, role_id),
            )
            await db.commit()
