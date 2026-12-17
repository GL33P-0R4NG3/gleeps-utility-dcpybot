"""Bot composition and Discord command entry points."""

import logging

import discord
from discord.ext import commands

from data.database import Database
from music.commands.playback import Music
from music.commands.queue import QueueCommands
from rooms.commands.room import RoomCommands
from rooms.commands.set_lobby import set_lobby
from rooms.help import RoomHelpView
from rooms.private import PrivateRooms
from rooms.ringing.service import RoomRinging
from rooms.temporary import TemporaryRooms
from utilities.idle_voice import IdleVoice
from utilities.sql_console import SQLConsole

log = logging.getLogger(__name__)


class UtilityBot(commands.Bot):
    """Share one database across cogs and coordinate music and AFK voice use per guild."""

    def __init__(self, db=None):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(command_prefix="g!", intents=intents)
        self.db = db if db is not None else Database()
        self.voice_activity: dict[int, str] = {}
        self.before_invoke(self.defer_slash_response)

    async def defer_slash_response(self, ctx):
        # Room creation and DB operations can exceed Discord's response deadline.
        if ctx.interaction is not None:
            await ctx.defer(ephemeral=True)

    async def setup_hook(self):
        """Initialize storage and register all commands before syncing the global command tree."""
        await self.db.init()
        self.add_view(RoomHelpView())
        await self.add_cog(TemporaryRooms(self, self.db))
        await self.add_cog(PrivateRooms(self, self.db))
        await self.add_cog(RoomRinging(self))
        await self.add_cog(RoomCommands(self))
        await self.add_cog(SQLConsole(self))
        await self.add_cog(IdleVoice())
        music = Music()
        await self.add_cog(music)
        await self.add_cog(QueueCommands(music))
        self.add_command(set_lobby.copy())
        synced = await self.tree.sync()
        log.info("Slash commands registered count=%s", len(synced))

    async def on_ready(self):
        log.info("Bot ready user_id=%s", self.user.id)

    async def on_command_error(self, ctx, error):
        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, commands.NotOwner):
            await ctx.reply("Only the bot owner can use this command.")
        elif isinstance(error, commands.UserInputError):
            await ctx.reply(
                f"{error}\nUse `g!help {ctx.command.qualified_name}` for command syntax.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        elif isinstance(error, commands.CheckFailure):
            await ctx.reply(
                str(error) or "You do not have permission to use this command.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            original = getattr(error, "original", error)
            log.error(
                "Command failed command=%s guild_id=%s",
                ctx.command,
                getattr(ctx.guild, "id", None),
                exc_info=(type(original), original, original.__traceback__),
            )
            await ctx.reply("The command failed. The error has been logged; please try again later.")


BOT = UtilityBot()
