"""Room deletion prompts recheck permissions when the user confirms."""

import logging

import discord
from discord.ext import commands

log = logging.getLogger(__name__)


class DeleteRoomView(discord.ui.View):
    def __init__(self, access, actor_id, guild_id, channel_id):
        super().__init__(timeout=60)
        self.access = access
        self.actor_id = actor_id
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.message = None
        self.used = False

    async def interaction_check(self, interaction):
        if interaction.user.id != self.actor_id:
            await interaction.response.send_message(
                "This confirmation belongs to another member.", ephemeral=True
            )
            return False
        return True

    async def finish(self, text):
        for child in self.children:
            child.disabled = True
        self.stop()
        if self.message is not None:
            try:
                await self.message.edit(content=text, view=self)
            except discord.HTTPException:
                pass  # The confirmation itself may have lived in the deleted room.

    @discord.ui.button(label="Continue — delete room", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if self.used:
            await interaction.response.send_message(
                "This confirmation has already been handled.", ephemeral=True
            )
            return
        self.used = True
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            guild = self.access.bot.get_guild(self.guild_id)
            if guild is None:
                raise commands.BadArgument("The server is currently unavailable; the room was kept.")
            # Check current membership and permissions again, not those at prompt time.
            member = await guild.fetch_member(interaction.user.id)
            channel = guild.get_channel(self.channel_id)
            if channel is None:
                channel = await guild.fetch_channel(self.channel_id)
            mode, row = await self.access.managed_room(channel, member)
            await channel.delete(reason=f"Room deletion confirmed by {member.id}")
            if mode == "temporary":
                await self.access.bot.db.temporary_rooms.delete(guild.id, row["lobby_id"], channel.id)
                await self.access.bot.db.temporary_rooms.delete_user_settings(
                    guild.id, row["lobby_id"], row["owner_id"]
                )
            else:
                await self.access.bot.db.private_rooms.delete(guild.id, channel.id)
            text = "Room deleted. Its access role, if any, was kept."
            log.info(
                "Room deletion confirmed guild_id=%s channel_id=%s actor_id=%s",
                guild.id,
                channel.id,
                member.id,
            )
        except commands.CommandError as error:
            text = str(error)
        except discord.NotFound:
            text = "The room or member no longer exists. Cleanup will reconcile any remaining records."
        except discord.Forbidden:
            text = "Discord denied the operation. Check the bot's permissions; no successful deletion was confirmed."
        except Exception:
            log.exception("Confirmed room deletion failed channel_id=%s", self.channel_id)
            text = "Deletion could not be completed cleanly. The error has been logged."
        await self.finish(text)
        try:
            await interaction.followup.send(text, ephemeral=True)
        except discord.HTTPException:
            pass

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if self.used:
            await interaction.response.send_message(
                "This confirmation has already been handled.", ephemeral=True
            )
            return
        self.used = True
        await interaction.response.send_message("Cancelled. The room was kept.", ephemeral=True)
        await self.finish("Deletion cancelled. The room was kept.")

    async def on_timeout(self):
        if not self.used:
            self.used = True
            await self.finish("Confirmation expired. The room was kept.")
