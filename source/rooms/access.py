"""Authorize and apply room changes while preserving direct Discord permission edits."""

import logging

import discord
from discord.ext import commands

from rooms.permissions import (
    ROOM_MODERATION_PERMISSIONS,
    ROOM_PERMISSIONS,
    apply_member_defaults,
    can_manage_room,
    has_manage_channels,
    visibility_overwrites,
)

log = logging.getLogger(__name__)


class RoomAccess:
    """Share current permission checks across commands and deletion confirmations."""

    def __init__(self, bot):
        self.bot = bot

    async def managed_room(self, channel, member):
        row = await self.bot.db.temporary_rooms.get(channel.guild.id, channel.id)
        mode = "temporary"
        if row is None:
            row = await self.bot.db.private_rooms.get(channel.guild.id, channel.id)
            mode = "private"
        if row is None:
            raise commands.BadArgument("This channel is not a room managed by this bot.")
        if not can_manage_room(channel, member, row["owner_id"]):
            raise commands.CheckFailure(
                "Only the room owner, room managers, or server administrators can do that."
            )
        return mode, row

    async def repair_owner(self, ctx, channel: discord.VoiceChannel | None = None):
        """Restore owner management; administrators can select another owner's room."""
        if channel is None:
            # Even administrators default only to their own rooms.
            private = [
                dict(row, room_label="Private")
                for row in await self.bot.db.private_rooms.list(ctx.guild.id)
                if row["owner_id"] == ctx.author.id
            ]
            temporary = [
                dict(row, room_label="Temporary")
                for row in await self.bot.db.temporary_rooms.list_by_owner(ctx.guild.id, ctx.author.id)
            ]
            owned = private + temporary
            if not owned:
                await ctx.reply("You don't own a room in this server yet.")
                return
            if len(owned) != 1:
                choices = "\n".join(f"**{row['room_label']}**: <#{row['channel_id']}>" for row in owned)
                await ctx.reply(
                    "Which room would you like to repair?\n"
                    + choices
                    + "\nUse `/room fix` and select the room in **channel**, "
                    "or use `g!room fix #room`.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return
            channel_id = owned[0]["channel_id"]
        else:
            channel_id = channel.id
        service = self.bot.get_cog("PrivateRooms")
        async with service.lock(("channel", channel_id)):
            row = await self.bot.db.private_rooms.get(ctx.guild.id, channel_id)
            if row is None:
                row = await self.bot.db.temporary_rooms.get(ctx.guild.id, channel_id)
            is_admin = ctx.author.id == ctx.guild.owner_id or ctx.author.guild_permissions.administrator
            if row is None or (row["owner_id"] != ctx.author.id and not is_admin):
                await ctx.reply(
                    "Only the recorded owner or a server administrator can repair this room's permissions."
                )
                return
            try:
                current = await ctx.guild.fetch_channel(channel_id)
            except discord.NotFound:
                await ctx.reply("That room has been deleted, so there are no permissions to repair.")
                return
            owner = ctx.author
            if row["owner_id"] != ctx.author.id:
                try:
                    owner = await ctx.guild.fetch_member(row["owner_id"])
                except discord.NotFound:
                    await ctx.reply("The recorded owner has left this server. No permissions were changed.")
                    return
            if has_manage_channels(current, owner):
                await ctx.reply(
                    "You already have Manage Channel permission for that room. Nothing changed."
                    if owner.id == ctx.author.id
                    else "The owner already has Manage Channel permission. Nothing changed."
                )
                return
            overwrite = current.overwrites_for(owner)
            overwrite.manage_channels = True
            await current.set_permissions(
                owner, overwrite=overwrite, reason=f"Owner management repaired by {ctx.author.id}"
            )
        log.info(
            "Owner management restored guild_id=%s channel_id=%s owner_id=%s",
            ctx.guild.id,
            channel_id,
            owner.id,
        )
        await ctx.reply(
            f"The owner's Manage Channel permission for <#{channel_id}> is restored.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def update_members(
        self, ctx, channel, members, *, management=False, enabled, opener=False, remove_entry=False
    ):
        """Serialize access edits with visibility changes and recheck the caller against the current channel.

        Removing an entry restores inherited access. A denial keeps an explicit Connect restriction."""
        service = self.bot.get_cog("PrivateRooms")
        changed, skipped_managers, skipped_others = [], [], []
        async with service.lock(("channel", channel.id)):
            current = await ctx.guild.fetch_channel(channel.id)
            mode, row = await self.managed_room(current, ctx.author)
            if not enabled and not opener and any(member.id == row["owner_id"] for member in members):
                raise commands.BadArgument(
                    "The room owner's access and management cannot be revoked with this command."
                )
            previous_openers = await self.bot.db.private_rooms.list_openers(ctx.guild.id, channel.id)
            openers = set(previous_openers)
            overwrites = current.overwrites
            for member in members:
                is_manager = can_manage_room(current, member, row["owner_id"], overwrites=overwrites)
                if opener and not enabled:
                    if is_manager:
                        skipped_managers.append(member)
                        continue
                    if member.id not in openers:
                        skipped_others.append(member)
                        continue
                if management and not enabled and not is_manager:
                    skipped_others.append(member)
                    continue
                if remove_entry:
                    if member not in overwrites and member.id not in openers:
                        skipped_others.append(member)
                        continue
                    overwrites.pop(member, None)
                    openers.discard(member.id)
                    changed.append(member)
                    continue
                overwrite = overwrites.setdefault(member, discord.PermissionOverwrite())
                if enabled and not management:
                    apply_member_defaults(overwrite)
                if management:
                    if enabled:
                        overwrite.update(**ROOM_PERMISSIONS)
                    else:
                        overwrite.update(**dict.fromkeys(ROOM_MODERATION_PERMISSIONS, False))
                    overwrite.connect = True
                    overwrite.view_channel = True
                    openers.add(member.id)  # Demoting a manager leaves explicit opener access.
                    if not enabled:
                        overwrite.manage_permissions = False
                elif opener:
                    overwrite.connect = True
                    overwrite.view_channel = True
                    if enabled:
                        openers.add(member.id)
                    else:
                        openers.discard(member.id)
                else:
                    overwrite.connect = enabled
                    if enabled:
                        overwrite.view_channel = True
                    else:
                        overwrite.update(**dict.fromkeys(ROOM_MODERATION_PERMISSIONS, False))
                        openers.discard(member.id)
                changed.append(member)
            if changed:
                if mode == "private":
                    overwrites = visibility_overwrites(
                        current,
                        row["owner_id"],
                        bool(row["hidden"]),
                        source_overwrites=overwrites,
                        opener_ids=openers,
                    )
                # Keep persistence and the API edit consistent if Discord rejects it.
                # Reconciliation uses the same lock and cannot observe this intermediate state.
                await self.bot.db.private_rooms.replace_openers(ctx.guild.id, channel.id, openers)
                try:
                    await current.edit(
                        overwrites=overwrites, reason=f"Room member permissions updated by {ctx.author.id}"
                    )
                except Exception:
                    await self.bot.db.private_rooms.replace_openers(
                        ctx.guild.id, channel.id, previous_openers
                    )
                    raise
        action = (
            "Management"
            if management
            else "Opener access"
            if opener
            else "Join access"
            if enabled
            else "All room access"
        )
        text = f"{action} {'granted' if enabled else 'revoked'} for {len(changed)} member(s)/role(s)."
        if remove_entry:
            text = f"Removed permission entries and stored opener access for {len(changed)} member(s)/role(s). Other grants still apply."
        elif not management and not opener and not enabled:
            text = f"Explicitly denied joining and management for {len(changed)} member(s)/role(s). Role denies do not override other role or personal allows."
        if management and not enabled and changed:
            text += " They remain openers and can still open and join the room."
        elif opener and not enabled and changed:
            text += " They remain guests and can join while the room is visible."
        if skipped_managers:
            names = ", ".join(
                f"<@&{member.id}>" if isinstance(member, discord.Role) else f"<@{member.id}>"
                for member in skipped_managers
            )
            text += f"\nSkipped {names}: they are room managers, which includes opener access. Remove their manager permission first, then remove opener access."
        if skipped_others:
            text += (
                "\nAlready without that permission: "
                + ", ".join(
                    f"<@&{member.id}>" if isinstance(member, discord.Role) else f"<@{member.id}>"
                    for member in skipped_others
                )
                + "."
            )
        await ctx.reply(text, allowed_mentions=discord.AllowedMentions.none())
