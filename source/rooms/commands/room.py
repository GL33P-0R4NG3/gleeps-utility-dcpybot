"""Discord command tree and member parsing for /room."""

import logging

import discord
from discord.ext import commands

from rooms.access import RoomAccess
from rooms.delete_room_view import DeleteRoomView

log = logging.getLogger(__name__)


class RoomCommands(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.access = RoomAccess(bot)

    @commands.hybrid_group(name="room", invoke_without_command=True, fallback="help")
    @discord.app_commands.guild_only()
    @commands.guild_only()
    async def room(self, ctx):
        """Create, manage, or delete bot-managed voice rooms."""
        await ctx.send_help(ctx.command)

    @room.command(name="private", aliases=["semi"])
    @commands.guild_only()
    async def private(self, ctx, *, name: str):
        """Create an owner-only room: g!room private Room name. One per person."""
        service = self.bot.get_cog("PrivateRooms")
        channel = await service.create_room(ctx.author, getattr(ctx.channel, "category", None), name)
        await ctx.reply(
            f"Your room is ready: {channel.mention}. "
            "You'll find a welcome message and setup help in its chat.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @room.command(name="fix")
    @commands.guild_only()
    async def fix(self, ctx, channel: discord.VoiceChannel | None = None):
        """Restore owner management; administrators can select another owner's room."""
        await self.access.repair_owner(ctx, channel)

    @room.command(name="ring")
    @commands.guild_only()
    async def ring(self, ctx, channel: discord.VoiceChannel):
        """From the waiting lobby, ask to join an occupied private room."""
        try:
            await self.bot.get_cog("RoomRinging").ring(ctx, channel)
        except commands.CommandError as error:
            await ctx.reply(
                str(error), ephemeral=True, delete_after=60, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.NotFound:
            await ctx.reply(
                "The room, lobby or member no longer exists. Please choose an available private room.",
                ephemeral=True,
                delete_after=60,
            )
        except discord.HTTPException:
            log.exception("Doorbell request failed guild_id=%s channel_id=%s", ctx.guild.id, channel.id)
            await ctx.reply(
                "Discord couldn't deliver the ring. Check the bot's channel permissions and try again.",
                ephemeral=True,
                delete_after=60,
            )

    async def parse_members(self, ctx, text):
        tokens = text.replace(",", " ").split()
        if not tokens or len(tokens) > 25:
            raise commands.BadArgument(
                "Mention between 1 and 25 members or roles, separated by spaces or commas."
            )
        members = {}
        for token in tokens:
            if token.startswith("<@&"):
                member = await commands.RoleConverter().convert(ctx, token)
            else:
                try:
                    member = await commands.MemberConverter().convert(ctx, token)
                except commands.MemberNotFound:
                    member = await commands.RoleConverter().convert(ctx, token)
            members[member.id] = member
        return list(members.values())

    @room.group(name="manager", invoke_without_command=True)
    @commands.guild_only()
    async def manager(self, ctx):
        """Add or remove room managers."""
        await ctx.send_help(ctx.command)

    @manager.command(name="add")
    @commands.guild_only()
    @discord.app_commands.describe(members="Members or roles: mentions separated by spaces or commas")
    async def manager_add(self, ctx, channel: discord.VoiceChannel, *, members: str):
        """Grant listed members or roles room management and join access."""
        await self.access.update_members(
            ctx, channel, await self.parse_members(ctx, members), management=True, enabled=True
        )

    @manager.command(name="remove")
    @commands.guild_only()
    @discord.app_commands.describe(members="Members or roles: mentions separated by spaces or commas")
    async def manager_remove(self, ctx, channel: discord.VoiceChannel, *, members: str):
        """Remove management, leaving listed members or roles as openers."""
        await self.access.update_members(
            ctx, channel, await self.parse_members(ctx, members), management=True, enabled=False
        )

    @room.group(name="opener", invoke_without_command=True)
    @commands.guild_only()
    async def opener(self, ctx):
        """Manage who can open hidden rooms without managing them."""
        await ctx.send_help(ctx.command)

    @opener.command(name="add")
    @commands.guild_only()
    @discord.app_commands.describe(members="Members or roles: mentions separated by spaces or commas")
    async def opener_add(self, ctx, channel: discord.VoiceChannel, *, members: str):
        """Grant opening and joining without granting management."""
        await self.access.update_members(
            ctx, channel, await self.parse_members(ctx, members), opener=True, enabled=True
        )

    @opener.command(name="remove")
    @commands.guild_only()
    @discord.app_commands.describe(members="Members or roles: mentions separated by spaces or commas")
    async def opener_remove(self, ctx, channel: discord.VoiceChannel, *, members: str):
        """Downgrade openers to guests; managers must be demoted first."""
        await self.access.update_members(
            ctx, channel, await self.parse_members(ctx, members), opener=True, enabled=False
        )

    @room.group(name="user", invoke_without_command=True)
    @commands.guild_only()
    async def user(self, ctx):
        """Add or remove room join access."""
        await ctx.send_help(ctx.command)

    @user.command(name="add")
    @commands.guild_only()
    @discord.app_commands.describe(members="Members or roles: mentions separated by spaces or commas")
    async def user_add(self, ctx, channel: discord.VoiceChannel, *, members: str):
        """Let listed members or roles join without granting room management."""
        await self.access.update_members(
            ctx, channel, await self.parse_members(ctx, members), management=False, enabled=True
        )

    @user.command(name="remove")
    @commands.guild_only()
    @discord.app_commands.describe(members="Members or roles: mentions separated by spaces or commas")
    async def user_remove(self, ctx, channel: discord.VoiceChannel, *, members: str):
        """Delete permission entries and stored opener access; other grants still apply."""
        await self.access.update_members(
            ctx, channel, await self.parse_members(ctx, members), enabled=False, remove_entry=True
        )

    @user.command(name="deny")
    @commands.guild_only()
    @discord.app_commands.describe(members="Members or roles: mentions separated by spaces or commas")
    async def user_deny(self, ctx, channel: discord.VoiceChannel, *, members: str):
        """Explicitly deny joining and management and remove stored opener access."""
        await self.access.update_members(ctx, channel, await self.parse_members(ctx, members), enabled=False)

    @room.command(name="delete")
    @commands.guild_only()
    async def delete(self, ctx, channel: discord.VoiceChannel):
        """Ask for confirmation before permanently deleting a room and its saved preset."""
        mode, _ = await self.access.managed_room(channel, ctx.author)
        view = DeleteRoomView(self.access, ctx.author.id, ctx.guild.id, channel.id)
        view.message = await ctx.reply(
            f"Delete **{channel.name}** ({mode})? This permanently removes the channel, "
            "its chat history and room settings. A temporary room's saved preset is also cleared. "
            "Access roles are kept. Click Continue within 60 seconds; Cancel or no response keeps the room. "
            "Discord's native Delete Channel action cannot be intercepted by the bot.",
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
        )
