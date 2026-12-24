"""File persistence, expiry, owner binding and concurrent delivery on synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from portal import Launch, LaunchStore, client
from portal.reconcile import main as reconcile
from portal.results import PortalResults, RETENTION
from server import create_app


class PortalOutboxTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "game.sqlite3"
        self.launch = Launch("synthetic-session", client.Profile(7, "Игрок", 0), "player")
        self.ref = ("test-match", "test-player")
        self.now = [1000]
        self.open_db()
        # This suite isolates the persistent outbox; contract tests exercise
        # actual profile and credit HTTP requests in test_portal_results.
        verification = patch("portal.client.read_profile", return_value=self.launch.profile)
        verification.start()
        self.addCleanup(verification.stop)

    def open_db(self):
        app = create_app("sqlite+pysqlite:///" + self.db.as_posix())
        missions = app.extensions["missions"]
        self.addCleanup(missions.close)
        self.results = PortalResults(app.config, missions.transaction, lambda: self.now[0])
        self.entry = ("sid", "test-ticket", self.launch, {"id": self.ref[1], "results": [
            {"round": 1, "missionId": 2, "points": 3, "deltaTime": 4}]})

    def test_reserved_before_http_and_kept_across_restart(self):
        # Use a realistic epoch so create_app's independent startup pruning
        # and the deterministic retention clock refer to the same date.
        from time import time
        self.now[0] = time()
        self.results.capture(self.ref[0], [self.entry])
        with patch("portal.client.send_points", side_effect=client.PortalError("ack lost")) as write:
            self.assertEqual(self.results.summary(self.launch, self.ref, submit=True)["state"], "unconfirmed")
            self.assertEqual(write.call_count, 1)
        self.open_db()
        with patch("portal.client.send_points") as write:
            self.assertEqual(self.results.owned(self.launch, pending_only=True), [self.ref])
            self.assertEqual(self.results.summary(self.launch, self.ref, submit=True)["state"], "unconfirmed")
            write.assert_not_called()
        foreign_user = Launch(self.launch.session_id, client.Profile(8, "Другой", 0), "player")
        other_grant = Launch("other-session", self.launch.profile, "player")
        for other in (foreign_user, other_grant):
            self.assertEqual(self.results.owned(other), [])
            self.assertIsNone(self.results.summary(other, self.ref, submit=True))
        self.assertNotIn(self.launch.session_id.encode(), self.db.read_bytes())

    def test_process_interruption_during_post_leaves_a_durable_reservation(self):
        from time import time
        self.now[0] = time()
        self.results.capture(self.ref[0], [self.entry])
        with patch("portal.client.send_points", side_effect=SystemExit("process interrupted")):
            with self.assertRaises(SystemExit):
                self.results.summary(self.launch, self.ref, submit=True)
        self.open_db()
        with patch("portal.client.send_points") as write:
            result = self.results.summary(self.launch, self.ref, submit=True)
            self.assertEqual((result["state"], result["canRetry"]), ("unconfirmed", False))
            write.assert_not_called()

    def test_two_concurrent_submissions_only_one_wire_attempt(self):
        self.results.capture(self.ref[0], [self.entry])
        started, release = Event(), Event()
        def send(*_args):
            started.set()
            self.assertTrue(release.wait(5))
        with patch("portal.client.send_points", side_effect=send) as write, ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.results.summary, self.launch, self.ref, submit=True)
            try:
                self.assertTrue(started.wait(5))
                second = pool.submit(self.results.summary, self.launch, self.ref, submit=True)
                self.assertEqual(second.result(timeout=3)["state"], "unconfirmed")
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5)["state"], "saved")
            self.assertEqual(write.call_count, 1)

    def test_only_manually_verified_uncertain_items_can_be_released(self):
        self.results.capture(self.ref[0], [self.entry])
        with patch("portal.client.send_points", side_effect=client.PortalError("no response")):
            self.results.summary(self.launch, self.ref, submit=True)
        args = [str(self.db), "--match", self.ref[0], "--player", self.ref[1],
                "--round", "1", "--mission", "2"]
        with redirect_stdout(io.StringIO()) as output, patch("portal.client.send_points") as write:
            self.assertEqual(reconcile([str(self.db)]), 0)
            self.assertIn("mission=2", output.getvalue())
            self.assertEqual(reconcile([*args, "--verified-outcome", "not-credited"]), 0)
            self.assertEqual(reconcile([*args, "--verified-outcome", "credited"]), 1)
            write.assert_not_called()
            self.assertEqual(self.results.summary(self.launch, self.ref, submit=True)["state"], "saved")
            write.assert_called_once()

    def test_absolute_retention_does_not_extend_on_retry(self):
        self.results.capture(self.ref[0], [self.entry])
        self.now[0] += RETENTION - 1
        self.assertEqual(self.results.owned(self.launch, pending_only=True), [self.ref])
        self.now[0] += 1
        self.assertEqual(self.results.owned(self.launch), [])
        self.assertIsNone(self.results.summary(self.launch, self.ref, submit=True))

    def test_login_binding_keeps_grant_expiry_account_and_isolation(self):
        now = [0]
        store = LaunchStore(clock=lambda: now[0], ttl=3)
        guest = Launch("test-grant", None, "guest")
        one = store.add(guest)
        two = store.add(guest)
        other = store.add(Launch("other-grant", None, "guest"))
        self.assertIsNone(store.bind_profile(one, "not-its-session", self.launch.profile))
        now[0] = 2
        updated = store.bind_profile(one, guest.session_id, self.launch.profile)
        self.assertEqual(store.get(two), updated)
        self.assertIsNone(store.get(other).profile)
        self.assertIsNone(store.bind_profile(one, guest.session_id, client.Profile(8, "Другой", 1)))
        now[0] = 3
        self.assertIsNone(store.get(one))
        self.assertIsNone(store.bind_profile(two, guest.session_id, self.launch.profile))
