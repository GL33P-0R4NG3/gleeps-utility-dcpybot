"""Prepare the public waiting channel and maintain its shared doorbell guide."""

from copy import deepcopy

import discord
from discord.ext import commands

LOBBY_PERMISSIONS = dict(
    view_channel=True,
    connect=True,
    send_messages=True,
    read_message_history=True,
    speak=True,
    stream=True,
    use_voice_activation=True,
    use_application_commands=True,
)
LOBBY_HELP = (
    "**🛎️ Ring a private room**\nWhile you are in this channel use `/room ring` and choose an occupied "
    "private room. Someone should let you in shortly. You can stay here while you wait. You can chat, talk or stream in the meantime. "
    "You can ring again once your request is handled or expires after 5 minutes. "
)


class WaitingLobby:
    def __init__(self, bot):
        self.bot = bot

    async def prepare_lobby(self, guild, creation_channel, lobbychannel, rollback):
        """Prepare Discord changes under the caller's guild lock, before committing settings."""
        rows = await self.bot.db.lobbies.list(guild.id)
        creation_ids = {row["lobby_id"] for row in rows} | {creation_channel.id}
        if lobbychannel is None:
            current = next((row for row in rows if row["lobby_id"] == creation_channel.id), None)
            candidates = [current] if current else []
            candidates += [row for row in rows if row is not current]
            for row in candidates:
                lobby_id = row["settings_json"].get("RingLobbyID")
                if lobby_id is None:
                    continue
                try:
                    existing = await guild.fetch_channel(lobby_id)
                except discord.NotFound:
                    continue
                if row is current or existing.category_id == creation_channel.category_id:
                    lobbychannel = existing
                    break
        if lobbychannel is not None:
            if lobbychannel.guild.id != guild.id or not isinstance(lobbychannel, discord.VoiceChannel):
                raise commands.BadArgument("Choose a voice lobby in this server.")
            if lobbychannel.id in creation_ids:
                raise commands.BadArgument("The waiting lobby must be separate from room-creation channels.")
            if await self.bot.db.private_rooms.get(
                guild.id, lobbychannel.id
            ) or await self.bot.db.temporary_rooms.get(guild.id, lobbychannel.id):
                raise commands.BadArgument("A managed room cannot also be the waiting lobby.")
            lobbychannel = await guild.fetch_channel(lobbychannel.id)
            original = lobbychannel.overwrites
            overwrites = {target: deepcopy(value) for target, value in original.items()}
            for overwrite in overwrites.values():
                for name in LOBBY_PERMISSIONS:
                    if getattr(overwrite, name) is False:
                        setattr(overwrite, name, None)
            overwrites.setdefault(guild.default_role, discord.PermissionOverwrite()).update(
                **LOBBY_PERMISSIONS
            )
            await lobbychannel.edit(
                overwrites=overwrites, reason="Open the doorbell waiting lobby to everyone"
            )
            rollback.push_async_callback(
                lobbychannel.edit, overwrites=original, reason="Restore waiting lobby"
            )
        else:
            lobbychannel = await guild.create_voice_channel(
                "🛎️ Lobby",
                category=creation_channel.category,
                overwrites={guild.default_role: discord.PermissionOverwrite(**LOBBY_PERMISSIONS)},
                reason="Private-room doorbell waiting lobby",
            )
            rollback.push_async_callback(lobbychannel.delete, reason="Roll back unrecorded waiting lobby")
        return lobbychannel

    async def usage_message(self, lobbychannel):
        """Reuse the recorded guide, preserving its wording; recreate it if deleted."""
        guild = lobbychannel.guild
        async with self.bot.get_cog("PrivateRooms").lock(("ring-help", guild.id, lobbychannel.id)):
            rows = [
                row
                for row in await self.bot.db.lobbies.list(guild.id)
                if row["settings_json"].get("RingLobbyID") == lobbychannel.id
            ]
            message = None
            message_ids = {row["settings_json"].get("RingHelpMessageID") for row in rows}
            for message_id in message_ids - {None}:
                try:
                    message = await lobbychannel.fetch_message(message_id)
                    break
                except discord.NotFound:
                    continue
            if message is None:
                message = await lobbychannel.send(LOBBY_HELP, allowed_mentions=discord.AllowedMentions.none())
            for row in rows:
                if row["settings_json"].get("RingHelpMessageID") != message.id:
                    await self.bot.db.lobbies.update_setting(
                        guild.id, row["lobby_id"], "RingHelpMessageID", message.id
                    )
            return message

    async def validate_configuration(self, guild, creation_channel, lobbychannel=None):
        """Reject conflicting channel roles before setlobby writes configuration."""
        if creation_channel.guild.id != guild.id:
            raise commands.BadArgument("Choose a creation channel in this server.")
        if lobbychannel is None:
            return
        if lobbychannel.guild.id != guild.id or not isinstance(lobbychannel, discord.VoiceChannel):
            raise commands.BadArgument("Choose a voice lobby in this server.")
        if lobbychannel.id == creation_channel.id or await self.bot.db.lobbies.get(guild.id, lobbychannel.id):
            raise commands.BadArgument("The waiting lobby must be separate from room-creation channels.")
        if await self.bot.db.private_rooms.get(
            guild.id, lobbychannel.id
        ) or await self.bot.db.temporary_rooms.get(guild.id, lobbychannel.id):
            raise commands.BadArgument("A managed room cannot also be the waiting lobby.")
