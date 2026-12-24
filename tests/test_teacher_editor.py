"""B5 acceptance against a local, explicit teacher contract (never the live portal)."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest

from edit import create_app
from missions import MissionStore
from missions.authoring import PROFILES, catalog_bytes, create_mission, export_file

PROFILE = {"userId": 10, "name": "Учитель", "points": 0}
M = {"topic": "animals", "title": "Учебная карточка", "word": "фӕндыр",
     "translation": "фандыр", "description": "Слова о музыке", "answers": "ФӔНДЫР\nвариант"}


class TeacherFixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.headers.get("X-API-Key") != "fixture":
            return self.send_error(403)
        replies = {"guest": {}, "player": PROFILE, "unverified": {**PROFILE, "canEditMissions": "true"},
                   "malformed": {"canEditMissions": True}, "teacher": self.server.grant}
        if not self.path.startswith("/api/sessions/") or self.path.split("/")[-1] not in replies:
            return self.send_error(503)
        self.send_response(200)
        body = json.dumps(replies[self.path.split("/")[-1]]).encode()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def local_portal():
    with ThreadingHTTPServer(("127.0.0.1", 0), TeacherFixture) as server:
        server.grant = {**PROFILE, "canEditMissions": True}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, {"TEACHER_MODE": "session-claim-v1", "PORTAL_API_KEY": "fixture",
                           "PORTAL_BASE_URL": f"http://127.0.0.1:{server.server_port}"}
        finally:
            server.shutdown()
            thread.join()


class TeacherEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ctx = local_portal()
        cls.portal, cls.config = ctx.__enter__()
        cls.addClassCleanup(ctx.__exit__, None, None, None)

    def setUp(self):
        self.portal.grant = {**PROFILE, "canEditMissions": True}
        self.app = create_app("sqlite://", config=self.config)
        self.store = self.app.extensions["missions"]
        self.addCleanup(self.store.close)
        self.c = self.app.test_client()

    def teacher(self):
        launch = self.c.get("/start?sessionId=teacher")
        self.assertEqual(launch.status_code, 303)
        self.assertEqual(launch.location, "/")
        with self.c.session_transaction() as s:
            return s["csrf"]

    def test_guest_player_and_malformed_grants_never_get_editor(self):
        for sid, code in [("guest", 403), ("player", 403), ("unverified", 403),
                          ("teacher&sessionId=second", 403), ("malformed", 503), ("down", 503)]:
            with self.subTest(sid=sid):
                self.assertEqual(self.c.get("/start?sessionId=" + sid).status_code, code)
                self.assertEqual(self.c.get("/missions.json").status_code, 403)
                self.assertEqual(self.c.post("/", data=M).status_code, 403)
        self.assertEqual(len(json.loads(catalog_bytes(self.store))), 20)

    def test_unsupported_contract_never_allows_edit(self):
        self.app.config["TEACHER_MODE"] = ""
        self.assertEqual(self.c.get("/start?sessionId=teacher").status_code, 503)

    def test_revoked_or_reassigned_grant_is_checked_before_post_and_export(self):
        for revoked in [PROFILE, {**PROFILE, "canEditMissions": True, "userId": 11}]:
            self.portal.grant = {**PROFILE, "canEditMissions": True}
            csrf = self.teacher()
            self.portal.grant = revoked
            self.assertEqual(self.c.post("/", data={**M, "csrf": csrf}).status_code, 403)
            self.assertEqual(self.c.get("/missions.json").status_code, 403)
        self.assertEqual(len(json.loads(catalog_bytes(self.store))), 20)

    def test_save_uses_unique_db_id_not_input_and_keeps_old_rows_and_phrases(self):
        csrf = self.teacher()
        before = self.c.get("/missions.json").get_json()
        self.assertEqual(self.c.post("/", data=M).status_code, 403)
        self.assertEqual(self.c.post("/", data={**M, "csrf": csrf, "title": ""}).status_code, 422)
        self.assertEqual(self.c.post("/", data={**M, "csrf": csrf, "topic": "missing"}).status_code, 422)
        self.assertEqual(self.c.post("/", data={**M, "csrf": csrf, "idMission": "1"}).status_code, 303)
        self.assertEqual(self.c.post("/", data={**M, "csrf": csrf}).status_code, 409)
        response = self.c.get("/missions.json")
        self.assertIn('filename="missions.json"', response.headers["Content-Disposition"])
        self.assertIn("no-store", response.headers["Cache-Control"])
        records = response.get_json()
        self.assertEqual(before, records[:-1])
        new = records[-1]
        self.assertEqual(new, {"idMission": new["idMission"], "NameMission": M["title"],
                               "DescriptionMission": M["description"]})
        self.assertGreater(new["idMission"], max(r["idMission"] for r in before))
        row = self.store.get_mission(new["idMission"])
        self.assertEqual(row.accepted_answers, (M["word"], "вариант"))
        for key in ("word", "translation_ru", "accepted_answers", "source_url"):
            self.assertNotIn(key, new)

    def test_snapshot_and_other_spelling_have_same_data_and_stable_order(self):
        with tempfile.TemporaryDirectory() as d:
            for profile, keys in PROFILES.items():
                with self.subTest(profile=profile):
                    file = Path(d) / "missions.json"
                    export_file(self.store, file, profile)
                    self.app.config["EXPORT_PROFILE"] = profile
                    self.teacher()
                    self.assertEqual(file.read_bytes(), self.c.get("/missions.json").data)
                    items = json.loads(file.read_bytes())
                    self.assertEqual([x[keys[0]] for x in items], sorted(x[keys[0]] for x in items))
                    self.assertTrue(all(set(x) == set(keys) for x in items))
            self.assertEqual([p.name for p in Path(d).iterdir()], ["missions.json"])

    def test_simultaneous_first_launch_uses_one_seed_without_ddl_race(self):
        with tempfile.TemporaryDirectory() as d:
            url = "sqlite:///" + (Path(d) / "cold.sqlite3").as_posix()
            gate = threading.Barrier(2)

            def first_launch():
                store = MissionStore(url)
                try:
                    gate.wait(timeout=10)
                    store.initialize()
                    return json.loads(catalog_bytes(store))
                finally:
                    store.close()

            with ThreadPoolExecutor(2) as pool:
                a, b = [pool.submit(first_launch) for _ in range(2)]
                one, two = a.result(), b.result()
            self.assertEqual(len(one), 20)
            self.assertEqual(one, two)

    def test_export_cannot_replace_the_database_or_sidecars(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "odd-database.json"
            store = MissionStore("sqlite:///" + db.as_posix())
            try:
                store.initialize()
                expected = catalog_bytes(store)
                for suffix in ("", "-journal", "-wal", "-shm"):
                    with self.assertRaises(ValueError):
                        export_file(store, str(db) + suffix)
                self.assertEqual(catalog_bytes(store), expected)
            finally:
                store.close()

    def test_two_writers_and_game_share_real_database_across_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            url = "sqlite:///" + (Path(tmp) / "mission.sqlite3").as_posix()
            game = MissionStore(url)
            writer = MissionStore(url)
            other = MissionStore(url)
            try:
                game.initialize()
                before = json.loads(catalog_bytes(game))
                writer.initialize()
                other.initialize()
                # Both writers have separate locks/connections. Row IDs come from SQLite.
                with ThreadPoolExecutor(2) as pool:
                    futures = [pool.submit(create_mission, s, {**M, "title": f"№ {i}",
                               "word": "слово" + str(i)}) for i, s in enumerate((writer, other))]
                    ids = [f.result() for f in futures]
                self.assertEqual(len(set(ids)), 2)
                drawn = {m.id for m in game.draw("ROOM", "animals", count=100)}
                self.assertTrue(set(ids) <= drawn)
            finally:
                for s in (game, writer, other):
                    s.close()
            reopened = MissionStore(url)
            try:
                reopened.initialize()
                rows = json.loads(catalog_bytes(reopened))
                self.assertEqual(rows[:20], before)
                self.assertEqual({r["idMission"] for r in rows[20:]}, set(ids))
            finally:
                reopened.close()
