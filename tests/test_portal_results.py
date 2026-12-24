"""C5: guest login after a match and idempotent portal point submissions."""

import json
import re
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

from portal import client as portal_client
from server import create_app


class PortalStub(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.calls.append(
            ("GET", self.path, self.headers.get("X-API-Key"), None)
        )
        if self.server.fail_get:
            self.send_error(503)
            return
        session_id = self.path.rsplit("/", 1)[-1]
        profile = self.server.profiles.get(session_id)
        self.reply(200, {} if profile is None else profile)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        self.server.calls.append(
            ("POST", self.path, self.headers.get("X-API-Key"), body)
        )
        if self.path == "/api/account/login":
            if self.server.fail_login:
                self.reply(503, {"error": "down"})
                return
            if not isinstance(body, dict):
                self.reply(200, {})
                return
            account = self.server.accounts.get((
                body.get("sessionId"),
                body.get("login"),
                body.get("password"),
            ))
            if account is None:
                self.reply(200, {})
            else:
                returned = account.get("sessionId", body["sessionId"])
                self.server.profiles[returned] = account
                self.reply(200, {"sessionId": returned, **account})
            return
        if self.path.startswith("/api/sessions/") and self.path.endswith("/points"):
            if self.server.lose_next_ack and self.path == "/api/sessions/alice/points":
                self.server.lose_next_ack = False
                self.server.applied_before_disconnect += body["points"]
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            if self.server.fail_points > 0:
                self.server.fail_points -= 1
                self.reply(self.server.points_error_status, {"error": "down"})
                return
            rebinding = self.server.rebind_after_points
            if rebinding and self.path == f"/api/sessions/{rebinding[0]}/points":
                # Set before the request handler returns, visible to the next GET.
                self.server.profiles[rebinding[0]] = rebinding[1]
                self.server.rebind_after_points = None
            self.reply(200, self.server.points_receipt)
            return
        self.send_error(404)


class PortalResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = ThreadingHTTPServer(("127.0.0.1", 0), PortalStub)
        cls.stub.calls = []
        cls.stub.profiles = {}
        cls.stub.accounts = {}
        cls.stub.fail_get = False
        cls.stub.fail_login = False
        cls.stub.fail_points = 0
        thread = threading.Thread(target=cls.stub.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(cls.stub.server_close)
        cls.addClassCleanup(cls.stub.shutdown)

    def setUp(self):
        self.app = create_app("sqlite+pysqlite:///:memory:")
        self.app.config.update(
            PORTAL_BASE_URL=f"http://127.0.0.1:{self.stub.server_port}",
            PORTAL_API_KEY="fixture-key",
        )
        self.addCleanup(self.app.extensions["missions"].close)
        self.sio = self.app.extensions["socketio"]
        self.store = self.app.extensions["rooms"]
        self.results = self.app.extensions["portal_results"]
        self.http = self.app.test_client()

        self.stub.calls.clear()
        self.stub.fail_get = False
        self.stub.fail_login = False
        self.stub.fail_points = 0
        self.stub.lose_next_ack = False
        self.stub.applied_before_disconnect = 0
        self.stub.points_error_status = 429  # explicitly rejected; retry is safe
        self.stub.points_receipt = {"result": "points saved", "Points": 10}
        self.stub.rebind_after_points = None
        self.stub.profiles = {
            "alice": {"UserId": 10, "Name": "Алиса", "Points": 5},
            "bob": {"userId": 11, "name": "Боб", "points": 0},
        }
        self.stub.accounts = {
            ("guest", "guest_login", "good"): {
                "UserId": 20, "Name": "Гость-Алан", "Points": 1,
            },
        }

    def launch(self, query):
        response = self.http.get("/start" + query)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertNotIn("fixture-key", html)
        return re.search(r'data-portal-ticket="([^"]+)"', html)[1]

    def client(self, ticket):
        sock = self.sio.test_client(
            self.app, auth={"portalSession": ticket} if ticket else {}
        )
        self.addCleanup(
            lambda: sock.disconnect() if sock.is_connected() else None
        )
        sock.get_received()
        return sock

    def events(self, sock):
        return [
            (item["name"], item["args"][0] if item["args"] else None)
            for item in sock.get_received()
        ]

    def payloads(self, sock, name):
        return [payload for event, payload in self.events(sock) if event == name]

    def setup_match(self, queries):
        tickets = [self.launch(query) for query in queries]
        self.tickets = tickets
        clients = [self.client(ticket) for ticket in tickets]
        created = clients[0].emit(
            "create_room", {"name": "Алиса", "topic": "animals"},
            callback=True,
        )
        self.assertTrue(created["ok"])
        code = self.payloads(clients[0], "room_state")[0]["code"]
        ids = [created["playerId"]]
        for index, sock in enumerate(clients[1:], 1):
            ack = sock.emit(
                "join_room", {"code": code, "name": f"Игрок {index}"},
                callback=True,
            )
            self.assertTrue(ack["ok"])
            ids.append(ack["playerId"])
        for sock in clients:
            sock.get_received()
        self.assertTrue(clients[0].emit("start_game", callback=True)["ok"])
        for sock in clients:
            sock.get_received()
        return clients, ids, code

    def play_match(self, clients, ids, code, hint_rounds=None):
        room = self.store._rooms[code]
        for round_number in (1, 2, 3):
            artist_id = room.artist_id
            artist_index = ids.index(artist_id)
            round_id = room.round_id
            option = room.options[0]
            ack = clients[artist_index].emit(
                "choose_word",
                {"roundId": round_id, "optionId": option.id},
                callback=True,
            )
            self.assertTrue(ack["ok"])
            for index, count in (hint_rounds or {}).get(round_number, {}).items():
                for _ in range(count):
                    ack = clients[index].emit(
                        "request_hint", {"roundId": round_id}, callback=True
                    )
                    self.assertTrue(ack["ok"])
            for index, sock in enumerate(clients):
                if index == artist_index:
                    continue
                ack = sock.emit(
                    "guess",
                    {"answer": option.word, "roundId": round_id},
                    callback=True,
                )
                self.assertTrue(ack["ok"])

    def point_calls(self, session_id=None):
        calls = [
            call for call in self.stub.calls
            if call[0] == "POST" and call[1].endswith("/points")
        ]
        if session_id is not None:
            calls = [
                call for call in calls
                if call[1] == f"/api/sessions/{session_id}/points"
            ]
        return calls

    def test_two_authorized_users_get_separate_submissions_and_guest_waits(self):
        sent_before = self.results.sent_count
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest",
        ])
        self.play_match(clients, ids, code)
        portal_results = {
            index: self.payloads(sock, "portal_result")
            for index, sock in enumerate(clients)
        }
        alice = portal_results[0][-1]
        bob = portal_results[1][-1]
        guest = portal_results[2][-1]
        self.assertEqual(alice["state"], "saved")
        self.assertEqual(alice["totalPoints"], 6)
        self.assertEqual(alice["submitted"], 2)
        self.assertEqual(bob["state"], "saved")
        self.assertEqual(bob["totalPoints"], 6)
        self.assertEqual(bob["submitted"], 2)
        self.assertEqual(guest["state"], "login_required")
        self.assertTrue(guest["canLogin"])
        self.assertEqual(guest["totalPoints"], 6)

        alice_calls = self.point_calls("alice")
        bob_calls = self.point_calls("bob")
        self.assertEqual(len(alice_calls), 2)
        self.assertEqual(len(bob_calls), 2)
        self.assertEqual(self.point_calls("guest"), [])
        self.assertEqual(len(self.point_calls()), 4)
        for method, path, key, body in alice_calls + bob_calls:
            self.assertEqual(method, "POST")
            self.assertEqual(key, "fixture-key")
            self.assertIs(type(body["missionId"]), int)
            self.assertEqual(body["points"], 3)
            self.assertIs(type(body["deltatime"]), int)
            self.assertGreaterEqual(body["deltatime"], 0)
        self.assertEqual(self.results.sent_count - sent_before, 4)
        # The portal API is called only for authenticated profiles.
        self.assertFalse(any(call[1] == "/api/sessions/guest/points"
                             for call in self.stub.calls))

    def test_b4_private_hint_matrix_elapsed_seconds_and_missed_word(self):
        """One real HTTP portal double; independent sockets, clock and award ledger."""
        self.stub.profiles["chris"] = {"userId": 12, "name": "Chris", "points": 0}
        sessions = ("alice", "bob", "chris")
        clock = Mock(return_value=1000.0)
        self.store._now = clock
        # Drive the normal timeout callback without a 90-second sleep.
        timer_patch = patch("realtime.rooms.Timer")
        timer = timer_patch.start()
        self.addCleanup(timer_patch.stop)
        clients, ids, code = self.setup_match(["?sessionId=" + s for s in sessions])
        # Each tuple is (guesser, hints, elapsed seconds, expected portal points).
        rounds = (
            ((1, 0, 3.75, 3), (2, 1, 7.25, 2)),
            ((0, 2, 4.25, 2), (2, 3, 8.75, 1)),
            ((1, 0, 5.90, 3),),
        )
        expected = {s: [] for s in sessions}
        for artist, attempts in enumerate(rounds):
            room = self.store._rooms[code]
            self.assertEqual(room.artist_id, ids[artist])
            rid, word = room.round_id, room.options[0]
            clock.return_value += 2.5  # choosing time must not enter deltaTime
            start = clock.return_value
            self.assertTrue(clients[artist].emit("choose_word", {
                "roundId": rid, "optionId": word.id}, callback=True)["ok"])
            for index, count, elapsed, award in attempts:
                for step in range(1, count + 1):
                    ack = clients[index].emit("request_hint", {"roundId": rid}, callback=True)
                    self.assertTrue(ack["ok"])
                    self.assertEqual(ack["remaining"], 3 - step)
                    for observer, client in enumerate(clients):
                        hints = self.payloads(client, "hint")
                        self.assertEqual([(h["roundId"], h["index"]) for h in hints],
                                         [(rid, step)] if observer == index else [])
                clock.return_value = start + elapsed
                self.assertTrue(clients[index].emit("guess", {
                    "roundId": rid, "answer": word.word}, callback=True)["ok"])
                expected[sessions[index]].append({
                    "missionId": word.id, "points": award, "deltatime": int(elapsed)})
            if artist == 2:
                # The remaining guesser fails until timeout. No phantom award.
                clients[0].emit("guess", {"roundId": rid, "answer": "not the word"}, callback=True)
                wrong = self.payloads(clients[0], "guess_result")[-1]
                self.assertEqual((wrong["correct"], wrong["points"]), (False, 0))
                self.assertFalse(self.point_calls())  # flush only at game_over
                clock.return_value = start + 90
                timer.call_args.args[1]()  # scheduled expiry of this guessing phase

        for i, session in enumerate(sessions):
            with self.subTest(session=session):
                events = self.events(clients[i])
                final = next(p for name, p in events if name == "game_over")
                self.assertEqual({p["id"]: p["score"] for p in final["players"]},
                                 dict(zip(ids, (3, 4, 3))))
                result = next(p for name, p in events if name == "portal_result")
                self.assertEqual((result["state"], result["totalPoints"], result["resultsCount"]),
                                 ("saved", (2, 6, 3)[i], len(expected[session])))
                posts = self.point_calls(session)
                self.assertEqual([body for _, _, _, body in posts], expected[session])
                self.assertTrue(all(type(body["deltatime"]) is int for _, _, _, body in posts))
                self.assertTrue(all(key == "fixture-key" for _, _, key, _ in posts))
        self.assertEqual(len(self.point_calls()), 5)

    def test_guest_login_failure_then_success_and_repeat_is_idempotent(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest",
        ])
        # Guest 2 (index 2) uses one hint in round 1: 2 points, then 3.
        self.play_match(clients, ids, code, hint_rounds={1: {2: 1}})
        initial = self.payloads(clients[2], "portal_result")[-1]
        self.assertEqual(initial["state"], "login_required")
        self.assertEqual(initial["totalPoints"], 5)
        self.assertEqual(self.point_calls("guest"), [])

        bad = clients[2].emit(
            "portal_login",
            {"login": "guest_login", "password": "wrong"},
            callback=True,
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["code"], "PORTAL_LOGIN_FAILED")
        self.assertEqual(self.point_calls("guest"), [])
        self.events(clients[2])

        self.stub.fail_login = True
        down = clients[2].emit(
            "portal_login",
            {"login": "guest_login", "password": "good"},
            callback=True,
        )
        self.assertFalse(down["ok"])
        self.assertEqual(down["code"], "PORTAL_UNAVAILABLE")
        self.assertEqual(self.point_calls("guest"), [])
        self.stub.fail_login = False
        self.events(clients[2])

        good = clients[2].emit(
            "portal_login",
            {"login": "guest_login", "password": "good"},
            callback=True,
        )
        self.assertTrue(good["ok"])
        self.assertTrue(good["saved"])
        events = self.events(clients[2])
        saved = [p for n, p in events if n == "portal_result"][-1]
        self.assertEqual(saved["state"], "saved")
        self.assertEqual(saved["totalPoints"], 5)
        self.assertEqual(saved["submitted"], 2)
        login_calls = [
            call for call in self.stub.calls
            if call[1] == "/api/account/login"
        ]
        self.assertEqual(login_calls[-1][3], {
            "sessionId": "guest",
            "login": "guest_login",
            "password": "good",
        })
        guest_calls = self.point_calls("guest")
        self.assertEqual(len(guest_calls), 2)
        self.assertEqual(sorted(call[3]["points"] for call in guest_calls),
                         [2, 3])
        self.assertTrue(all(type(call[3]["deltatime"]) is int
                            for call in guest_calls))
        self.assertEqual(self.stub.calls[-1][1], "/api/sessions/guest/points")

        # A repeated retry / page action must not send the same mission again.
        before = len(self.stub.calls)
        again = clients[2].emit("retry_result", callback=True)
        self.assertTrue(again["ok"])
        self.assertTrue(again["saved"])
        self.assertEqual(len(self.stub.calls), before)
        saved_again = self.payloads(clients[2], "portal_result")[-1]
        self.assertEqual(saved_again["submitted"], 0)
        self.assertEqual(saved_again["alreadySaved"], 2)

        # A second login also skips already-saved results.
        repeat = clients[2].emit(
            "portal_login",
            {"login": "guest_login", "password": "good"},
            callback=True,
        )
        self.assertTrue(repeat["ok"])
        self.assertTrue(repeat["saved"])
        self.assertEqual(len(self.point_calls("guest")), 2)

    def test_portal_failure_shows_error_and_retry_sends_only_unsent_results(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest",
        ])
        self.stub.fail_points = 1
        self.play_match(clients, ids, code)
        results = {
            index: self.payloads(sock, "portal_result")[-1]
            for index, sock in enumerate(clients)
        }
        self.assertEqual(results[0]["state"], "error")
        self.assertEqual(results[0]["totalPoints"], 6)
        self.assertEqual(results[1]["state"], "saved")
        self.assertEqual(results[2]["state"], "login_required")
        # Alice's attempt failed once; Bob's two results succeeded.
        self.assertEqual(len(self.point_calls()), 3)

        before = len(self.stub.calls)
        retry = clients[0].emit("retry_result", callback=True)
        self.assertTrue(retry["ok"])
        self.assertTrue(retry["saved"])
        self.assertEqual(len(self.stub.calls), before + 4)
        saved = self.payloads(clients[0], "portal_result")[-1]
        self.assertEqual(saved["state"], "saved")
        self.assertEqual(saved["submitted"], 2)
        self.assertEqual(len(self.point_calls("alice")), 3)

        before = len(self.stub.calls)
        self.assertTrue(clients[0].emit("retry_result", callback=True)["ok"])
        self.assertEqual(len(self.stub.calls), before)

    def test_results_survive_rematch_leave_refresh_and_login_in_another_room(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest"])
        self.play_match(clients, ids, code)
        first = self.payloads(clients[2], "portal_result")[-1]
        self.assertTrue(clients[0].emit("rematch", callback=True)["ok"])
        self.assertTrue(clients[2].emit("leave_room", callback=True)["ok"])
        clients[2].disconnect()
        guest = self.client(self.tickets[2])
        guest.emit("portal_pending", callback=True)
        self.assertEqual(self.payloads(guest, "portal_result")[-1]["matchId"], first["matchId"])
        unrelated = self.client(self.launch("?sessionId=other"))
        unrelated.emit("portal_pending", callback=True)
        self.assertEqual(self.payloads(unrelated, "portal_result"), [])
        self.assertFalse(unrelated.emit("retry_result", {"matchId": first["matchId"]},
                                        callback=True)["saved"])
        self.assertEqual(self.point_calls("guest"), [])
        good = guest.emit("portal_login", {"login": "guest_login", "password": "good"}, callback=True)
        self.assertTrue(good["saved"])
        self.assertEqual(len(self.point_calls("guest")), 2)
        self.assertEqual(self.payloads(guest, "portal_result")[-1]["totalPoints"], 6)
        for c in clients[:2]:
            c.emit("leave_room", callback=True)
            c.get_received()
        # A new room resolves the same live launch, not its original guest state.
        ack = guest.emit("create_room", {"topic": "animals", "name": "Алан"}, callback=True)
        new_code = self.payloads(guest, "room_state")[0]["code"]
        new_ids = [ack["playerId"]]
        for c in clients[:2]:
            new_ids.append(c.emit("join_room", {"code": new_code, "name": "Игрок"},
                                  callback=True)["playerId"])
        self.assertTrue(guest.emit("start_game", callback=True)["ok"])
        self.play_match([guest, *clients[:2]], new_ids, new_code)
        fresh = self.payloads(guest, "portal_result")[-1]
        self.assertEqual(fresh["state"], "saved")
        self.assertNotEqual(fresh["matchId"], first["matchId"])
        self.assertEqual(len(self.point_calls("guest")), 4)

    def test_two_outstanding_matches_are_credited_after_one_login(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest"])
        self.play_match(clients, ids, code)
        self.assertTrue(clients[0].emit("rematch", callback=True)["ok"])
        self.play_match(clients, ids, code)
        initial = self.payloads(clients[2], "portal_result")
        self.assertEqual(len({r["matchId"] for r in initial}), 2)
        self.assertTrue(clients[2].emit("portal_login",
                       {"login": "guest_login", "password": "good"}, callback=True)["saved"])
        results = self.payloads(clients[2], "portal_result")
        self.assertEqual([r["totalPoints"] for r in results], [6, 6])
        self.assertEqual(len(self.point_calls("guest")), 4)

    def test_remote_commit_without_reply_is_not_replayed_from_second_tab(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest"])
        self.stub.lose_next_ack = True
        self.play_match(clients, ids, code)
        result = self.payloads(clients[0], "portal_result")[-1]
        self.assertEqual((result["state"], result["unconfirmed"], result["pending"]),
                         ("unconfirmed", 1, 1))
        self.assertEqual(self.stub.applied_before_disconnect, 3)
        self.assertEqual(len(self.point_calls("alice")), 1)
        self.assertTrue(clients[0].emit("rematch", callback=True)["ok"])
        fresh = self.client(self.launch("?sessionId=alice"))
        fresh.emit("portal_pending", callback=True)
        self.assertEqual(self.payloads(fresh, "portal_result")[-1]["matchId"], result["matchId"])
        for c in (fresh, clients[0], fresh):
            self.assertFalse(c.emit("retry_result", {"matchId": result["matchId"]},
                                    callback=True)["saved"])
            final = self.payloads(c, "portal_result")[-1]
            self.assertEqual((final["unconfirmed"], final["pending"], final["canRetry"]),
                             (1, 0, False))
        self.assertEqual(len(self.point_calls("alice")), 2)  # two original rewards, not three

    def test_gateway_failure_is_not_proof_of_nonpayment(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest"])
        self.stub.fail_points = 1
        self.stub.points_error_status = 503
        self.play_match(clients, ids, code)
        self.assertEqual(self.payloads(clients[0], "portal_result")[-1]["state"], "unconfirmed")
        for _ in range(2):
            self.assertFalse(clients[0].emit("retry_result", callback=True)["saved"])
        self.assertEqual(len(self.point_calls("alice")), 2)

    def test_official_api_root_or_terminal_api_prefix(self):
        base, key = self.app.config["PORTAL_BASE_URL"], self.app.config["PORTAL_API_KEY"]
        for suffix in ("", "/", "/api", "/api/"):
            with self.subTest(suffix=suffix):
                profile = portal_client.read_profile(base + suffix, key, "alice")
                self.assertEqual(profile.user_id, 10)
                self.assertEqual(self.stub.calls[-1][1], "/api/sessions/alice")
        self.assertFalse(any("/api/api/" in call[1] for call in self.stub.calls))

    def test_account_reassignment_before_delivery_never_credits_new_owner(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest"])
        original = self.stub.profiles["alice"]
        replacement = {"userId": 99, "name": "Other", "points": 0}
        self.stub.profiles["alice"] = replacement
        self.play_match(clients, ids, code)
        result = self.payloads(clients[0], "portal_result")[-1]
        self.assertEqual((result["state"], result["pending"], result["unconfirmed"]),
                         ("error", 2, 0))
        self.assertEqual(self.point_calls("alice"), [])
        self.assertEqual(len(self.point_calls("bob")), 2)
        newer = self.client(self.launch("?sessionId=alice"))
        newer.emit("portal_pending", callback=True)
        self.assertEqual(self.payloads(newer, "portal_result"), [])
        self.assertFalse(newer.emit("retry_result", {"matchId": result["matchId"]},
                                   callback=True)["saved"])
        self.assertEqual(self.point_calls("alice"), [])
        self.stub.profiles["alice"] = original
        self.assertTrue(clients[0].emit("retry_result", callback=True)["saved"])
        self.assertEqual(len(self.point_calls("alice")), 2)

    def test_revalidate_between_individual_credits(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest"])
        original = self.stub.profiles["alice"]
        self.stub.rebind_after_points = ("alice", {"userId": 99, "name": "Other", "points": 0})
        self.play_match(clients, ids, code)
        self.assertEqual(len(self.point_calls("alice")), 1)
        result = self.payloads(clients[0], "portal_result")[-1]
        self.assertEqual((result["state"], result["submitted"], result["pending"]),
                         ("error", 1, 1))
        self.stub.profiles["alice"] = original
        self.assertTrue(clients[0].emit("retry_result", callback=True)["saved"])
        self.assertEqual(len(self.point_calls("alice")), 2)

    def test_profile_unavailable_keeps_results_pending_before_any_post(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest"])
        self.stub.fail_get = True
        self.play_match(clients, ids, code)
        self.assertEqual(self.point_calls(), [])
        result = self.payloads(clients[0], "portal_result")[-1]
        self.assertEqual((result["state"], result["pending"], result["unconfirmed"]),
                         ("error", 2, 0))
        self.stub.fail_get = False
        self.assertTrue(clients[0].emit("retry_result", callback=True)["saved"])
        self.assertEqual(len(self.point_calls("alice")), 2)

    def test_http_success_without_official_receipt_is_not_saved(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest"])
        self.stub.points_receipt = {"error": "could not confirm"}
        self.play_match(clients, ids, code)
        self.assertEqual(len(self.point_calls("alice")), 1)
        result = self.payloads(clients[0], "portal_result")[-1]
        self.assertEqual((result["state"], result["submitted"], result["unconfirmed"],
                          result["pending"]), ("unconfirmed", 0, 1, 1))
        self.stub.points_receipt = {"result": "points saved", "Points": 8}
        self.assertFalse(clients[0].emit("retry_result", callback=True)["saved"])
        self.assertEqual(len(self.point_calls("alice")), 2)
        self.assertFalse(clients[0].emit("retry_result", callback=True)["saved"])
        self.assertEqual(len(self.point_calls("alice")), 2)

    def test_missing_and_malformed_receipts_are_ambiguous(self):
        base, key = self.app.config["PORTAL_BASE_URL"], self.app.config["PORTAL_API_KEY"]
        for response in ({}, {"saved": True}, [], {"result": "points saved"},
                         {"result": "points saved", "Points": True}):
            with self.subTest(response=response):
                self.stub.points_receipt = response
                with self.assertRaises(portal_client.PortalError) as failure:
                    portal_client.send_points(base, key, "alice", 1, 3, 10)
                self.assertNotIsInstance(failure.exception, portal_client.PointsNotApplied)
        self.stub.points_receipt = {"result": "points saved", "Points": 8}
        portal_client.send_points(base, key, "alice", 1, 3, 10)
        self.assertEqual(self.point_calls("alice")[-1][3],
                         {"missionId": 1, "points": 3, "deltatime": 10})

    def test_rotated_login_session_fails_closed_and_keeps_guest_ledger(self):
        clients, ids, code = self.setup_match([
            "?sessionId=alice", "?sessionId=bob", "?sessionId=guest"])
        self.play_match(clients, ids, code)
        result = self.payloads(clients[2], "portal_result")[-1]
        self.stub.accounts[("guest", "guest_login", "good")]["sessionId"] = "guest-rotated"
        ack = clients[2].emit("portal_login",
            {"login": "guest_login", "password": "good"}, callback=True)
        self.assertEqual((ack["ok"], ack["code"]), (False, "PORTAL_SESSION_CHANGED"))
        self.assertEqual(self.point_calls("guest") + self.point_calls("guest-rotated"), [])
        clients[2].emit("portal_pending", callback=True)
        pending = self.payloads(clients[2], "portal_result")[-1]
        self.assertEqual((pending["state"], pending["matchId"], pending["totalPoints"]),
                         ("login_required", result["matchId"], 6))
        new_grant = self.client(self.launch("?sessionId=guest-rotated"))
        new_grant.emit("portal_pending", callback=True)
        self.assertEqual(self.payloads(new_grant, "portal_result"), [])
        self.assertFalse(new_grant.emit("retry_result", {"matchId": result["matchId"]},
                                       callback=True)["saved"])
        self.assertEqual(self.point_calls("guest") + self.point_calls("guest-rotated"), [])

    def test_portal_client_rejects_invalid_points_and_time(self):
        base = self.app.config["PORTAL_BASE_URL"]
        key = self.app.config["PORTAL_API_KEY"]
        for kwargs in (
            {"mission_id": 1, "points": 4, "delta_time": 1},
            {"mission_id": 1, "points": 3, "delta_time": -1},
            {"mission_id": 1, "points": 3, "delta_time": 1.5},
            {"mission_id": "1", "points": 3, "delta_time": 1},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(portal_client.PortalError):
                    portal_client.send_points(base, key, "guest", **kwargs)
        self.assertEqual(self.point_calls(), [])
        with self.assertRaises(portal_client.PortalLoginError):
            portal_client.login(base, key, "guest", "", "good")
