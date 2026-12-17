"""Cleanup deadlines for doorbell messages that may outlive the bot process."""

from __future__ import annotations

from data.repositories import Repository


class RingMessageRepository(Repository):
    async def schedule_cleanup(self, guild_id: int, channel_id: int, message_id: int, delete_at: int) -> None:
        async with self.connect() as db:
            await db.execute(
                "INSERT INTO ring_message_cleanup VALUES (?,?,?,?) "
                "ON CONFLICT(message_id) DO UPDATE SET delete_at=excluded.delete_at",
                (guild_id, channel_id, message_id, delete_at),
            )
            await db.commit()

    async def due_messages(self, now: int) -> list[tuple[int, int, int]]:
        async with self.connect() as db:
            async with db.execute(
                "SELECT guild_id,channel_id,message_id FROM ring_message_cleanup WHERE delete_at<=?", (now,)
            ) as cursor:
                return await cursor.fetchall()

    async def delete_cleanup(self, message_id: int) -> None:
        async with self.connect() as db:
            await db.execute("DELETE FROM ring_message_cleanup WHERE message_id=?", (message_id,))
            await db.commit()
