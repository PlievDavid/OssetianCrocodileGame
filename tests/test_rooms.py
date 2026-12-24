"""Room lifecycle contract through the Flask-SocketIO entry point."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest
from unittest.mock import patch

from flask import Flask
from flask_socketio import SocketIO

from realtime.rooms import register_room_events
from rooms import RoomError, RoomStore


class RoomEventsTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.io = SocketIO(self.app, async_mode="threading")
        self.empty = []
        self.store = register_room_events(
            self.io,
            topic_exists={"animals", "objects"}.__contains__,
            on_empty=self.empty.append,
        )

    def client(self):
        client = self.io.test_client(self.app)
        self.addCleanup(
            lambda: client.disconnect() if client.is_connected() else None
        )
        return client

    def payloads(self, client, event="room_state"):
        return [
            e["args"][0] for e in client.get_received() if e["name"] == event
        ]

    def create(self, name="Давид", topic="animals", client=None):
        client = self.client() if client is None else client
        ack = client.emit("create_room", {"name": name, "topic": topic},
                          callback=True)
        self.assertTrue(ack["ok"])
        states = self.payloads(client)
        self.assertEqual(len(states), 1)
        return client, states[0], ack["playerId"]

    def join(self, client, code, name="Алан"):
        return client.emit("join_room", {"name": name, "code": code},
                           callback=True)

    def expect_error(self, client, event, payload, code):
        ack = client.emit(event, payload, callback=True)
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], code)
        self.assertEqual(self.payloads(client, "room_error"), [
            {"code": code, "message": ack["message"]},
        ])
        self.assertTrue(ack["message"])

    def test_creation_public_state_and_ack_are_distinct_from_sid(self):
        client, state, player = self.create("  Алӕксандр  ")
        self.assertRegex(state["code"], r"^[A-Z]{4}$")
        self.assertEqual(state, {
            "code": state["code"], "hostId": player, "topic": "animals",
            "maxPlayers": 8, "status": "lobby",
            "players": [{"id": player, "name": "Алӕксандр", "score": 0}],
        })
        sid = self.io.server.manager.sid_from_eio_sid(client.eio_sid, "/")
        self.assertNotEqual(player, sid)
        self.assertNotIn(sid, str(state))

    def test_join_broadcast_and_repeat_is_idempotent(self):
        first, state, host = self.create()
        second = self.client()
        joined = self.join(second, state["code"].lower())
        guest = joined["playerId"]
        self.assertRegex(joined["resumeToken"], r"^[A-Za-z0-9_-]{43}$")
        first_state = self.payloads(first)
        self.assertEqual(first_state, self.payloads(second))
        self.assertEqual([p["id"] for p in first_state[0]["players"]],
                         [host, guest])
        self.assertNotEqual(host, guest)
        ack = self.join(second, state["code"], "Другое имя")
        self.assertEqual(ack, joined)
        self.assertEqual(ack["code"], state["code"])
        self.assertEqual(self.payloads(second), first_state)
        self.assertEqual(first.get_received(), [])

    def test_invalid_and_unknown_room_code(self):
        client = self.client()
        self.expect_error(client, "join_room", {"code": "????", "name": "A"},
                          "INVALID_CODE")
        self.expect_error(client, "join_room", {"code": "АBCD", "name": "A"},
                          "INVALID_CODE")
        self.expect_error(client, "join_room", {"code": "NONE", "name": "A"},
                          "ROOM_NOT_FOUND")

    def test_name_and_category_validation(self):
        client = self.client()
        for name in [None, " ", "А" * 33, "А\nБ", ["А"]]:
            with self.subTest(name=name):
                self.expect_error(client, "create_room",
                                  {"topic": "animals", "name": name},
                                  "INVALID_NAME")
        for topic in ["", "missing", ["animals"]]:
            with self.subTest(topic=topic):
                self.expect_error(client, "create_room",
                                  {"topic": topic, "name": "Дарья"},
                                  "INVALID_TOPIC")

    def test_eight_players_only_existing_member_can_still_retry(self):
        host, state, _ = self.create()
        guests = [self.client() for _ in range(7)]
        for n, guest in enumerate(guests):
            ack = self.join(guest, state["code"], f"Игрок {n}")
            self.assertTrue(ack["ok"])
        events = self.payloads(host)
        sizes = [len(s["players"]) for s in events]
        self.assertEqual(sizes, list(range(2, 9)))
        for guest in guests:
            guest.get_received()
        full = self.client()
        self.expect_error(
            full, "join_room", {"code": state["code"], "name": "Я"},
            "ROOM_FULL",
        )
        self.assertEqual(host.get_received(), [])
        self.assertTrue(self.join(guests[-1], state["code"])["ok"])
        self.assertEqual(len(self.payloads(guests[-1])[0]["players"]), 8)

    def test_multiroom_prohibited_and_broadcasts_are_isolated(self):
        one, state1, _ = self.create()
        two, state2, _ = self.create("Ирина", "objects")
        self.assertNotEqual(state1["code"], state2["code"])
        guest = self.client()
        self.assertTrue(self.join(guest, state1["code"])["ok"])
        self.assertEqual(two.get_received(), [])
        guest.get_received()
        one.get_received()
        self.expect_error(guest, "join_room",
                          {"name": "Игорь", "code": state2["code"]},
                          "ALREADY_IN_ROOM")
        self.expect_error(guest, "create_room",
                          {"name": "Игорь", "topic": "animals"},
                          "ALREADY_IN_ROOM")
        self.assertEqual(one.get_received(), [])
        self.assertEqual(two.get_received(), [])
        guest.emit("leave_room", callback=True)
        self.assertEqual(two.get_received(), [])
        self.assertEqual(len(self.payloads(one)[0]["players"]), 1)
        self.assertTrue(self.join(guest, state2["code"])["ok"])
        self.assertEqual(one.get_received(), [])

    def test_host_transfer_to_next_on_leave_then_disconnect(self):
        host, state, _ = self.create()
        a, b = self.client(), self.client()
        a_id = self.join(a, state["code"])["playerId"]
        b_id = self.join(b, state["code"])["playerId"]
        for client in (host, a, b):
            client.get_received()
        self.assertEqual(host.emit("leave_room", callback=True), {"ok": True})
        self.assertEqual(host.get_received(), [])
        next_state = self.payloads(a)
        self.assertEqual(self.payloads(b), next_state)
        self.assertEqual(next_state[0]["hostId"], a_id)
        a.disconnect()
        last_state = self.payloads(b)[0]
        self.assertEqual(last_state["hostId"], b_id)
        self.assertEqual([p["id"] for p in last_state["players"]], [b_id])
        self.assertEqual(self.empty, [])
        b.disconnect()
        self.assertEqual(self.empty, [state["code"]])
        self.expect_error(host, "join_room",
                          {"name": "Вернуться", "code": state["code"]},
                          "ROOM_NOT_FOUND")

    def test_departure_only_depends_on_connection_and_is_idempotent(self):
        host, state, _ = self.create()
        guest = self.client()
        self.join(guest, state["code"])
        host.get_received()
        guest.get_received()
        # An extra payload never selects a different member.
        self.assertTrue(guest.emit("leave_room", {"playerId": state["hostId"]},
                                   callback=True)["ok"])
        after = self.payloads(host)[0]
        self.assertEqual(after["players"], state["players"])
        self.assertTrue(guest.emit("leave_room", callback=True)["ok"])
        self.assertEqual(host.get_received(), [])
        self.assertTrue(host.emit("leave_room", callback=True)["ok"])
        self.assertEqual(self.empty, [state["code"]])


class RoomStoreTests(unittest.TestCase):
    def test_collision_is_resolved_and_snapshots_are_detached(self):
        store = RoomStore()
        with patch.object(secrets, "randbelow", return_value=0):
            a = store.create("a", "A", "animals")
            b = store.create("b", "B", "animals")
        self.assertEqual(a.state["code"], "AAAA")
        self.assertEqual(b.state["code"], "AAAB")
        a.state["players"].clear()
        self.assertEqual(len(store.join("c", "C", "AAAA").state["players"]), 2)

    def test_concurrent_admission_never_overfills(self):
        store = RoomStore()
        code = store.create("host", "Host", "objects").state["code"]
        gate = Barrier(12)

        def try_join(i):
            gate.wait(timeout=5)
            try:
                return store.join(str(i), f"Игрок {i}", code).player_id
            except RoomError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(try_join, range(12)))
        self.assertEqual(results.count("ROOM_FULL"), 5)
        self.assertEqual(len(set(results) - {"ROOM_FULL"}), 7)
        room = store.join("host", "Host", code).state
        self.assertEqual(len(room["players"]), 8)

    def test_join_after_lobby_is_rejected_without_creating_a_match(self):
        store = RoomStore()
        code = store.create("host", "Host", "animals").state["code"]
        # Fixture for the phase that a future A3 implementation will own.
        store._rooms[code].status = "playing"
        with self.assertRaises(RoomError) as cm:
            store.join("new", "New", code)
        self.assertEqual(cm.exception.code, "GAME_ALREADY_STARTED")
