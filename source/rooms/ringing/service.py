"""Coordinate pending doorbells, waiting lobby events and message cleanup."""

import asyncio
import logging
import time
from types import SimpleNamespace

import discord
from discord.ext import commands, tasks

from rooms.permissions import can_manage_room
from rooms.ringing import REQUEST_TIMEOUT
from rooms.ringing.request import RingRequest
from rooms.ringing.validation import validate_visit
from rooms.ringing.waiting_lobby import WaitingLobby
from settings import PRIVATE_ROOM_MODE

log = logging.getLogger(__name__)


class RoomRinging(commands.Cog):
    """Keep active requests in memory and persist message cleanup so it can resume after a restart."""

    def __init__(self, bot):
        self.bot = bot
        self.lobby = WaitingLobby(bot)
        self.pending: dict[tuple[int, int, int], RingRequest] = {}
        self.prompts = commands.CooldownMapping.from_cooldown(1, 60, commands.BucketType.member)

    def room_lock(self, room_id: int):
        return self.bot.get_cog("PrivateRooms").lock(("channel", room_id))

    async def cog_load(self):
        self.cleanup.start()

    async def cog_unload(self):
        self.cleanup.cancel()
        for request in list(self.pending.values()):
            async with request.lock:
                await request.finish("Request cancelled because the bot is restarting. Please ring again.")

    @tasks.loop(seconds=30)
    async def cleanup(self):
        try:
            await self.cleanup_messages()
        except Exception:
            log.exception("Ring message cleanup failed; will retry")

    @cleanup.before_loop
    async def before_cleanup(self):
        await self.bot.wait_until_ready()

    async def cleanup_messages(self):
        for guild_id, channel_id, message_id in await self.bot.db.ringing.due_messages(int(time.time())):
            guild = self.bot.get_guild(guild_id)
            if guild is None or guild.unavailable:
                continue
            try:
                channel = await guild.fetch_channel(channel_id)
                await channel.get_partial_message(message_id).delete()
            except discord.NotFound:
                pass
            except discord.HTTPException:
                log.warning("Could not delete old ring message_id=%s; will retry", message_id)
                continue
            await self.bot.db.ringing.delete_cleanup(message_id)

    async def ring(self, ctx, channel):
        if channel.guild.id != ctx.guild.id:
            raise commands.BadArgument("Choose a room in this server.")
        key = (ctx.guild.id, ctx.author.id, channel.id)
        async with self.bot.get_cog("PrivateRooms").lock(("ring", *key)):
            previous = self.pending.get(key)
            if previous is not None and time.monotonic() >= previous.deadline:
                await previous.on_timeout()
            if key in self.pending:
                raise commands.BadArgument(
                    "You already have a pending ring for this room. Wait for a response or its 5-minute expiry."
                )
            member = await ctx.guild.fetch_member(ctx.author.id)
            channel = await validate_visit(self.bot, member, channel.id)
            if sum(request.room_id == channel.id for request in self.pending.values()) >= 5:
                raise commands.BadArgument(
                    "That room already has several requests waiting. Please try later."
                )
            request = RingRequest(self, ctx, channel.id, member.voice.channel.id)
            embed = discord.Embed(
                title="🛎️ Someone is at the door!",
                colour=discord.Colour.blurple(),
                description=f"{member.mention} would like to join.\n"
                "Owner or managers: **Allow** to move them in, or **Ignore**. "
                "If none is in the room, a current occupant can respond instead. "
                "**Add guest** grants regular access and moves them in. **Deny** blocks future rings after confirmation. A reason is optional via **Ignore with reason**.",
            )
            embed.set_footer(
                text="Expires in 5 minutes. Allow is for this visit only; Add guest saves access. Requests do not survive a bot restart."
            )
            self.pending[key] = request
            try:
                row = await self.bot.db.private_rooms.get(ctx.guild.id, channel.id)
                if row is None:
                    raise commands.BadArgument("That private room was removed. Please choose another room.")
                occupants = [person for person in channel.members if not person.bot]
                present_managers = [
                    person for person in occupants if can_manage_room(channel, person, row["owner_id"])
                ]
                recipients = {person.id for person in (present_managers or occupants)}
                mentions = [discord.Object(id=user_id) for user_id in sorted(recipients)]
                request.message = await channel.send(
                    " ".join(f"<@{person.id}>" for person in mentions[:80]),
                    embed=embed,
                    view=request.view,
                    allowed_mentions=discord.AllowedMentions(
                        users=mentions[:80], roles=False, everyone=False
                    ),
                )
                await self.bot.db.ringing.schedule_cleanup(
                    ctx.guild.id, channel.id, request.message.id, int(time.time()) + REQUEST_TIMEOUT + 10
                )
                # Keep mentions within Discord's message and allowed-mentions limits.
                for offset in range(80, len(mentions), 80):
                    batch = mentions[offset : offset + 80]
                    notification = await channel.send(
                        " ".join(f"<@{person.id}>" for person in batch),
                        reference=request.message,
                        mention_author=False,
                        delete_after=REQUEST_TIMEOUT,
                        allowed_mentions=discord.AllowedMentions(users=batch, roles=False, everyone=False),
                    )
                    await self.bot.db.ringing.schedule_cleanup(
                        ctx.guild.id, channel.id, notification.id, int(time.time()) + REQUEST_TIMEOUT
                    )

            except Exception:
                self.pending.pop(key, None)
                request.view.stop()
                if request.message is not None:
                    try:
                        await request.message.delete()
                    except discord.HTTPException:
                        log.warning("Failed to remove incomplete ring message_id=%s", request.message.id)
                raise
            request.expiry_task = asyncio.create_task(request.expire_at_deadline())
            await ctx.reply(
                "Doorbell rung! Stay in the lobby while the room's owner or managers respond.",
                ephemeral=True,
                delete_after=REQUEST_TIMEOUT,
                allowed_mentions=discord.AllowedMentions.none(),
            )

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if member.bot or before.channel == after.channel:
            return
        requests = [
            request
            for (guild_id, user_id, _), request in self.pending.items()
            if guild_id == member.guild.id and user_id == member.id
        ]
        for request in requests:
            if after.channel is None or after.channel.id != request.lobby_id:
                async with request.lock:
                    if not request.done:
                        await request.finish("Request cancelled: the requester left the waiting lobby.")
        if after.channel is None:
            return
        try:
            rows = await self.bot.db.lobbies.list(member.guild.id)
            if not any(
                row["settings_json"].get("RingLobbyID") == after.channel.id
                and row["settings_json"]["RoomMode"] == PRIVATE_ROOM_MODE
                for row in rows
            ):
                return
            # CooldownMapping only needs guild and author for the member bucket.
            event = SimpleNamespace(guild=member.guild, author=member)
            if self.prompts.get_bucket(event).update_rate_limit():
                return
            try:
                guide = await self.lobby.usage_message(after.channel)
                reference = discord.MessageReference(
                    message_id=guide.id,
                    channel_id=after.channel.id,
                    guild_id=member.guild.id,
                    fail_if_not_exists=False,
                )
            except discord.HTTPException:
                reference = None  # Still greet the member if the guide cannot be fetched.
            message = await after.channel.send(
                member.mention,
                delete_after=60,
                reference=reference,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
            )
            await self.bot.db.ringing.schedule_cleanup(
                member.guild.id, after.channel.id, message.id, int(time.time()) + 60
            )
        except discord.HTTPException:
            log.info("Lobby join ping unavailable channel_id=%s", after.channel.id)
        except Exception:
            log.exception("Doorbell lobby join failed member_id=%s", member.id)
