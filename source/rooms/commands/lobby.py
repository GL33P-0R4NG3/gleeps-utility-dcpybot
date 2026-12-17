"""Configure creation and waiting channels with rollback on failed setup."""

import logging
from contextlib import AsyncExitStack

import discord
from discord.ext import commands

from rooms.creation_lobby import apply_lobby_gate, gate_role_id
from settings import PRIVATE_ROOM_MODE

log = logging.getLogger(__name__)


class AccessRoleConverter(commands.RoleConverter, discord.app_commands.Transformer):
    @property
    def type(self):
        return discord.AppCommandOptionType.role

    async def transform(self, interaction, value):
        return value

    async def convert(self, ctx, argument):
        if argument.lower() in ("everyone", "@everyone"):
            return ctx.guild.default_role
        return await super().convert(ctx, argument)


@commands.hybrid_command(name="setlobby")
@discord.app_commands.guild_only()
@discord.app_commands.default_permissions(manage_guild=True)
@discord.app_commands.choices(
    mode=[
        discord.app_commands.Choice(name="Temporary", value="temp"),
        discord.app_commands.Choice(name="Private", value=PRIVATE_ROOM_MODE),
    ]
)
@discord.app_commands.describe(
    mode="Room type",
    channel="Voice channel members join to create a room",
    role="Existing role allowed to create rooms; omit to keep the gate (everyone for a new lobby)",
    lobbychannel="Public doorbell lobby for private rooms; omit to reuse or create 🛎️ Lobby",
)
@commands.guild_only()
@commands.has_guild_permissions(manage_guild=True)
async def set_lobby(
    ctx: commands.Context,
    mode: str,
    channel: discord.VoiceChannel,
    role: AccessRoleConverter = None,
    lobbychannel: discord.VoiceChannel = None,
):
    """Configure a creation lobby, with an optional private-room doorbell lobby."""
    mode = {
        "temp": "temporary",
        "temporary": "temporary",
        "semi": PRIVATE_ROOM_MODE,
        "private": PRIVATE_ROOM_MODE,
    }.get(mode.lower())
    if mode is None:
        raise commands.BadArgument("Choose temp or private as the lobby type.")
    if lobbychannel is not None and mode != PRIVATE_ROOM_MODE:
        raise commands.BadArgument("A doorbell lobby is only used with Private mode.")
    if lobbychannel is not None and lobbychannel.id == channel.id:
        raise commands.BadArgument("The waiting lobby must be separate from the creation channel.")
    rooms = ctx.bot.get_cog("PrivateRooms")
    waiting_lobby = ctx.bot.get_cog("RoomRinging").lobby
    async with rooms.lock(("lobbies", ctx.guild.id)):
        configured = await ctx.bot.db.lobbies.list(ctx.guild.id)
        if any(row["settings_json"].get("RingLobbyID") == channel.id for row in configured):
            raise commands.BadArgument("That channel is a waiting lobby. Choose a separate creation channel.")
        if mode == PRIVATE_ROOM_MODE:
            await waiting_lobby.validate_configuration(ctx.guild, channel, lobbychannel)
        existing = await ctx.bot.db.lobbies.get(ctx.guild.id, channel.id)
        if role is None:
            previous = gate_role_id(existing["settings_json"]) if existing else None
            role = ctx.guild.get_role(previous) if previous else ctx.guild.default_role
            if role is None:
                raise commands.BadArgument(
                    "The previous gate role was deleted. Choose an existing role or everyone."
                )
        settings = (
            existing["settings_json"].copy()
            if existing is not None
            else await ctx.bot.db.guilds.get_settings(ctx.guild.id)
        )
        settings.update(RoomMode=mode, GateRoleID=role.id)
        waiting = None
        # Discord and SQLite cannot share a transaction. Undo completed Discord edits
        # in reverse order if a later operation fails before the single database write.
        async with AsyncExitStack() as rollback:
            await apply_lobby_gate(ctx.guild, channel.id, settings, rollback=rollback)
            if mode == PRIVATE_ROOM_MODE:
                waiting = await waiting_lobby.prepare_lobby(ctx.guild, channel, lobbychannel, rollback)
                if settings.get("RingLobbyID") != waiting.id:
                    settings.pop("RingHelpMessageID", None)
                settings["RingLobbyID"] = waiting.id
            await ctx.bot.db.lobbies.save(ctx.guild.id, channel.id, settings)
            rollback.pop_all()
    if waiting is not None:
        try:
            await waiting_lobby.usage_message(waiting)
        except Exception:
            log.exception("Could not send waiting-lobby help channel_id=%s", waiting.id)
    await rooms.sync_lobby_locks(ctx.guild)
    log.info("Lobby configured guild_id=%s channel_id=%s mode=%s", ctx.guild.id, channel.id, mode)
    access = (
        "Everyone may enter this lobby and create a room."
        if role.is_default()
        else f"Only members with {role.mention} may enter this lobby and create a room."
    )
    if waiting is not None:
        access += f" Visitors can wait in {waiting.mention} and use `/room ring`."
    await ctx.reply(
        f"**{channel.name}** is now a {'private' if mode == PRIVATE_ROOM_MODE else 'temporary'} room lobby. {access}",
        allowed_mentions=discord.AllowedMentions.none(),
    )
