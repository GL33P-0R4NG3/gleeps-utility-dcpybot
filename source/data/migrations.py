"""Create and upgrade SQLite tables before any Discord events are processed."""

import logging
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite


async def initialize_schema(path: str) -> None:
    """Create missing tables and back up legacy schemas before rebuilding them.

    Abort the migration if the resulting foreign keys reference missing records."""
    async with aiosqlite.connect(path) as db:
        legacy = False
        for table in ("users", "voice_channels"):
            async with db.execute(f"PRAGMA foreign_key_list({table})") as cur:
                keys = await cur.fetchall()
            if any(row[2] == "lobbies" and row[3] == "lobby_id" and row[1] == 0 for row in keys):
                legacy = True
        async with db.execute("PRAGMA table_info(semi_rooms)") as cur:
            private_room_columns = await cur.fetchall()
        migrate_private_rooms = any(row[1] == "role_id" and row[3] for row in private_room_columns)
        if legacy or migrate_private_rooms:
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            backup = Path(f"{path}.backup-{stamp}.db")
            async with aiosqlite.connect(backup) as target:
                await db.backup(target)
            logging.getLogger(__name__).info("Database backup created: %s", backup)
        await db.execute("PRAGMA foreign_keys = OFF")
        await db.execute("BEGIN IMMEDIATE")
        try:
            if legacy:
                for table in ("users", "voice_channels"):
                    await db.execute(f"ALTER TABLE {table} RENAME TO {table}_legacy")
            if migrate_private_rooms:
                await db.execute("ALTER TABLE semi_rooms RENAME TO semi_rooms_legacy")
            schema = """
            CREATE TABLE IF NOT EXISTS guilds (
                guild_id      INTEGER PRIMARY KEY,
                settings_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS users (
                guild_id      INTEGER NOT NULL,
                lobby_id      INTEGER NOT NULL,
                user_id       INTEGER NOT NULL,
                settings_json TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (guild_id, lobby_id, user_id),
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE,
                FOREIGN KEY (guild_id, lobby_id) REFERENCES lobbies(guild_id, lobby_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS voice_channels (
                guild_id        INTEGER NOT NULL,
                lobby_id        INTEGER NOT NULL,
                channel_id      INTEGER NOT NULL,
                owner_id        INTEGER NOT NULL,
                private         BOOL NOT NULL DEFAULT FALSE,
                purpose         TEXT NOT NULL DEFAULT 'general',
                channel_name    TEXT NOT NULL,
                last_dc_time    INTEGER,
                save_settings   BOOL NOT NULL DEFAULT TRUE,
                settings_json   TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (guild_id, lobby_id, channel_id),
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE,
                FOREIGN KEY (guild_id, lobby_id) REFERENCES lobbies(guild_id, lobby_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS lobbies (
                guild_id       INTEGER NOT NULL,
                lobby_id       INTEGER NOT NULL,
                settings_json  TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (guild_id, lobby_id),
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS semi_lobby_locks (
                guild_id INTEGER NOT NULL,
                lobby_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                previous_connect INTEGER,
                PRIMARY KEY (guild_id, lobby_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS room_openers (
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, channel_id, user_id),
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS ring_message_cleanup (
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER PRIMARY KEY,
                delete_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS semi_rooms (
                guild_id INTEGER NOT NULL,
                channel_id INTEGER PRIMARY KEY,
                owner_id INTEGER NOT NULL,
                role_id INTEGER,
                created_role INTEGER NOT NULL DEFAULT 0,
                expires_at INTEGER,
                hidden INTEGER NOT NULL DEFAULT 1,
                UNIQUE (guild_id, owner_id),
                FOREIGN KEY (guild_id) REFERENCES guilds(guild_id) ON DELETE CASCADE
            );
            """
            for statement in schema.split(";"):
                if statement.strip():
                    await db.execute(statement)
            if legacy:
                for table in ("users", "voice_channels"):
                    await db.execute(f"INSERT INTO {table} SELECT * FROM {table}_legacy")
                    await db.execute(f"DROP TABLE {table}_legacy")
            if migrate_private_rooms:
                await db.execute("INSERT INTO semi_rooms SELECT * FROM semi_rooms_legacy")
                await db.execute("DROP TABLE semi_rooms_legacy")
            async with db.execute("PRAGMA foreign_key_check") as cur:
                violations = await cur.fetchall()
            if violations:
                raise RuntimeError(f"Database contains orphaned records; migration rolled back: {violations}")
            await db.commit()
        except Exception:
            await db.rollback()
            raise
