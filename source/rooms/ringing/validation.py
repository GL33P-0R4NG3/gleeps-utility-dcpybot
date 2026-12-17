"""Recheck eligibility and responder permissions against Discord before each visit."""

import discord
from discord.ext import commands

from rooms.permissions import can_manage_room
from settings import PRIVATE_ROOM_MODE


async def check_responder(bot, guild, room_id, interaction):
    if interaction.guild_id != guild.id:
        raise commands.CheckFailure("This request belongs to another server.")
    channel = await guild.fetch_channel(room_id)
    row = await bot.db.private_rooms.get(guild.id, room_id)
    member = await guild.fetch_member(interaction.user.id)
    if row is None:
        raise commands.CheckFailure("This private room is no longer managed by the bot.")
    if not can_manage_room(channel, member, row["owner_id"]):
        occupants = [person for person in channel.members if not person.bot]
        manager_present = any(can_manage_room(channel, person, row["owner_id"]) for person in occupants)
        if manager_present or member.id not in {person.id for person in occupants}:
            raise commands.CheckFailure(
                "Only the owner or managers can respond while one is in the room. "
                "Otherwise, someone currently in the room can respond."
            )
    return channel, member


async def validate_visit(bot, member, room_id: int, *, expected_lobby: int | None = None):
    guild = member.guild
    rows = await bot.db.lobbies.list(guild.id)
    private_lobbies = [row for row in rows if row["settings_json"]["RoomMode"] == PRIVATE_ROOM_MODE]
    lobby_ids = {row["settings_json"].get("RingLobbyID") for row in private_lobbies}
    lobby_ids.discard(None)
    voice = member.voice
    if voice is None or voice.channel is None or voice.channel.id not in lobby_ids:
        raise commands.BadArgument("Join the doorbell lobby before using `/room ring`.")
    if expected_lobby is not None and voice.channel.id != expected_lobby:
        raise commands.BadArgument("You left the waiting lobby. Ring again from the lobby when ready.")
    if room_id in lobby_ids or any(row["lobby_id"] == room_id for row in rows):
        raise commands.BadArgument("You cannot ring a lobby or a room-creation channel.")
    row = await bot.db.private_rooms.get(guild.id, room_id)
    if row is None:
        raise commands.BadArgument("Choose a private room managed by this bot.")
    channel = await guild.fetch_channel(room_id)
    if not isinstance(channel, discord.VoiceChannel) or channel.guild.id != guild.id:
        raise commands.BadArgument("Choose a private voice room in this server.")
    paired = [
        item for item in private_lobbies if item["settings_json"].get("RingLobbyID") == voice.channel.id
    ]
    in_section = False
    for item in paired:
        try:
            creation = await guild.fetch_channel(item["lobby_id"])
        except discord.NotFound:
            continue
        if creation.category_id == channel.category_id:
            in_section = True
            break
    if not in_section:
        raise commands.BadArgument("That room is outside this lobby's private-room section.")
    if member.is_timed_out():
        raise commands.CheckFailure("You cannot ring rooms while timed out.")
    # Administrators may ring for testing; other members use their effective access.
    permissions = channel.permissions_for(member)
    if permissions.view_channel and permissions.connect and not member.guild_permissions.administrator:
        raise commands.BadArgument("You already have access to that room; you can join it directly.")
    personal = channel.overwrites_for(member)
    if personal.connect is False or personal.view_channel is False:
        raise commands.CheckFailure(
            "This room explicitly denies your access. Ringing cannot bypass that restriction."
        )
    # Also respect specific role bans; the default @everyone deny is the doorbell's purpose.
    for role in member.roles:
        if role.id == guild.default_role.id:
            continue
        overwrite = channel.overwrites_for(role)
        if overwrite.connect is False or overwrite.view_channel is False:
            raise commands.CheckFailure("One of your roles is explicitly restricted in this room.")
    if row["hidden"] or not any(not occupant.bot for occupant in channel.members):
        raise commands.BadArgument("That private room is inactive or empty. Try when someone is there.")
    if channel.user_limit and len(channel.members) >= channel.user_limit:
        raise commands.BadArgument("That room is full. Try again when a place is available.")
    bot_permissions = channel.permissions_for(guild.me)
    lobby_permissions = voice.channel.permissions_for(guild.me)
    if not (
        bot_permissions.view_channel
        and bot_permissions.connect
        and bot_permissions.send_messages
        and bot_permissions.embed_links
        and bot_permissions.move_members
        and lobby_permissions.move_members
    ):
        raise commands.BadArgument(
            "I need channel access, Send Messages, Embed Links and Move Members to handle this request."
        )
    return channel
