import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))

import discord
from discord.ext import commands

from bot import UtilityBot


class HybridCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = UtilityBot(Mock(init=AsyncMock()))
        self.bot.tree.sync = AsyncMock(return_value=[])
        await self.bot.__aenter__()
        self.addAsyncCleanup(self.bot.close)
        await self.bot.setup_hook()

    async def test_room_cogs_and_legacy_private_alias_are_registered(self):
        for name in ("PrivateRooms", "TemporaryRooms", "RoomRinging"):
            self.assertIsNotNone(self.bot.get_cog(name))
        private = self.bot.get_command("room private")
        self.assertIsNotNone(private)
        self.assertIs(self.bot.get_command("room semi"), private)

    async def test_queue_commands_share_the_registered_playback_session(self):
        music = self.bot.get_command("play").cog
        for name in ("queue list", "queue clear"):
            self.assertIs(self.bot.get_command(name).cog.music, music)

    async def test_tree_contains_every_custom_command(self):
        payloads = {cmd.name: cmd.to_dict(self.bot.tree) for cmd in self.bot.tree.get_commands()}
        self.assertEqual(
            set(payloads),
            {
                "room",
                "sql",
                "setlobby",
                "afk",
                "play",
                "leave",
                "setplayrole",
                "queue",
                "stop",
                "resume",
                "skip",
            },
        )
        self.assertEqual({item["name"] for item in payloads["queue"]["options"]}, {"list", "clear"})
        self.assertEqual({item["name"] for item in payloads["afk"]["options"]}, {"join", "leave"})
        self.assertEqual(
            {option["name"] for option in payloads["room"]["options"]},
            {"help", "private", "fix", "manager", "opener", "user", "delete", "ring"},
        )
        groups = {option["name"]: option for option in payloads["room"]["options"]}
        for name in ("manager", "opener", "user"):
            self.assertEqual(
                {item["name"] for item in groups[name]["options"]},
                ({"add", "remove", "deny"} if name == "user" else {"add", "remove"}),
            )
        options = {option["name"]: option for option in payloads["setlobby"]["options"]}
        self.assertEqual(options["role"]["type"], discord.AppCommandOptionType.role.value)
        self.assertEqual(options["channel"]["type"], discord.AppCommandOptionType.channel.value)
        self.assertEqual(options["lobbychannel"]["type"], discord.AppCommandOptionType.channel.value)
        self.assertFalse(options["lobbychannel"].get("required", False))
        self.assertEqual({choice["value"] for choice in options["mode"]["choices"]}, {"temp", "semi"})
        for name in (
            "setlobby",
            "sql",
            "room fix",
            "room semi",
            "room manager add",
            "room manager remove",
            "room opener add",
            "room opener remove",
            "room user add",
            "room user remove",
            "room delete",
        ):
            self.assertIsInstance(self.bot.get_command(name), commands.HybridCommand)
        self.bot.tree.sync.assert_awaited_once()

    async def test_slash_sql_rejects_non_owner(self):
        self.bot.is_owner = AsyncMock(return_value=False)
        ctx = Mock(bot=self.bot, author=Mock())
        interaction = Mock(client=self.bot, _baton=ctx)
        with self.assertRaises(commands.NotOwner):
            await self.bot.tree.get_command("sql")._check_can_run(interaction)
        self.bot.is_owner.return_value = True
        self.assertTrue(await self.bot.tree.get_command("sql")._check_can_run(interaction))

    async def test_slash_setlobby_keeps_manage_server_check(self):
        permissions = discord.Permissions.none()
        ctx = Mock(bot=self.bot, author=Mock(guild_permissions=permissions))
        interaction = Mock(client=self.bot, _baton=ctx)
        with self.assertRaises(commands.MissingPermissions):
            await self.bot.tree.get_command("setlobby")._check_can_run(interaction)
        permissions.manage_guild = True
        self.assertTrue(await self.bot.tree.get_command("setlobby")._check_can_run(interaction))

    async def test_defer_only_applies_to_slash_commands(self):
        ctx = Mock(interaction=object(), defer=AsyncMock())
        await self.bot.defer_slash_response(ctx)
        ctx.defer.assert_awaited_once_with(ephemeral=True)
        ctx.interaction = None
        ctx.defer.reset_mock()
        await self.bot.defer_slash_response(ctx)
        ctx.defer.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
