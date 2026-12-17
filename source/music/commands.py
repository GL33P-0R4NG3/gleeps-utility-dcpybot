"""Discord music commands, access checks and the lifetime of each guild's voice connection."""

import asyncio
import logging
import re
import shutil
from weakref import WeakValueDictionary

import discord
from discord.ext import commands

from music.playback import Request, Track, log_voice_state, wait_for_voice_encryption
from music.queue import IDLE_TIMEOUT, Session, next_track
from music.views import QueueView
from music.youtube import youtube_query


def missing_playback_tools():
    return [tool for tool in ("ffmpeg", "yt-dlp") if shutil.which(tool) is None]


class Music(commands.Cog):
    """Coordinate one music worker per guild and share voice availability with the AFK commands."""

    def __init__(self):
        self.sessions = {}
        self.locks = WeakValueDictionary()

    async def cog_load(self):
        log = logging.getLogger(__name__)
        missing = missing_playback_tools()
        if missing:
            log.warning("Music playback unavailable. Missing from PATH: %s", ", ".join(missing))
        elif shutil.which("deno") is None:
            log.warning("Deno missing from PATH. Some YouTube tracks may fail to load.")

    async def allowed(self, ctx):
        if ctx.author.guild_permissions.administrator:
            return True
        settings = await ctx.bot.db.guilds.get_settings(ctx.guild.id)
        return any(role.id == settings.get("PlayRoleID") for role in ctx.author.roles)

    @commands.hybrid_command()
    @discord.app_commands.guild_only()
    @discord.app_commands.default_permissions(administrator=True)
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def setplayrole(self, ctx, role: discord.Role = None):
        """Choose who can play music. Omit the role for administrators only."""
        await ctx.bot.db.guilds.set_play_role(ctx.guild.id, role.id if role else None)
        await ctx.reply(
            f"{role.mention} and administrators can play music."
            if role
            else "Only administrators can play music.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.hybrid_command()
    @discord.app_commands.guild_only()
    @commands.guild_only()
    async def play(self, ctx, *, query: str):
        """Queue a YouTube link or song name in your voice channel."""
        if not await self.allowed(ctx):
            await ctx.reply("You need this server's music role or Administrator permission to play music.")
            return
        youtube_query(query)  # Validate locally; only the worker contacts YouTube.
        guild_id = ctx.guild.id
        async with self.locks.setdefault(guild_id, asyncio.Lock()):
            channel = ctx.author.voice.channel if ctx.author.voice else None
            if not isinstance(channel, discord.VoiceChannel):
                await ctx.reply("Join a voice channel first.")
                return
            session = self.sessions.get(guild_id)
            if session:
                if session.closing or session.voice.channel != channel or not session.voice.is_connected():
                    await ctx.reply("Join my active music channel, or try again after I disconnect.")
                    return
            else:
                if ctx.guild.voice_client is not None or guild_id in ctx.bot.voice_activity:
                    await ctx.reply("I already have a voice session in this server.")
                    return
                perms = channel.permissions_for(ctx.guild.me)
                if not (perms.connect and perms.speak):
                    await ctx.reply("I need Connect and Speak in your voice channel.")
                    return
            missing = missing_playback_tools()
            if missing:
                await ctx.reply(
                    f"Music playback is unavailable. The bot can't find "
                    f"{', '.join(missing)} on its PATH. Please tell the bot owner."
                )
                return
            if session is None:
                ctx.bot.voice_activity[guild_id] = "music"
                try:
                    voice = await channel.connect(self_deaf=True, reconnect=False)
                except BaseException:
                    ctx.bot.voice_activity.pop(guild_id, None)
                    raise
                session = self.sessions[guild_id] = Session(voice)
                session.worker = asyncio.create_task(self.run_session(ctx.bot, guild_id, session))
            request = Request(query, ctx.channel)
            if not session.enqueue(request):
                await ctx.reply("This server has 1,000 tracks waiting. Please wait for a spot to open.")
                return
            position = len(session.pending)
        await ctx.reply(f"Added to the music queue at position #{position}.")

    async def run_session(self, bot, guild_id, session):
        """Play queued requests until cancellation or disconnect, preserving pauses across skips.

        On exit, release the active and prefetched tracks and return the voice slot to the guild."""
        voice = session.voice
        loop = asyncio.get_running_loop()
        upcoming = asyncio.create_task(next_track(session))
        try:
            while True:
                track = await upcoming
                upcoming = None
                try:
                    ready = await wait_for_voice_encryption(voice)
                    if track.request.id not in session.pending:
                        upcoming = asyncio.create_task(next_track(session))
                        continue
                    if not ready:
                        log_voice_state("encryption-unavailable", voice, track.source)
                        await track.request.report(
                            "Voice encryption is unavailable. Ending this music session."
                        )
                        break
                    finished = loop.create_future()

                    def finish(error, future=finished):
                        if not future.done():
                            future.set_result(error)

                    session.playing = True
                    session.current = track
                    session.remove([track.request.id])
                    upcoming = asyncio.create_task(next_track(session))
                    # A skipped-to song stays at its first packet until explicitly resumed.
                    while session.pause_timer and not track.skipped:
                        await session.changed.wait()
                    if track.skipped:
                        continue
                    log_voice_state("start", voice, track.source)
                    voice.play(
                        track.source,
                        after=lambda error, callback=finish: loop.call_soon_threadsafe(callback, error),
                    )
                    track.playing = True
                    await track.request.report(
                        f"Playing **{discord.utils.escape_markdown(track.title)}** in {voice.channel.mention}."
                    )
                    error = await finished
                    log_voice_state("end", voice, track.source)
                    if not track.skipped and (error or track.download.poll() not in (None, 0)):
                        await track.request.report(
                            f"Playback failed for **{discord.utils.escape_markdown(track.title)}**. Skipping."
                        )
                except discord.ClientException:
                    await track.request.report(
                        f"Could not play **{discord.utils.escape_markdown(track.title)}**. Skipping."
                    )
                finally:
                    if track.playing and (not finished.done() or finished.cancelled()):
                        voice.stop()
                    if not track.skipped or not session.pending:
                        session.cancel_pause_timer()
                    session.playing = False
                    session.current = None
                    session.remove([track.request.id])
                    session.notify()
                    await asyncio.to_thread(track.close)
                    session.check_idle()
                if upcoming is None:
                    upcoming = asyncio.create_task(next_track(session))
        finally:
            session.closing = True
            session.cancel_pause_timer()
            session.pending.clear()
            session.notify()
            session.cancel_idle()
            try:
                if upcoming is not None:
                    upcoming.cancel()
                    (result,) = await asyncio.gather(upcoming, return_exceptions=True)
                    if isinstance(result, Track):
                        await asyncio.to_thread(result.close)
                if voice.guild.voice_client is voice:
                    await voice.disconnect(force=True)
            finally:
                self.sessions.pop(guild_id, None)
                bot.voice_activity.pop(guild_id, None)

    async def playback_session(self, ctx):
        if not await self.allowed(ctx):
            await ctx.reply("You need the music role or Administrator permission to control playback.")
            return None
        session = self.sessions.get(ctx.guild.id)
        if session is None or session.closing or session.current is None:
            await ctx.reply("There is no current song to control.")
            return None
        if not ctx.author.guild_permissions.administrator and (
            not ctx.author.voice or ctx.author.voice.channel != session.voice.channel
        ):
            await ctx.reply("Join my music channel first.")
            return None
        return session

    @commands.hybrid_command()
    @discord.app_commands.guild_only()
    @commands.guild_only()
    async def stop(self, ctx):
        """Pause the current song in place. Use /resume to continue."""
        session = await self.playback_session(ctx)
        if session is None:
            return
        if session.pause_timer or session.voice.is_paused():
            await ctx.reply("Already paused. Use /resume to continue.")
        elif session.voice.is_playing():
            session.voice.pause()
            session.pause_timer = asyncio.get_running_loop().call_later(IDLE_TIMEOUT, session.expire)
            session.notify()
            await ctx.reply("Paused. Use /resume to continue.")
        else:
            await ctx.reply("The song is already ending.")

    @commands.hybrid_command()
    @discord.app_commands.guild_only()
    @commands.guild_only()
    async def resume(self, ctx):
        """Continue the paused song from the same position."""
        session = await self.playback_session(ctx)
        if session is None:
            return
        if not session.pause_timer and not session.voice.is_paused():
            await ctx.reply("Playback isn't paused.")
            return
        if session.voice.is_paused():
            session.voice.resume()
        session.cancel_pause_timer()
        session.notify()
        await ctx.reply("Playback resumed.")

    @commands.hybrid_command()
    @discord.app_commands.guild_only()
    @commands.guild_only()
    async def skip(self, ctx):
        """Skip the current song, including a paused song."""
        session = await self.playback_session(ctx)
        if session is None:
            return
        track = session.current
        held = bool(session.pause_timer and not track.playing)
        if track.skipped or not (held or session.voice.is_playing() or session.voice.is_paused()):
            await ctx.reply("The song is already ending.")
            return
        track.skipped = True
        has_next = bool(session.pending)
        keep_paused = bool(session.pause_timer and has_next)
        if not keep_paused:
            session.cancel_pause_timer()
        if held:
            session.notify()
        else:
            session.voice.stop()
            await asyncio.to_thread(track.source.cleanup)
        if keep_paused:
            await ctx.reply("Skipped. The next song will wait at the beginning until /resume.")
        else:
            await ctx.reply(
                "Skipped the current song." if has_next else "Playback stopped. The queue is empty."
            )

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
        session = self.sessions.get(ctx.guild.id)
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
        if not await self.allowed(ctx):
            await ctx.reply("You need the music role or Administrator permission to clear tracks.")
            return
        session = self.sessions.get(ctx.guild.id)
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

    async def stop_session(self, session):
        """Wait for the worker to release its audio processes and voice connection before returning."""
        if not session.closing:
            session.closing = True
            await asyncio.sleep(0)  # Let a newly scheduled worker enter its cleanup block.
            session.worker.cancel()
        await asyncio.gather(session.worker, return_exceptions=True)

    @commands.hybrid_command()
    @discord.app_commands.guild_only()
    @commands.guild_only()
    async def leave(self, ctx):
        """End the music session and clear its queue."""
        if not await self.allowed(ctx):
            await ctx.reply("You need this server's music role or Administrator permission to end music.")
            return
        session = self.sessions.get(ctx.guild.id)
        if session is None:
            await ctx.reply("There is no music session to end.")
            return
        if not ctx.author.guild_permissions.administrator and (
            not ctx.author.voice or ctx.author.voice.channel != session.voice.channel
        ):
            await ctx.reply("Join my music channel first.")
            return
        await self.stop_session(session)
        await ctx.reply("Music disconnected and the queue was cleared.")

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        session = self.sessions.get(member.guild.id)
        if session and member.id == member.guild.me.id and before.channel and after.channel is None:
            if not session.closing:
                await self.stop_session(session)

    async def cog_unload(self):
        await asyncio.gather(*(self.stop_session(session) for session in list(self.sessions.values())))
