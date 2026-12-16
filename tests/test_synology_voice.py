from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from deploy import discord_voice_bot as voice


class OwnerChecks(unittest.TestCase):
    def test_owner_binding_and_outgoing_webhook_conflict(self):
        app = NS(id=91, owner=NS(id=55), team=None, interactions_endpoint_url=None)
        self.assertEqual(voice.check_application(app, 91, 0), 55)
        with self.assertRaises(RuntimeError):
            voice.check_application(app, 92, 0)
        app.team = object()
        with self.assertRaises(RuntimeError):
            voice.check_application(app, 91, 0)
        self.assertEqual(voice.check_application(app, 91, 77), 77)
        app.interactions_endpoint_url = "https://example.invalid/interactions"
        with self.assertRaises(RuntimeError):
            voice.check_application(app, 91, 77)

    def test_owner_and_guild_both_required(self):
        event = NS(user=NS(id=55), guild=NS(id=43))
        self.assertTrue(voice.voice_access(event, 55, 43))
        for owner, guild in ((54, 43), (55, 42), (0, 0)):
            self.assertFalse(voice.voice_access(event, owner, guild))
        event.guild = None
        self.assertFalse(voice.voice_access(event, 55, 43))

    def test_russian_artist_title_literal_search_missing_and_untrusted_files(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            library = folder / "music"
            library.mkdir()
            (folder / "other.mp3").write_bytes(b"fixture")
            (library / "song.mp3").write_bytes(b"fixture")
            db_path = folder / "xass #1.db"
            db = sqlite3.connect(db_path)
            try:
                db.execute("CREATE TABLE music_tracks(id INTEGER PRIMARY KEY, title TEXT, artist TEXT, "
                           "album TEXT, storage_name TEXT, favorite INTEGER, deleted INTEGER, duration REAL, size INTEGER, mime TEXT)")
                for name, deleted in (("song.mp3", 0), ("song.mp3", 1), ("missing.mp3", 0),
                                      ("../other.mp3", 0), (str(folder / 'other.mp3'), 0)):
                    db.execute("INSERT INTO music_tracks(title, artist, album, storage_name, favorite, deleted) "
                               "VALUES('Полёт_домой', 'СЕВЕР', 'Огни', ?, 1, ?)", (name, deleted))
                db.commit()
            finally:
                db.close()
            with patch.object(voice, "MUSIC_ROOT", library), patch.object(voice, "DB_PATH", db_path):
                for title in ("полёт ДОМОЙ", "север полет домой", "ОГНИ", "Полёт домой Север"):
                    self.assertEqual(voice.find_track(title)["id"], 1)
                for title in ("", "      ", "%", "_", "x" * 241):
                    self.assertIsNone(voice.find_track(title))

    def test_guard_before_login(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(voice, "BOT_TOKEN", "test-token"), \
                patch.object(voice, "DB_PATH", Path(tmp) / "serverredus.db"), patch.object(voice, "create_bot") as login:
            (Path(tmp) / ".migration-pending").touch()
            with self.assertRaisesRegex(SystemExit, "Activation"):
                voice.main()
            login.assert_not_called()


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_one_guild_command_no_overwrite(self):
        bot = NS(application_id=91, http=NS(get_guild_commands=AsyncMock(), upsert_guild_command=AsyncMock()), tree=Mock())
        spec = {"name": "music", "type": 1, "description": "music", "options": [
            {"type": 3, "name": "query", "required": True}]}
        bot.tree.get_command.return_value.to_dict.return_value = spec
        bot.http.get_guild_commands.return_value = [{"name": "independent"}]
        bot.http.upsert_guild_command.return_value = {**spec, "guild_id": "677"}
        self.assertEqual(await voice.register_music(bot, 677), "created")
        bot.http.upsert_guild_command.assert_awaited_once_with(91, 677, spec)
        bot.http.get_guild_commands.return_value = [spec]
        self.assertEqual(await voice.register_music(bot, 677), "present")
        bot.http.get_guild_commands.return_value = [{"name": "music"}]
        with self.assertRaises(RuntimeError):
            await voice.register_music(bot, 677)
        self.assertEqual(bot.http.upsert_guild_command.await_count, 1)
        bot.tree.sync.assert_not_called()

    @unittest.skipIf(voice.discord is None, "optional discord.py voice extra")
    async def test_music_goes_to_callers_channel_not_a_different_room(self):
        with patch.dict(voice.ENV, DISCORD_GUILD_ID="677", DISCORD_APPLICATION_ID="91",
                        XASS_DISCORD_PROXY="https://127.0.0.1:1"):
            bot = voice.create_bot()
        async with bot:
            bot.xass_owner = 55
            vc = Mock()
            vc.is_connected.return_value = True
            vc.is_playing.return_value = False
            vc.is_paused.return_value = False
            target = NS(connect=AsyncMock(return_value=vc))
            vc.channel = target
            member = NS(id=55, voice=NS(channel=target))
            event = NS(user=member, guild=NS(id=677, voice_client=None), response=AsyncMock(), followup=AsyncMock())
            cmd = bot.tree.get_command("music")
            self.assertTrue(await bot.tree.interaction_check(event))
            await cmd.callback(event, "test")
            target.connect.assert_not_awaited()
            self.assertIn("UDP", event.response.send_message.await_args.args[0])
            event.response.send_message.reset_mock()
            # Use the actual opt-in route. Only the channel and decoder are fake.
            with patch.dict(voice.ENV, DISCORD_GUILD_ID="677", DISCORD_APPLICATION_ID="91",
                            XASS_DISCORD_PROXY="mihomo://127.0.0.1:17890",
                            XASS_DISCORD_VOICE="mihomo-loopback"):
                routed = voice.create_bot()
            await self.enterAsyncContext(routed)
            routed.xass_owner = 55
            cmd = routed.tree.get_command("music")
            with patch.object(voice, "find_track", return_value={"title": "test song"}), \
                    patch.object(voice, "media_source", return_value=object()) as dec:
                await cmd.callback(event, "test")
                target.connect.assert_awaited_once()
                self.assertEqual(target.connect.await_args.kwargs["cls"].__name__, "RelayVoiceClient")
                self.assertTrue(target.connect.await_args.kwargs["self_deaf"])
                vc.play.assert_called_once_with(dec.return_value)
                event.guild.voice_client = vc
                def moved(q):
                    member.voice.channel = None
                    return {"title": "test song"}
                with patch.object(voice, "find_track", side_effect=moved):
                    await cmd.callback(event, "test")
                self.assertEqual(vc.play.call_count, 1)
            event.user.id = 54
            self.assertFalse(await bot.tree.interaction_check(event))
            event.response.send_message.assert_awaited_once()
