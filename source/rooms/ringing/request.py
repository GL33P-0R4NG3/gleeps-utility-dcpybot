"""Serialize decisions, moves, permission changes and expiry for one visit request."""

import asyncio
import logging
import time

import discord
from discord.ext import commands

from rooms.permissions import apply_member_defaults
from rooms.ringing import REQUEST_TIMEOUT
from rooms.ringing.ring_views import RingView, private_reply
from rooms.ringing.validation import check_responder, validate_visit

log = logging.getLogger(__name__)


async def admit(requester, channel, manager):
    # A moderator-approved move admits this visit without granting lasting access.
    await requester.move_to(channel, reason=f"Doorbell accepted by {manager.id}")


class RingRequest:
    """Represent one pending visit request for a member and room until a decision or timeout."""

    def __init__(self, service, ctx, room_id: int, lobby_id: int):
        self.view = RingView(self)
        self.service = service
        self.ctx = ctx
        self.room_id = room_id
        self.lobby_id = lobby_id
        self.requester_id = ctx.author.id
        self.deadline = time.monotonic() + REQUEST_TIMEOUT
        self.message = None
        self.done = False
        self.lock = asyncio.Lock()
        self.expiry_task: asyncio.Task | None = None

    async def expire_at_deadline(self):
        # View timeouts can reset on clicks; the doorbell deadline must not.
        await asyncio.sleep(max(0, self.deadline - time.monotonic()))
        await self.on_timeout()

    async def manager(self, interaction):
        return await check_responder(self.service.bot, self.ctx.guild, self.room_id, interaction)

    async def notify(self, text: str):
        try:
            if self.ctx.interaction is not None:
                await private_reply(self.ctx.interaction, text)
            else:
                await self.ctx.reply(
                    f"{self.ctx.author.mention} {text}",
                    delete_after=REQUEST_TIMEOUT,
                    allowed_mentions=discord.AllowedMentions(
                        users=[self.ctx.author], roles=False, everyone=False
                    ),
                )
        except discord.HTTPException:
            log.info("Ring result could not be delivered requester_id=%s", self.requester_id)

    async def finish(self, text: str):
        """Release the pending request immediately and schedule cleanup of its Discord message."""
        self.done = True
        self.view.stop()
        if self.expiry_task is not None and self.expiry_task is not asyncio.current_task():
            self.expiry_task.cancel()
        self.service.pending.pop((self.ctx.guild.id, self.requester_id, self.room_id), None)
        for button in self.view.children:
            button.disabled = True
        if self.message is not None:
            try:
                await self.service.bot.db.ringing.schedule_cleanup(
                    self.ctx.guild.id, self.room_id, self.message.id, int(time.time())
                )
            except Exception:
                log.exception("Could not reschedule ring cleanup message_id=%s", self.message.id)
            try:
                await self.message.edit(
                    content=text, view=self.view, allowed_mentions=discord.AllowedMentions.none()
                )
            except discord.HTTPException:
                log.info("Ring card could not be updated room_id=%s", self.room_id)
            await self.message.delete(delay=0)

    async def decide(
        self, interaction, *, allow: bool, reason: str = "", block: bool = False, add_guest: bool = False
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            if self.done or time.monotonic() >= self.deadline:
                if not self.done:
                    await self.finish("Request expired. Automatically ignored after 5 minutes.")
                await private_reply(interaction, "This request has expired or was already handled.")
                return
            try:
                channel, manager = await self.manager(interaction)
            except (commands.CommandError, discord.NotFound) as error:
                await private_reply(
                    interaction,
                    str(error)
                    if isinstance(error, commands.CommandError)
                    else "The room or member no longer exists.",
                )
                return
            except discord.HTTPException:
                await private_reply(interaction, "I couldn't verify your room permissions. Please try again.")
                return
            if block:
                try:
                    async with self.service.room_lock(self.room_id):
                        channel, manager = await self.manager(interaction)
                        row = await self.service.bot.db.private_rooms.get(self.ctx.guild.id, self.room_id)
                        if row is None or row["owner_id"] == self.requester_id:
                            raise commands.CheckFailure("The room owner cannot be blocked.")
                        requester = await self.ctx.guild.fetch_member(self.requester_id)
                        overwrite = channel.overwrites_for(requester)
                        overwrite.connect = False
                        await channel.set_permissions(
                            requester, overwrite=overwrite, reason=f"Doorbell denied by {manager.id}"
                        )
                except (commands.CommandError, discord.HTTPException) as error:
                    text = (
                        str(error)
                        if isinstance(error, commands.CommandError)
                        else "I couldn't set the Connect deny. Check my Manage Permissions access and try again."
                    )
                    await private_reply(interaction, text)
                    return
                await self.finish(
                    f"Request denied by {manager.mention}. Joining and ringing this room are now blocked."
                )
                await self.notify(
                    "Your request was denied. You cannot join or ring this room unless its managers remove the restriction."
                )
                await private_reply(
                    interaction, "Connect denied for this person in this room. Future rings here are blocked."
                )
                return
            if not allow:
                text = "Your room request was ignored. You can ring this room again now." + (
                    f" Reason: {reason}" if reason else ""
                )
                await self.finish(f"Request ignored by {manager.mention}.")
                await self.notify(text)
                await private_reply(interaction, "Request ignored.")
                return
            try:
                async with self.service.room_lock(self.room_id):
                    requester = await self.ctx.guild.fetch_member(self.requester_id)
                    channel = await validate_visit(
                        self.service.bot, requester, self.room_id, expected_lobby=self.lobby_id
                    )
                    # Recheck authorization under the same lock used by permission commands.
                    channel, manager = await self.manager(interaction)
                    if add_guest:
                        overwrite = channel.overwrites_for(requester)
                        apply_member_defaults(overwrite)
                        overwrite.view_channel = True
                        overwrite.connect = True
                        await channel.set_permissions(
                            requester,
                            overwrite=overwrite,
                            reason=f"Doorbell guest access granted by {manager.id}",
                        )
                        # A failed move must not hide the successfully saved grant.
                        try:
                            await admit(requester, channel, manager)
                        except discord.HTTPException:
                            await self.finish("Guest access saved; automatic move failed.")
                            await self.notify(
                                f"You now have guest access to {channel.mention}. Please join directly; I couldn't move you."
                            )
                            await private_reply(
                                interaction,
                                "Guest access saved, but the move failed. They can join directly.",
                            )
                            return
                    else:
                        await admit(requester, channel, manager)
            except (commands.CommandError, discord.NotFound) as error:
                text = (
                    str(error)
                    if isinstance(error, commands.CommandError)
                    else "The room or requester no longer exists."
                )
                await self.finish("Request cancelled: " + text)
                await self.notify(text)
                await private_reply(interaction, text)
                return
            except discord.HTTPException:
                log.exception(
                    "Room admission failed room_id=%s requester_id=%s", self.room_id, self.requester_id
                )
                await private_reply(
                    interaction,
                    "Discord refused the guest access update. Check my Manage Permissions access, then retry."
                    if add_guest
                    else "Discord refused the move. Check my Move Members and channel access permissions, then retry.",
                )
                return
            await self.finish(f"Request accepted by {manager.mention}.")
            await self.notify(
                f"Your request was accepted. You were moved to {channel.mention}."
                + (" You also have regular guest access now." if add_guest else "")
            )
            await private_reply(interaction, "Accepted and moved into the room.")

    async def on_timeout(self):
        async with self.lock:
            if not self.done:
                await self.finish("Request expired. Automatically ignored after 5 minutes.")
                await self.notify(
                    "Your room request was automatically ignored. You can ring this room again now."
                )
