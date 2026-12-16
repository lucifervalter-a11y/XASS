from contextlib import closing
from pathlib import Path
import json
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from deploy import discord_voice_bot as voice
from deploy.synology import discord_catalog as catalog, discord_package as package


class ProjectionTests(unittest.TestCase):
    def test_only_live_music_and_stale_index_fails_closed(self):
        with tempfile.TemporaryDirectory() as work:
            folder=Path(work)
            source=folder/"private.db"
            out=folder/"catalog"
            out.mkdir()
            valid="a"*32+".mp3"
            (folder/valid).write_bytes(b"fixture")
            with closing(sqlite3.connect(source)) as db:
                db.executescript("""
                    CREATE TABLE message_logs(id INTEGER,body TEXT);
                    INSERT INTO message_logs VALUES (1,'never-visible-marker');
                    CREATE TABLE music_tracks(id INTEGER PRIMARY KEY, title TEXT, artist TEXT,
                        duration REAL, storage_name TEXT, deleted INTEGER, original_path TEXT);
                """)
                db.executemany("INSERT INTO music_tracks VALUES(?,?,?,10,?,?,'never-visible-marker')",[
                    (1,"Гром","Тест",valid,0),(2,"removed","Test","b"*32+".mp3",1),
                    (3,"redirect","Test","../music.mp3",0)])
                db.commit()
            self.assertEqual(catalog.export(source,out),1)
            file=out/catalog.NAME
            self.assertTrue(catalog.fresh(file))
            self.assertNotIn(b"never-visible-marker",file.read_bytes())
            with patch.object(voice,"DB_PATH",file), patch.object(voice,"MUSIC_ROOT",folder), \
                    patch.dict(voice.ENV,XASS_DISCORD_CATALOG="projection"):
                self.assertEqual(voice.find_track("тест гром")["id"],1)
                self.assertIsNone(voice.find_track("removed"))
                with patch.object(catalog.time,"time",return_value=time.time()+85):
                    self.assertIsNone(voice.find_track("Гром"))
                with closing(sqlite3.connect(source)) as db:
                    db.execute("UPDATE music_tracks SET deleted=1")
                    db.commit()
                self.assertEqual(catalog.export(source,out),0)
                self.assertIsNone(voice.find_track("гром"))

    def test_least_privilege_compose(self):
        layout={"services":{"vpn":dict(image="offline",user="1026:100",read_only=True,pull_policy="never",
            cap_drop=["ALL"],security_opt=["no-new-privileges:true"],pids_limit=64,mem_limit="512m",tmpfs=[],
            volumes=[dict(target="/run/vpn",source="/volume1/test/xass-vpn-fixture",read_only=True)],
            environment={"XASS_PACK_INDEX":"abc","XASS_VPN_PROFILE_SHA256":"example"},healthcheck={"test":["NONE"]}),
            "telegram":dict(environment={"BOT_TOKEN":"fixture"},volumes=[dict(target="/srv/live",
                source="/volume1/test/xass-live")])}}
        for mode in ("check","register-music","serve"):
            result=package.manifest(layout,"abc","xass-discord-test",mode)["services"]
            self.assertEqual(result["catalog"]["network_mode"],"none")
            self.assertEqual(result["discord"]["network_mode"],"service:vpn")
            self.assertTrue(all(v["read_only"] for v in result["discord"]["volumes"]))
            self.assertEqual(result["discord"]["command"],[mode])
            self.assertNotIn("ports",json.dumps(result))
            self.assertNotIn("BOT_TOKEN",json.dumps(result))
            self.assertNotIn("/source",json.dumps(result["discord"]))
            self.assertNotIn("xass-live/telegram\"",json.dumps(result["discord"]))
            self.assertNotIn("/run/vpn",json.dumps(result["discord"]))
            self.assertEqual(result["discord"]["restart"],"unless-stopped" if mode=="serve" else "no")
