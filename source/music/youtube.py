"""Validate YouTube requests and stream media through yt-dlp without saving full tracks."""

import asyncio
import json
import logging
import re
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import discord
from discord.ext import commands


def youtube_query(text):
    """Normalize a video URL or build a single-result search without contacting YouTube.

    Raise BadArgument for malformed links or unsupported hosts before opening a voice connection."""
    text = text.strip().strip("<>")
    if not text or len(text) > 500 or any(ord(c) < 32 for c in text):
        raise commands.BadArgument("Enter a YouTube link or a song name of up to 500 characters.")
    if text.startswith(("www.youtube.com/", "youtube.com/", "youtu.be/", "music.youtube.com/")):
        text = "https://" + text
    if "://" not in text:
        return "ytsearch1:" + text
    try:
        url = urlsplit(text)
        host = url.hostname
    except ValueError:
        raise commands.BadArgument("That YouTube link is invalid.")
    video = ""
    if host == "youtu.be":
        video = url.path.strip("/")
    elif host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
        if url.path == "/watch":
            video = parse_qs(url.query).get("v", [""])[0]
        elif url.path.startswith(("/shorts/", "/live/", "/embed/")):
            video = url.path.rsplit("/", 1)[-1]
    if url.scheme not in {"http", "https"} or not re.fullmatch(r"[\w-]{11}", video, re.ASCII):
        raise commands.BadArgument("Use a YouTube video link or search by song name.")
    return "https://www.youtube.com/watch?v=" + video


# The deployment keeps credentials one directory above the repository, independent of the working directory.
COOKIE_FILE = Path(__file__).resolve().parents[3] / "yt-cookies.txt"
AUDIO_FORMAT = "bestaudio[protocol=https]/best[protocol=https]/bestaudio[protocol^=m3u8]/best[protocol^=m3u8]"


def cookie_options():
    return ["--cookies", str(COOKIE_FILE)] if COOKIE_FILE.is_file() else []


async def resolve_track(query):
    """Return the title, video ID and selected format ID without exposing a signed media URL."""
    cookie_args = cookie_options()
    process = await asyncio.create_subprocess_exec(
        "yt-dlp",
        "--ignore-config",
        "--no-playlist",
        "--no-progress",
        *cookie_args,
        "--encoding",
        "utf-8",
        "-f",
        AUDIO_FORMAT,
        "--check-formats",
        "--print",
        "%(.{title,id,format_id,acodec,protocol})j",
        "--",
        query,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        output, diagnostics = await asyncio.wait_for(process.communicate(), 45)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode:
        if b"403" in diagnostics and b"forbidden" in diagnostics.lower():
            raise commands.CommandError("YouTube refused the media request (HTTP 403).")
        if cookie_args:
            # Cookie parser errors can quote malformed rows, including session values.
            if b"confirm" in diagnostics.lower() and b"bot" in diagnostics.lower():
                raise commands.CommandError(
                    "YouTube still requires verification with the configured cookies."
                )
            raise commands.CommandError(
                "Authenticated YouTube lookup failed. Check the cookie file and video on the server."
            )
        lines = diagnostics.decode("utf-8", errors="replace").splitlines()
        detail = next(
            (line for line in reversed(lines) if line.startswith("ERROR:")),
            next(iter(reversed(lines)), "No diagnostic was returned."),
        )
        # Media URLs can contain signed parameters; keep them out of replies and logs.
        detail = re.sub(r"https?://\S+", "[link]", detail)[:500]
        logging.getLogger(__name__).warning("YouTube lookup failed (exit %s): %s", process.returncode, detail)
        raise commands.CommandError(f"YouTube lookup failed. {discord.utils.escape_markdown(detail)}")
    if not output.strip():
        raise commands.CommandError("No YouTube video matched that search.")
    track = json.loads(output)
    logging.getLogger(__name__).info(
        "Selected YouTube audio format=%s codec=%s protocol=%s",
        track.get("format_id"),
        track.get("acodec"),
        track.get("protocol"),
    )
    return track["title"], track["id"], track["format_id"]


def stream_track(video_id, format_id):
    # Let the extractor handle authenticated HTTP requests. FFmpeg receives media bytes.
    """Start yt-dlp with audio on stdout. The caller must close the pipe and reap the process."""
    return subprocess.Popen(
        [
            "yt-dlp",
            "--ignore-config",
            "--no-playlist",
            "--quiet",
            "--no-progress",
            *cookie_options(),
            "--downloader",
            "native",
            "-f",
            format_id,
            "-o",
            "-",
            "--",
            f"https://www.youtube.com/watch?v={video_id}",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
