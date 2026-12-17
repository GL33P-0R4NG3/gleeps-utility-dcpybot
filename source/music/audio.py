"""Prepare buffered Opus audio and wait for Discord voice encryption before sending frames."""

import asyncio
import logging
import subprocess
import threading
from collections import deque
from dataclasses import dataclass

import discord
from discord.ext import commands

from music.youtube import resolve_track, stream_track, youtube_query


class MusicAudio(discord.FFmpegOpusAudio):
    """Keep up to three seconds of encoded audio ahead of Discord's player."""

    buffer_frames = 150  # FFmpeg's Opus output uses 20 ms packets.

    def __init__(self, *args, **kwargs):
        self.frames_read = 0
        self._packets = deque()
        self._condition = threading.Condition()
        self._finished = False
        self._closed = False
        self._read_error = None
        super().__init__(*args, **kwargs)
        threading.Thread(target=self._fill_buffer, name="music-prebuffer", daemon=True).start()

    def _fill_buffer(self):
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or len(self._packets) < self.buffer_frames)
                    if self._closed:
                        return
                packet = super().read()
                if not packet:
                    return
                if packet.startswith((b"OpusHead", b"OpusTags")):
                    continue
                with self._condition:
                    if self._closed:
                        return
                    self._packets.append(packet)
                    self._condition.notify_all()
        except Exception as exc:
            with self._condition:
                self._read_error = exc
        finally:
            with self._condition:
                self._finished = True
                self._condition.notify_all()

    def prime(self):
        """Block until the buffer fills or the stream ends. A short track is ready if any packets arrived."""
        with self._condition:
            self._condition.wait_for(
                lambda: self._finished or self._closed or len(self._packets) >= self.buffer_frames
            )
            return bool(self._packets) and not self._closed

    def read(self):
        with self._condition:
            self._condition.wait_for(lambda: self._packets or self._finished or self._closed)
            if self._closed:
                return b""
            if not self._packets:
                if self._read_error:
                    raise self._read_error
                return b""
            packet = self._packets.popleft()
            self.frames_read += 1
            self._condition.notify_all()
            return packet

    def cleanup(self):
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._packets.clear()
            self._condition.notify_all()
        super().cleanup()


async def wait_for_voice_encryption(voice, timeout=15):
    """Return False on disconnect or if the negotiated encryption is still unavailable at timeout."""
    # discord.py 2.7 checks this same internal state when encrypting an Opus frame.
    connection = voice._connection
    try:
        async with asyncio.timeout(timeout):
            while voice.is_connected() and connection.dave_protocol_version and not connection.can_encrypt:
                await asyncio.sleep(0.1)
    except TimeoutError:
        return False
    return voice.is_connected()


def log_voice_state(phase, voice, source):
    # discord.py 2.7 exposes DAVE readiness on its connection, not on VoiceClient.
    connection = getattr(voice, "_connection", None)
    logging.getLogger(__name__).info(
        "Voice playback %s guild=%s frames_read=%s transport=%s dave_version=%s dave_ready=%s",
        phase,
        voice.guild.id,
        source.frames_read,
        voice.mode,
        getattr(connection, "dave_protocol_version", None),
        getattr(connection, "can_encrypt", None),
    )


@dataclass
class Request:
    """Keep the original query and reply channel together until the worker needs the audio."""

    query: str
    chat: discord.abc.Messageable
    id: int = 0

    async def report(self, message):
        try:
            await self.chat.send(message, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logging.getLogger(__name__).warning("Could not post music status in the request channel")


@dataclass
class Track:
    """Own a downloader and buffered audio source for a single prepared queue entry."""

    request: Request
    title: str
    download: subprocess.Popen
    source: MusicAudio
    playing: bool = False
    skipped: bool = False

    def close(self):
        """Reap the downloader off the event loop. Discord owns source cleanup once playback starts."""
        if self.download.poll() is None:
            self.download.kill()
        self.download.wait()
        if not self.playing:  # The voice player owns source cleanup after play().
            self.source.cleanup()
        self.download.stdout.close()


async def prepare_track(request):
    """Return a buffered track to the caller, cleaning up subprocesses on failure or cancellation."""
    title, video_id, format_id = await resolve_track(youtube_query(request.query))
    download = stream_track(video_id, format_id)
    try:
        source = MusicAudio(download.stdout, pipe=True, options="-map 0:a:0 -vn")
    except BaseException:
        download.kill()
        download.wait()
        download.stdout.close()
        raise
    track = Track(request, title, download, source)
    try:
        if not await asyncio.wait_for(asyncio.to_thread(source.prime), 25):
            raise commands.CommandError("YouTube returned no playable audio.")
        return track
    except BaseException:
        await asyncio.to_thread(track.close)
        raise
