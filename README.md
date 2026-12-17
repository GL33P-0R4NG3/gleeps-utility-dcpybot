# Gleep’s Utility Bot

[![CI](https://github.com/GL33P-0R4NG3/gleeps-utility-dcpybot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/GL33P-0R4NG3/gleeps-utility-dcpybot/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](pyproject.toml)
[![MIT License](https://img.shields.io/badge/License-MIT-green)](LICENSE)

I built this bot for my own Discord server. When I find myself doing something repeatedly or wish we could do something directly in Discord, I turn it into a bot command. That’s how a private room with a doorbell and a shared YouTube player ended up in the same project.

The bot runs on Python 3.11+ with discord.py and SQLite. See the [installation guide](#installation) to get started.

## Features

<details>
<summary><strong>Temporary voice rooms</strong> — Start a call that cleans up after itself</summary>

Join a temporary room lobby and the bot creates a voice channel and moves you in. Once the room has been empty for 15 minutes, the bot deletes it. Each member can own one temporary room per server.

</details>

<details>
<summary><strong>Private voice rooms</strong> — Keep a regular group’s space and access settings</summary>

Join a private room lobby to create your own room. While the room is active, other members can see it, but they need permission to join. After five minutes empty, the room hides until its owner, an opener, or a manager joins again. The room keeps its settings between visits.

Each member can own one private room per server, independently of their temporary room. Owners can grant access to members or existing Discord roles without creating new server roles.

| Access level | What it allows | Command |
| --- | --- | --- |
| Guest | Join while the room is visible | `/room user add` |
| Opener | Join a hidden room and make it visible again | `/room opener add` |
| Manager | Reopen the room and manage its settings and access | `/room manager add` |

If you accidentally remove your own management permissions, use `/room fix` to restore them.

</details>

<details>
<summary><strong>Room doorbell</strong> — Ask to join a private conversation</summary>

If your friends are in a private room, join the waiting lobby and use `/room ring` to select their room. The bot posts a request in the room’s chat and mentions the owner and managers who are present. If none are there, the other people in the room can respond.

**Allow** moves you in for one visit. **Add guest** moves you in and saves access for next time. Unanswered requests expire after five minutes.

</details>

<details>
<summary><strong>YouTube player</strong> — Search for music and share a queue</summary>

**YouTube playback requires external tools.** Install FFmpeg, yt-dlp, and Deno separately using the [music setup instructions](#optional-music-dependencies). You can skip this step if you only plan to use the room features.

Administrators can play music by default. Use `/setplayrole` to grant another role access. Join a voice channel and try the following commands.

| Command | Action |
| --- | --- |
| `/play` | Play a YouTube URL or search by title. Further requests join the end of the queue. |
| `/queue list` | Show the current track and upcoming tracks with their current positions. |
| `/queue clear` | Remove positions such as `2,5,8` or enter `all` to clear pending tracks. |
| `/stop` and `/resume` | Pause playback and continue from the same point. |
| `/skip` | Advance to the next track, preserving the paused state. |
| `/leave` | Disconnect the bot from voice. |

</details>

<!-- AFK mode. Don't ask please. -->

<details>
<summary><strong>Debugging tools</strong> — Inspect the bot’s database from Discord</summary>

The owner-only `/sql` console helps diagnose issues such as a room record that no longer matches Discord. It can also modify the bot’s SQLite database, so back up the database before making manual changes.

</details>

## Installation

### 1. Set up Discord

1. Create an application and bot in the [Discord Developer Portal](https://discord.com/developers/applications).
2. On the **Bot** page, enable **Server Members Intent** and **Message Content Intent**.
3. Install the bot on a test server with the `bot` and `applications.commands` scopes.
4. Give the bot permission to view and manage channels, manage permissions (Manage Roles), connect, speak, move members, send messages, embed links, and read message history. Check category overrides too. The bot needs the permissions it grants to room owners and managers.

### 2. Install and configure

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run these commands from a terminal.

```sh
git clone https://github.com/GL33P-0R4NG3/gleeps-utility-dcpybot.git
cd gleeps-utility-dcpybot
uv sync --locked
```

Copy [`.env.example`](.env.example) to `.env` in the repository root. Set `DISCORD_BOT_TOKEN` to your bot token and keep it private. The default logging settings work for local use.

### 3. Start the bot

```sh
uv run --locked python source/main.py
```

The bot creates its SQLite database and registers slash commands on startup. Look for `Slash commands registered` and `Bot ready` in the console.

### Optional music dependencies

Install [FFmpeg](https://ffmpeg.org/download.html) and [yt-dlp](https://github.com/yt-dlp/yt-dlp#installation) on the host and make both available on the bot’s `PATH`. For YouTube, use a yt-dlp installation with [JavaScript challenge support](https://github.com/yt-dlp/yt-dlp/wiki/EJS) and [Deno](https://deno.com/).

The bot starts and manages rooms without these tools. If FFmpeg or yt-dlp is missing, the bot logs a warning at startup and `/play` tells you what’s missing before joining voice or queuing a track. Without Deno, some YouTube tracks may fail to load.

<details>
<summary><strong>Try it out</strong> — Set up a private room and test the doorbell</summary>

1. Create an empty voice channel called **Create a room**.
2. With **Manage Server** permission, run `/setlobby`. Choose **Private** for `mode` and **Create a room** for `channel`.
3. Join **Create a room**. The bot moves you into your new room and posts a setup guide in its chat.
4. Invite a second member to try `/room ring` from the waiting lobby. Choose **Allow** to test a one-time visit.

For a new lobby, the optional `role` controls who can **create** rooms. It defaults to everyone and grants no access to the rooms themselves. Use `lobbychannel` to choose a separate waiting channel or let the bot create **🛎️ Lobby**.

</details>

## Development notes

[`main.py`](source/main.py) loads configuration and starts the bot. [`bot.py`](source/bot.py) registers Discord commands and connects the feature modules to the same database.

| Package | Responsibilities |
| --- | --- |
| [`rooms/`](source/rooms) | Temporary and private room lifecycles, access changes, and [deletion confirmations](source/rooms/delete_room_view.py) |
| [`rooms/commands/`](source/rooms/commands) | The [`/room` command tree](source/rooms/commands/room.py) and [`/setlobby` setup](source/rooms/commands/set_lobby.py), including rollback if configuration fails |
| [`rooms/ringing/`](source/rooms/ringing) | Doorbell requests, [waiting lobby setup](source/rooms/ringing/waiting_lobby.py), eligibility checks, and [Discord buttons and dialogs](source/rooms/ringing/ring_views.py) |
| [`music/`](source/music) | [Queue state and prefetching](source/music/session.py), [live queue display](source/music/queue_view.py), [YouTube lookup](source/music/youtube.py), and [audio buffering](source/music/audio.py) |
| [`music/commands/`](source/music/commands) | Playback controls and role settings in [`playback.py`](source/music/commands/playback.py), plus `/queue list` and `/queue clear` in [`queue.py`](source/music/commands/queue.py) |
| [`data/`](source/data) | SQLite connection settings, schema migrations, backups, and [repositories for each feature](source/data/repositories) |
| [`utilities/`](source/utilities) | Owner-only tools for voice sessions and database diagnostics |

### How a doorbell request works

When a visitor runs `/room ring`, the [room command](source/rooms/commands/room.py) hands the request to the [doorbell service](source/rooms/ringing/service.py). The service checks eligibility and posts a card in the destination room. Each button acts on the [same pending request](source/rooms/ringing/request.py), so two people clicking **Allow** at once can only admit the visitor once.

The bot [checks permissions again](source/rooms/ringing/validation.py) before moving the visitor. Someone might have left the waiting lobby or lost access while the card was open. If the bot restarts, the request expires and the [cleanup records](source/data/repositories/ring_messages.py) let it remove old cards.

### Runtime behavior

- **Room recovery.** Voice events drive normal cleanup. Periodic checks catch missed disconnects and manually deleted channels so stale records do not keep members at their room limit.
- **State and storage.** SQLite stores server configuration and room records. Discord holds channel permissions. Music queues and pending doorbell requests live in memory and reset on restart.
- **Playback.** Each server can queue up to 1,000 pending requests. The bot prepares the next track ahead of time, buffers about three seconds of audio, and skips failed tracks so the queue can continue.

### Operations

Keep the working directory consistent across restarts. The default database (`utility_bot.db`) and rotating log file (`logs/utility_bot.log`) are relative to that directory. Set `BOT_LOG_DIR` and `BOT_LOG_LEVEL` in `.env` to customize logging.

## Development checks

GitHub Actions runs the test suite on Python 3.11 through 3.14 for pushes and pull requests. The tests use temporary databases and simulated Discord interactions to cover lobby setup and rollback, room cleanup, permissions, doorbell requests, and music playback. You can run them without a bot token or a live server.

Run the same checks from the repository root. The lockfile includes Ruff as a development dependency.

```sh
uv run --locked ruff check source tests
uv run --locked ruff format --check source tests
uv run --locked python -m unittest discover -s tests -q
```

## What’s next

My next priority is improving the YouTube player, particularly playback quality and reliability. Beyond that, I’ll keep adding utilities as new needs come up on my server.

## License

[MIT](LICENSE)
