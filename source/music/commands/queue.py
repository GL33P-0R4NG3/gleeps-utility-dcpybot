"""Browse or clear the pending tracks of the current guild's music session."""

import re

import discord
from discord.ext import commands

from music.commands.playback import Music
from music.queue_view import QueueView


class QueueCommands(commands.Cog):
    """Use the playback cog's sessions and music role checks for queue operations."""

    def __init__(self, music: Music):
        self.music = music

    @commands.hybrid_group(name="queue", invoke_without_command=True)
    @discord.app_commands.guild_only()
    @commands.guild_only()
    async def queue_group(self, ctx):
        """View and manage the music queue."""
        await ctx.reply("Use /queue list or /queue clear.")

    @queue_group.command(name="list")
    @commands.guild_only()
    async def queue_list(self, ctx, page: int = 1):
        """Show what's playing and browse the live waiting list."""
        session = self.music.sessions.get(ctx.guild.id)
        if not session or session.closing:
            await ctx.reply("There is no music session in this server.")
            return
        if not ctx.author.guild_permissions.administrator and (
            not ctx.author.voice or ctx.author.voice.channel != session.voice.channel
        ):
            await ctx.reply("Join my music channel to view its queue.")
            return
        view = QueueView(session, page, ctx.author.id)
        session.views.add(view)
        view.message = await ctx.reply(embed=view.render(), view=view, ephemeral=True)
        view.refresh()  # Include changes made while Discord was sending the reply.

    @queue_group.command(name="clear")
    @commands.guild_only()
    async def queue_clear(self, ctx, *, positions: str):
        """Remove waiting songs by their current positions, or enter all."""
        if not await self.music.allowed(ctx):
            await ctx.reply("You need the music role or Administrator permission to clear tracks.")
            return
        session = self.music.sessions.get(ctx.guild.id)
        if not session or session.closing:
            await ctx.reply("There is no music session in this server.")
            return
        if not ctx.author.guild_permissions.administrator and (
            not ctx.author.voice or ctx.author.voice.channel != session.voice.channel
        ):
            await ctx.reply("Join my music channel first.")
            return
        if positions.strip().lower() == "all":
            selected = list(session.pending)
        else:
            parts = [part.strip().removeprefix("#") for part in positions.split(",")]
            if not all(re.fullmatch(r"[1-9][0-9]{0,15}", part) for part in parts):
                await ctx.reply("Enter all or comma-separated queue positions, for example 20,50,56.")
                return
            selected = set(map(int, parts))
            # Map every position before removing anything; lower positions may shift.
            snapshot = list(session.pending)
            if any(position > len(snapshot) for position in selected):
                await ctx.reply(
                    "A position is outside the current queue. Nothing was removed. Check /queue list."
                )
                return
            selected = [snapshot[position - 1] for position in selected]
        removed = session.remove(selected)
        await ctx.reply(f"Removed {removed} waiting " + ("track." if removed == 1 else "tracks."))
