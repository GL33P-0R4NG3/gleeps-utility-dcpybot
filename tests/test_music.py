import asyncio
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
import discord
from discord.ext import commands

from data.database import Database
from music.audio import MusicAudio, Request, Track, wait_for_voice_encryption
from music.commands.playback import Music
from music.commands.queue import QueueCommands
from music.queue_view import QueueView
from music.session import Session, next_track
from music.youtube import COOKIE_FILE, resolve_track, youtube_query
from utilities.idle_voice import IdleVoice


class MusicTests(unittest.IsolatedAsyncioTestCase):
    async def test_prebuffer_absorbs_stall_and_refills_in_order(self):

        stalled = threading.Event()
        resume = threading.Event()
        packets = iter([b"OpusHead", b"OpusTags", b"a", b"b", b"c", b"d", b"e", b""])

        def read_packet():
            packet = next(packets)
            if packet == b"d":
                stalled.set()
                if not resume.wait(2):
                    raise TimeoutError("test producer stalled")
            return packet

        with (
            patch.object(discord.FFmpegOpusAudio, "__init__", return_value=None),
            patch.object(discord.FFmpegOpusAudio, "read", side_effect=read_packet) as reader,
            patch.object(discord.FFmpegOpusAudio, "cleanup"),
            patch.object(MusicAudio, "buffer_frames", 3),
        ):
            audio = MusicAudio("test")
            try:
                self.assertTrue(await asyncio.wait_for(asyncio.to_thread(audio.prime), 2))
                self.assertEqual(reader.call_count, 5)
                self.assertEqual(audio.read(), b"a")
                self.assertTrue(await asyncio.to_thread(stalled.wait, 1))
                self.assertEqual([audio.read(), audio.read()], [b"b", b"c"])
                resume.set()
                self.assertEqual(await asyncio.to_thread(lambda: list(iter(audio.read, b""))), [b"d", b"e"])
                self.assertEqual(audio.frames_read, 5)
            finally:
                resume.set()
                audio.cleanup()

    async def test_voice_encryption_gate(self):
        voice = Mock()
        voice.is_connected.return_value = True
        connection = voice._connection
        connection.dave_protocol_version = 1
        connection.can_encrypt = False
        self.assertFalse(await wait_for_voice_encryption(voice, timeout=0))
        asyncio.get_running_loop().call_soon(setattr, connection, "can_encrypt", True)
        self.assertTrue(await wait_for_voice_encryption(voice))
        connection.dave_protocol_version = 0
        connection.can_encrypt = False
        self.assertTrue(await wait_for_voice_encryption(voice))
        voice.is_connected.return_value = False
        self.assertFalse(await wait_for_voice_encryption(voice))

    def test_inputs(self):
        self.assertEqual(youtube_query("some song"), "ytsearch1:some song")
        self.assertEqual(
            youtube_query("https://youtu.be/dQw4w9WgXcQ?t=30"), "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        )
        with self.assertRaises(commands.BadArgument):
            youtube_query("https://example.org/video")

    async def test_extractor_error_is_distinct_from_empty_search(self):
        link = "https://www.youtube.com/watch?v=YDI3p1hIvdE"
        self.assertEqual(youtube_query(link), link)
        process = Mock(
            returncode=1,
            communicate=AsyncMock(
                return_value=(b"", b"ERROR: Sign in to confirm your age https://example.org/?secret=123")
            ),
        )
        with (
            patch("music.youtube.COOKIE_FILE", new=Mock(is_file=lambda: False)),
            patch(
                "music.youtube.asyncio.create_subprocess_exec", new_callable=AsyncMock, return_value=process
            ),
        ):
            with (
                self.assertLogs("music", level="WARNING"),
                self.assertRaises(commands.CommandError) as caught,
            ):
                await resolve_track(link)
            self.assertIn("confirm your age", str(caught.exception))
            self.assertNotIn("secret", str(caught.exception))
            process.returncode = 0
            with self.assertRaisesRegex(commands.CommandError, "No YouTube video matched"):
                await resolve_track("ytsearch1:song")

    def test_cookie_path_stays_outside_the_repository(self):
        repository = Path(__file__).resolve().parents[1]
        self.assertEqual(COOKIE_FILE, repository.parent / "yt-cookies.txt")

    async def test_optional_cookie_file(self):
        process = Mock(
            returncode=0,
            communicate=AsyncMock(
                return_value=(b'{"title":"song","id":"YDI3p1hIvdE","format_id":"251"}', b"")
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "yt-cookies.txt"
            with (
                patch("music.youtube.COOKIE_FILE", path),
                patch(
                    "music.youtube.asyncio.create_subprocess_exec",
                    new_callable=AsyncMock,
                    return_value=process,
                ) as launch,
            ):
                await resolve_track("ytsearch1:song")
                self.assertNotIn("--cookies", launch.await_args.args)
                path.touch()
                await resolve_track("ytsearch1:song")
                args = launch.await_args.args
                self.assertEqual(args[args.index("--cookies") + 1], str(path))
                process.returncode = 1
                process.communicate.return_value = (b"", b"ERROR: invalid cookie row containing SECRET")
                with self.assertRaises(commands.CommandError) as caught:
                    await resolve_track("ytsearch1:song")
                self.assertNotIn("SECRET", str(caught.exception))

    async def test_role_is_persistent_and_guild_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "test.db"))
            await db.init()
            await db.guilds.set_settings(1, {"custom": True})
            await db.guilds.set_play_role(1, 123)
            self.assertEqual((await db.guilds.get_settings(1))["PlayRoleID"], 123)
            self.assertIsNone((await db.guilds.get_settings(2)).get("PlayRoleID"))
            await db.guilds.set_play_role(1, None)
            settings = await db.guilds.get_settings(1)
            self.assertTrue(settings["custom"])
            self.assertIsNone(settings["PlayRoleID"])

    async def test_missing_tools_do_not_block_startup_or_start_voice(self):
        for missing in (("ffmpeg",), ("yt-dlp",), ("ffmpeg", "yt-dlp")):
            with (
                self.subTest(missing=missing),
                patch(
                    "music.commands.playback.shutil.which",
                    side_effect=lambda tool, missing=missing: None if tool in missing else tool,
                ),
            ):
                cog = Music()
                with self.assertLogs("music", level="WARNING") as logs:
                    await cog.cog_load()
                self.assertIn(", ".join(missing), logs.output[0])
                ctx = Mock(reply=AsyncMock())
                ctx.author.guild_permissions.administrator = True
                ctx.author.voice.channel = Mock(spec=discord.VoiceChannel)
                ctx.guild.voice_client = None
                ctx.bot.voice_activity = {}
                await cog.play.callback(cog, ctx, query="song")
                self.assertIn(", ".join(missing), ctx.reply.await_args.args[0])
                ctx.author.voice.channel.connect.assert_not_called()
                self.assertFalse(ctx.bot.voice_activity)
                self.assertFalse(cog.sessions)

    async def test_existing_session_rechecks_tools_and_recovers_without_restart(self):
        cog = Music()
        ctx = Mock(reply=AsyncMock())
        ctx.author.guild_permissions.administrator = True
        ctx.author.voice.channel = Mock(spec=discord.VoiceChannel)
        voice = Mock(channel=ctx.author.voice.channel)
        session = cog.sessions[ctx.guild.id] = Session(voice)
        with patch("music.commands.playback.shutil.which", return_value=None):
            await cog.play.callback(cog, ctx, query="song")
        self.assertFalse(session.pending)
        with patch(
            "music.commands.playback.shutil.which", side_effect=lambda tool: None if tool == "deno" else tool
        ):
            with self.assertLogs("music", level="WARNING") as logs:
                await cog.cog_load()
            self.assertIn("Deno", logs.output[0])
            await cog.play.callback(cog, ctx, query="song")
        self.assertEqual(len(session.pending), 1)

    async def test_play_role_and_busy_voice_session(self):
        channel = Mock(spec=discord.VoiceChannel)
        ctx = Mock(reply=AsyncMock())
        ctx.author.voice.channel = channel
        ctx.author.guild_permissions.administrator = False
        ctx.bot.voice_activity = {}
        ctx.author.roles = []
        ctx.bot.db.guilds.get_settings = AsyncMock(return_value={"PlayRoleID": 42})
        ctx.guild.change_voice_state = AsyncMock()
        voice = ctx.guild.voice_client
        voice.channel = channel
        voice.is_playing.return_value = voice.is_paused.return_value = False
        voice.play.side_effect = lambda source, after: after(None)
        with (
            patch("music.commands.playback.shutil.which", return_value="tool"),
            patch(
                "music.audio.resolve_track",
                new_callable=AsyncMock,
                return_value=("Song", "YDI3p1hIvdE", "251"),
            ) as lookup,
            patch("music.audio.MusicAudio") as audio,
            patch("music.audio.stream_track") as stream,
        ):
            stream.return_value.poll.return_value = 0
            await Music.play.callback(Music(), ctx, query="song")
            lookup.assert_not_awaited()
            ctx.author.roles = [Mock(id=42)]
            await asyncio.wait_for(Music.play.callback(Music(), ctx, query="song"), 2)
            lookup.assert_not_awaited()
            voice.play.assert_not_called()
            ctx.guild.voice_client = None
            channel.connect = AsyncMock(return_value=voice)
            cog = Music()
            voice.guild = ctx.guild
            ctx.channel.send = AsyncMock()
            await Music.play.callback(cog, ctx, query="song")
            for _ in range(100):
                if stream.return_value.stdout.close.called:
                    break
                await asyncio.sleep(0.01)
            stream.assert_called_once_with("YDI3p1hIvdE", "251")
            audio.assert_called_once_with(stream.return_value.stdout, pipe=True, options="-map 0:a:0 -vn")
            stream.return_value.stdout.close.assert_called_once()
            voice.play.assert_called_once()
            self.assertIn(ctx.guild.id, cog.sessions)
            await cog.leave.callback(cog, ctx)
            self.assertEqual(ctx.bot.voice_activity, {})

    async def test_limit_and_live_positions(self):
        cog = Music()
        queue = QueueCommands(cog)
        ctx = Mock(reply=AsyncMock())
        ctx.author.guild_permissions.administrator = True
        session = cog.sessions[ctx.guild.id] = Session(Mock())
        for n in range(1000):
            self.assertTrue(session.enqueue(Request(f"song {n + 1}", ctx.channel)))
        self.assertFalse(session.enqueue(Request("overflow", ctx.channel)))
        session.remove([1])  # Former #2 becomes #1.
        self.assertTrue(session.enqueue(Request("tail", ctx.channel)))
        await queue.queue_clear.callback(queue, ctx, positions="1,3,3")
        self.assertEqual([r.query for r in list(session.pending.values())[:2]], ["song 3", "song 5"])
        await queue.queue_clear.callback(queue, ctx, positions="1,1000")
        self.assertEqual(len(session.pending), 998)
        view = QueueView(session, 1, 1)
        self.assertIn("**#1** \u00b7 song 3", view.render().fields[1].value)
        view.page = 100
        self.assertIn("tail", view.render().fields[-1].value)
        await queue.queue_clear.callback(queue, ctx, positions="all")
        self.assertEqual(len(session.pending), 0)
        self.assertIn("Page 1/1", view.render().footer.text)
        view.stop()

    async def test_live_list_edits_existing_message_when_first_track_starts(self):
        session = Session(Mock())
        first = Request("one", Mock())
        session.enqueue(first)
        session.enqueue(Request("two", Mock()))
        view = QueueView(session, 1, 42)
        session.views.add(view)
        view.message = Mock(edit=AsyncMock())
        session.current = Track(first, "Resolved song title", Mock(), Mock())
        session.remove([first.id])
        await asyncio.wait_for(view.update, 3)
        embed = view.message.edit.await_args.kwargs["embed"]
        self.assertEqual(embed.fields[0].value, "Resolved song title")
        self.assertIn("**#1** \u00b7 two", embed.fields[1].value)
        view.stop()

    async def test_removing_prefetched_track_prepares_next_while_song_plays(self):

        session = Session(Mock(), playing=True)
        chat = Mock()
        requests = [Request(name, chat) for name in ("removed", "kept")]
        for request in requests:
            session.enqueue(request)
        prepared = asyncio.Queue()

        async def prepare(request):
            track = Mock(request=request)
            prepared.put_nowait(track)
            return track

        with patch("music.session.prepare_track", side_effect=prepare):
            task = asyncio.create_task(next_track(session))
            first = await asyncio.wait_for(prepared.get(), 1)
            session.remove([requests[0].id])
            second = await asyncio.wait_for(prepared.get(), 1)
            first.close.assert_called_once()
            self.assertFalse(task.done())
            session.playing = False
            session.notify()
            self.assertIs(await asyncio.wait_for(task, 1), second)

    async def test_pause_resume_and_skip_keep_queue(self):
        cog = Music()
        voice = Mock()
        session = Session(voice, current=Mock(skipped=False, playing=True), playing=True)
        ctx = Mock(reply=AsyncMock())
        ctx.author.guild_permissions.administrator = False
        cog.allowed = AsyncMock(return_value=True)
        cog.sessions[ctx.guild.id] = session
        await cog.stop.callback(cog, ctx)
        voice.pause.assert_not_called()
        ctx.author.voice.channel = voice.channel
        voice.is_paused.return_value = False
        voice.is_playing.return_value = True
        session.enqueue(Request("waiting", ctx.channel))
        await cog.stop.callback(cog, ctx)
        voice.pause.assert_called_once()
        timer = session.pause_timer
        voice.is_paused.return_value = True
        await cog.resume.callback(cog, ctx)
        voice.resume.assert_called_once()
        self.assertTrue(timer.cancelled())
        voice.is_playing.return_value = False
        await cog.skip.callback(cog, ctx)
        voice.stop.assert_called_once()
        self.assertEqual([r.query for r in session.pending.values()], ["waiting"])

    async def test_paused_skips_hold_following_tracks_before_first_frame(self):
        cog = Music()
        voice = Mock(disconnect=AsyncMock())
        voice.guild.voice_client = voice
        voice.is_paused.return_value = False
        callbacks = asyncio.Queue()
        voice.play.side_effect = lambda source, after: callbacks.put_nowait(after)
        ctx = Mock(reply=AsyncMock())
        ctx.author.guild_permissions.administrator = True
        session = cog.sessions[ctx.guild.id] = Session(voice)
        requests = [Request(name, Mock(send=AsyncMock())) for name in ("one", "two", "three")]
        tracks = [Track(r, r.query, Mock(), Mock()) for r in requests]
        for r in requests:
            session.enqueue(r)

        async def wait_current(track):
            async with asyncio.timeout(2):
                while session.current is not track:
                    await asyncio.sleep(0.001)

        with patch("music.session.prepare_track", new_callable=AsyncMock, side_effect=tracks):
            session.worker = asyncio.create_task(cog.run_session(ctx.bot, ctx.guild.id, session))
            try:
                after = await asyncio.wait_for(callbacks.get(), 2)
                voice.stop.side_effect = lambda: after(None)
                await cog.stop.callback(cog, ctx)
                await cog.skip.callback(cog, ctx)
                await wait_current(tracks[1])
                self.assertIsNotNone(session.pause_timer)
                voice.play.assert_called_once()
                await cog.skip.callback(cog, ctx)
                await wait_current(tracks[2])
                voice.play.assert_called_once()
                await cog.resume.callback(cog, ctx)
                await asyncio.wait_for(callbacks.get(), 2)
                self.assertEqual(voice.play.call_args.args, (tracks[2].source,))
            finally:
                await cog.stop_session(session)

    async def test_skip_last_track_leaves_session_idle(self):
        cog = Music()
        voice = Mock(disconnect=AsyncMock())
        voice.guild.voice_client = voice
        callbacks = asyncio.Queue()
        voice.play.side_effect = lambda source, after: callbacks.put_nowait(after)
        ctx = Mock(reply=AsyncMock())
        ctx.author.guild_permissions.administrator = True
        session = cog.sessions[ctx.guild.id] = Session(voice)
        request = Request("only song", Mock(send=AsyncMock()))
        track = Track(request, "Only song", Mock(), Mock())
        track.download.poll.return_value = 0
        session.enqueue(request)
        with patch("music.session.prepare_track", new_callable=AsyncMock, return_value=track):
            session.worker = asyncio.create_task(cog.run_session(ctx.bot, ctx.guild.id, session))
            after = await asyncio.wait_for(callbacks.get(), 1)
            voice.stop.side_effect = lambda: after(None)
            await cog.skip.callback(cog, ctx)
            for _ in range(100):
                if session.idle_timer:
                    break
                await asyncio.sleep(0.01)
            self.assertIsNone(session.current)
            self.assertIsNotNone(session.idle_timer)
            voice.disconnect.assert_not_awaited()
            ctx.reply.assert_awaited_with("Playback stopped. The queue is empty.")
            await cog.stop_session(session)

    async def test_fifo_prefetch_failure_and_idle_disconnect(self):
        cog = Music()
        voice = Mock(disconnect=AsyncMock())
        voice.guild.voice_client = voice
        session = Session(voice)
        cog.sessions[1] = session
        bot = Mock(voice_activity={1: "music"})
        chat = Mock(send=AsyncMock())
        requests = [Request(name, chat) for name in ("first", "bad", "second", "third")]
        for request in requests:
            session.enqueue(request)
        tracks = {r.query: Track(r, r.query, Mock(), Mock()) for r in requests}
        for track in tracks.values():
            track.download.poll.return_value = 0
        prefetched = asyncio.Event()
        prepared = []
        callbacks = asyncio.Queue()

        async def prepare(request):
            prepared.append(request.query)
            if request.query == "bad":
                raise commands.CommandError("No song found.")
            if request.query == "second":
                prefetched.set()
            return tracks[request.query]

        voice.play.side_effect = lambda source, after: callbacks.put_nowait(after)
        with (
            patch("music.session.prepare_track", side_effect=prepare),
            patch("music.session.IDLE_TIMEOUT", 0.05),
        ):
            session.worker = asyncio.create_task(cog.run_session(bot, 1, session))
            first_finished = await asyncio.wait_for(callbacks.get(), 1)
            await asyncio.wait_for(prefetched.wait(), 1)
            self.assertEqual(prepared, ["first", "bad", "second"])
            self.assertTrue(any("Skipping **bad**" in call.args[0] for call in chat.send.await_args_list))
            first_finished(None)
            for _ in range(2):
                callback = await asyncio.wait_for(callbacks.get(), 1)
                callback(None)
            await asyncio.wait_for(asyncio.gather(session.worker, return_exceptions=True), 2)
        self.assertEqual(
            [call.args[0] for call in voice.play.call_args_list],
            [tracks[name].source for name in ("first", "second", "third")],
        )
        voice.disconnect.assert_awaited_once_with(force=True)
        self.assertFalse(cog.sessions)
        self.assertFalse(bot.voice_activity)

    async def test_afk_cannot_take_over_connected_or_loading_session(self):
        ctx = Mock(reply=AsyncMock())
        channel = ctx.author.voice.channel
        channel.connect = AsyncMock()
        voice = ctx.guild.voice_client
        voice.move_to = AsyncMock()
        voice.disconnect = AsyncMock()
        ctx.bot.voice_activity = {}
        await IdleVoice.join.callback(IdleVoice(), ctx)
        voice.move_to.assert_not_awaited()
        ctx.bot.voice_activity[ctx.guild.id] = "music"
        await IdleVoice.leave.callback(IdleVoice(), ctx)
        voice.disconnect.assert_not_awaited()
        ctx.guild.voice_client = None
        await IdleVoice.join.callback(IdleVoice(), ctx)
        channel.connect.assert_not_awaited()
