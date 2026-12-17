"""Track pending requests and prefetch one song at a time for a guild's voice session."""

import asyncio
from dataclasses import dataclass, field
from weakref import WeakSet

import discord
from discord.ext import commands

from music.playback import Request, Track, prepare_track

IDLE_TIMEOUT = 3600
QUEUE_LIMIT = 1000


@dataclass
class Session:
    """Hold one guild's queue and voice state. Request IDs stay stable as displayed positions change."""

    voice: discord.VoiceClient
    pending: dict[int, Request] = field(default_factory=dict)
    last_id: int = 0
    current: Track | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    views: WeakSet = field(default_factory=WeakSet)
    worker: asyncio.Task | None = None
    closing: bool = False
    playing: bool = False
    waiting: bool = False
    pause_timer: asyncio.TimerHandle | None = None
    idle_timer: asyncio.TimerHandle | None = None

    def notify(self):
        """Wake current waiters and refresh live views. Future waiters must wait for the next change."""
        self.changed.set()
        self.changed = asyncio.Event()
        for view in list(self.views):
            view.refresh()

    def enqueue(self, request):
        """Assign a session-local ID and append the request, or return False if the queue is full."""
        if len(self.pending) >= QUEUE_LIMIT:
            return False
        self.cancel_idle()
        self.last_id += 1
        request.id = self.last_id
        self.pending[request.id] = request
        self.notify()
        return True

    def remove(self, ids):
        removed = 0
        for entry_id in ids:
            if self.pending.pop(entry_id, None) is not None:
                removed += 1
        if removed:
            self.notify()
        return removed

    def cancel_pause_timer(self):
        if self.pause_timer:
            self.pause_timer.cancel()
            self.pause_timer = None

    def cancel_idle(self):
        if self.idle_timer:
            self.idle_timer.cancel()
            self.idle_timer = None

    def check_idle(self):
        self.cancel_idle()
        if self.waiting and not self.playing and not self.pending:
            self.idle_timer = asyncio.get_running_loop().call_later(IDLE_TIMEOUT, self.expire)

    def expire(self):
        self.closing = True
        self.worker.cancel()


async def next_track(session):
    """Prefetch one request and wait for the current song to finish before handing it to the player.

    Discard removed tracks and report failed lookups without interrupting the rest of the queue."""
    while True:
        while not session.pending:
            if not session.playing:
                session.cancel_pause_timer()
            session.waiting = True
            session.check_idle()
            await session.changed.wait()
        request = next(iter(session.pending.values()))
        session.waiting = False
        session.cancel_idle()
        try:
            track = await prepare_track(request)
        except Exception as exc:
            if session.remove([request.id]):
                detail = str(exc) if isinstance(exc, commands.CommandError) else "Could not load the audio."
                await request.report(f"Skipping **{discord.utils.escape_markdown(request.query)}**. {detail}")
            continue
        try:
            while session.playing and request.id in session.pending:
                await session.changed.wait()
            if request.id in session.pending:
                return track
        except BaseException:
            await asyncio.to_thread(track.close)
            raise
        await asyncio.to_thread(track.close)
