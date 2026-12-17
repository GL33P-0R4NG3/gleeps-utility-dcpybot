"""Translate Discord buttons and modal submissions into decisions on a single request."""

import time

import discord
from discord.ext import commands

from rooms.ringing import REQUEST_TIMEOUT


async def private_reply(interaction, text: str, *, view=None):
    # Webhook.send rejects an explicit None view; omit it for plain replies.
    options = {"view": view} if view is not None else {}
    message = await interaction.followup.send(
        text, ephemeral=True, wait=True, allowed_mentions=discord.AllowedMentions.none(), **options
    )
    await message.delete(delay=REQUEST_TIMEOUT)
    return message


class RingConfirmation(discord.ui.View):
    def __init__(self, request, actor_id: int):
        super().__init__(timeout=60)
        self.request = request
        self.actor_id = actor_id
        self.message = None

    async def interaction_check(self, interaction):
        if interaction.user.id != self.actor_id:
            await interaction.response.send_message(
                "This confirmation belongs to another manager.", ephemeral=True, delete_after=60
            )
            return False
        return True

    @discord.ui.button(label="Confirm deny", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        await self.request.decide(interaction, allow=False, block=True)
        if self.request.done:
            self.stop()
            if self.message is not None:
                await self.message.edit(content="Request handled.", view=None)
                await self.message.delete(delay=10)

    @discord.ui.button(label="Go back", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(
            content="Cancelled. Choose an action on the original request.", view=None
        )
        if self.message is not None:
            await self.message.delete(delay=10)

    async def on_timeout(self):
        if self.message is not None:
            try:
                await self.message.delete()
            except discord.HTTPException:
                pass


class IgnoreReasonModal(discord.ui.Modal, title="Ignore room request"):
    reason = discord.ui.TextInput(
        label="Reason (optional)", required=False, max_length=500, style=discord.TextStyle.paragraph
    )

    def __init__(self, request):
        super().__init__(timeout=REQUEST_TIMEOUT)
        self.request = request

    async def on_submit(self, interaction):
        await self.request.decide(interaction, allow=False, reason=str(self.reason).strip())


class RingView(discord.ui.View):
    def __init__(self, request):
        super().__init__(timeout=REQUEST_TIMEOUT)
        self.request = request

    async def on_timeout(self):
        await self.request.on_timeout()

    @discord.ui.button(label="Allow", style=discord.ButtonStyle.success)
    async def allow(self, interaction, button):
        await self.request.decide(interaction, allow=True)

    @discord.ui.button(label="Ignore", style=discord.ButtonStyle.secondary)
    async def ignore(self, interaction, button):
        await self.request.decide(interaction, allow=False)

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger)
    async def deny(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.request.manager(interaction)
        except (commands.CommandError, discord.HTTPException):
            await private_reply(
                interaction,
                "You cannot respond to this request. An owner/manager, or a room occupant when none is present, must handle it.",
            )
            return
        if self.request.done or time.monotonic() >= self.request.deadline:
            await private_reply(interaction, "This request has expired or was already handled.")
            return
        view = RingConfirmation(self.request, interaction.user.id)
        view.message = await private_reply(
            interaction,
            "Deny this person access to this room? This sets an explicit Connect deny and blocks future rings here. "
            "Go back to keep the request active.",
            view=view,
        )

    @discord.ui.button(label="Ignore with reason", style=discord.ButtonStyle.secondary)
    async def ignore_reason(self, interaction, button):
        # Opening a modal must be the first response, so authorization is repeated
        # on submission rather than delaying this interaction with network calls.
        if self.request.done or time.monotonic() >= self.request.deadline:
            await interaction.response.send_message(
                "This request has expired or was already handled.", ephemeral=True, delete_after=60
            )
            return
        await interaction.response.send_modal(IgnoreReasonModal(self.request))

    @discord.ui.button(label="Add guest", style=discord.ButtonStyle.success)
    async def add_guest(self, interaction, button):
        await self.request.decide(interaction, allow=True, add_guest=True)
