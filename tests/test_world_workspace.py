import json
import os
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from nightcountry_core.server import create_server


class WorldWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.admin = secrets.token_urlsafe(32)
        with patch.dict(os.environ, {"NIGHT_COUNTRY_OPERATOR_TOKEN": self.admin}):
            self.server = create_server(
                port=0,
                database_path=Path(temp.name) / "station.db",
                lanternflower_path=Path(temp.name) / "novel.db",
            )
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        for w in self.server.worlds.values():
            w.close()

    def api(self, route, body=None, **headers):
        req = Request(
            f"http://127.0.0.1:{self.server.server_port}" + route,
            headers={"Content-Type": "application/json", **headers},
            data=json.dumps(body).encode() if body is not None else None,
        )
        with urlopen(req) as resp:
            return json.load(resp), resp.headers

    def test_offline_seed_backup_restores_paused_before_first_launch(self):
        from examples.novel_world.seed import create_database
        from nightcountry_core.backup import copy_database
        from nightcountry_core.world_host import WorldHost

        with tempfile.TemporaryDirectory() as folder:
            src, snapshot, out = [
                Path(folder) / k for k in ("seed", "snapshot", "restored")
            ]
            create_database(src)
            digest = copy_database(src, snapshot)
            copy_database(snapshot, out, restore_hash=digest)
            restored = WorldHost("lanternflower", out)
            try:
                self.assertTrue(restored.ops.store.paused())
                self.assertEqual(7, len(restored.engine.active_participants()))
            finally:
                restored.close()

    def test_home_uses_canonical_station_control_cookie_scope(self):
        root = f"http://127.0.0.1:{self.server.server_port}"
        with urlopen(root + "/") as resp:
            self.assertEqual(root + "/worlds/station/", resp.geturl())

    def test_authority_and_visual_tiles_do_not_bleed_across_saves(self):
        n = "/worlds/lanternflower"
        station = self.api("/api/state")[0]
        novel = self.api(n + "/api/state")[0]
        self.assertEqual(
            ("rhea", "keisuke"),
            (station["viewer"]["agent_id"], novel["viewer"]["agent_id"]),
        )
        self.assertEqual(10, len(novel["places"]))
        self.assertEqual(
            7, len(self.api(n + "/api/workspace")[0]["worlds"][1]["participants"])
        )
        self.assertNotIn("tile_rows", station["place"])
        self.assertEqual(novel["place"]["height"], len(novel["place"]["tile_rows"]))
        self.api(
            n + "/api/actions",
            {
                "actor_id": "keisuke",
                "expected_version": 0,
                "idempotency_key": "isolated",
                "action": {"type": "WAIT"},
            },
        )
        self.assertEqual(0, self.api("/api/state")[0]["world"]["version"])
        self.assertEqual(1, self.api(n + "/api/state")[0]["world"]["version"])
        draft = self.api(n + "/api/creator/templates", {"idempotency_key": "isolated"})[
            0
        ]
        with self.assertRaises(HTTPError):
            self.api("/api/creator/templates/" + draft["id"])

    def test_control_session_is_world_scoped_and_respects_current_grants(self):
        n = "/worlds/lanternflower/api/v1/"
        admin = {"Authorization": "Bearer " + self.admin}
        token = self.api(
            n + "operator/tokens", {"subject": "keisuke", "ttl_seconds": 3600}, **admin
        )[0]["token"]
        self.api(
            n + "operator/grants",
            {
                "subject": "keisuke",
                "capability": "evolution.propose",
                "ttl_seconds": 3600,
            },
            **admin,
        )
        code = self.api(n + "session/pair", {}, Authorization="Bearer " + token)[0][
            "pairing_code"
        ]
        res, h = self.api(n + "session/connect", {"pairing_code": code})
        with self.assertRaises(HTTPError):
            self.api(n + "session/connect", {"pairing_code": code})
        self.assertEqual("keisuke", res["subject"])
        cookie = h["Set-Cookie"]
        self.assertNotIn(token, cookie)
        self.assertIn("HttpOnly", cookie)
        auth = {"Cookie": cookie.split(";")[0]}
        self.assertEqual("keisuke", self.api(n + "session", **auth)[0]["subject"])
        with self.assertRaises(HTTPError):
            self.api("/api/v1/session", **auth)
        with self.assertRaises(HTTPError) as forbidden:
            self.api(n + "metrics", **auth)
        self.assertEqual(403, forbidden.exception.code)
        candidate = self.api(
            n + "evolution/propose",
            {
                "candidate": {"style": "observant", "wake_minutes": 15},
                "idempotency_key": "novel-policy",
            },
            **auth,
        )[0]["result"]
        reviewed = self.api(
            n + "operator/evolution/" + candidate["id"] + "/review", {}, **admin
        )[0]
        self.assertTrue(reviewed["report"]["passed"])
        with self.assertRaises(HTTPError) as forbidden:
            self.api(
                n + "session/disconnect", {}, Origin="https://unrelated.example", **auth
            )
        self.assertEqual(403, forbidden.exception.code)
        self.api(n + "session/disconnect", {}, **auth)
        with self.assertRaises(HTTPError):
            self.api(n + "session", **auth)
