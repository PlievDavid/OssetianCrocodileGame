"""A5: departures, host transfer and single round transitions."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from flask import Flask
from flask_socketio import SocketIO

from realtime.rooms import register_room_events
from rooms import RoomError, RoomStore


class MatchStoreTests(unittest.TestCase):
    def make_room(self, guests=4):
        store = RoomStore()
        created = store.create("host", "Host", "animals")
        ids = {"host": created.player_id}
        for index in range(guests):
            sid = f"guest{index}"
            ids[sid] = store.join(sid, f"Guest {index}", created.state["code"]).player_id
        return store, created.state["code"], ids

    def test_start_checks_membership_host_count_and_phase(self):
        store, code, ids = self.make_room(1)
        with self.assertRaises(RoomError) as cm:
            store.start("missing")
        self.assertEqual(cm.exception.code, "NOT_IN_ROOM")
        with self.assertRaises(RoomError) as cm:
            store.start("guest0")
        self.assertEqual(cm.exception.code, "NOT_HOST")
        with self.assertRaises(RoomError) as cm:
            store.start("host")
        self.assertEqual(cm.exception.code, "TOO_FEW_PLAYERS")

        for sid in ("guest1", "guest2"):
            ids[sid] = store.join(sid, sid, code).player_id
        started = store.start("host")
        self.assertEqual(started.state["status"], "playing")
        self.assertEqual(started.state["round"], 1)
        self.assertEqual(started.round_started["artistId"], ids["host"])
        with self.assertRaises(RoomError) as cm:
            store.start("host")
        self.assertEqual(cm.exception.code, "GAME_ALREADY_STARTED")

    def test_artist_host_leaves_and_round_advances_once(self):
        store, _, ids = self.make_room(4)
        store.start("host")
        result = store.leave("host")
        self.assertTrue(result.host_transferred)
        self.assertEqual(result.round_ended["reason"], "artist_left")
        self.assertEqual(result.round_ended["round"], 1)
        self.assertEqual(result.round_started["round"], 2)
        self.assertEqual(result.round_started["artistId"], ids["guest0"])
        self.assertEqual(result.state["hostId"], ids["guest0"])
        self.assertEqual(result.state["artistId"], ids["guest0"])
        self.assertIsNone(store.leave("host"))

    def test_artist_host_leaves_with_three_players_returns_to_lobby(self):
        store, _, _ = self.make_room(2)
        store.start("host")
        result = store.leave("host")
        self.assertEqual(result.round_ended["reason"], "artist_left")
        self.assertIsNone(result.round_started)
        self.assertIsNone(result.game_over)
        self.assertEqual(result.state["status"], "lobby")
        self.assertNotIn("round", result.state)
        self.assertNotIn("artistId", result.state)

    def test_non_artist_leaves_do_not_end_round_or_queue_a_departed_artist(self):
        store, _, ids = self.make_room(4)
        store.start("host")
        guest = store.leave("guest0")
        self.assertIsNone(guest.round_ended)
        self.assertIsNone(guest.round_started)
        self.assertEqual(guest.state["hostId"], ids["host"])
        self.assertEqual(guest.state["artistId"], ids["host"])

        host = store.leave("host")
        self.assertEqual(host.round_started["artistId"], ids["guest1"])
        self.assertEqual(host.round_started["round"], 2)

    def test_too_few_players_aborts_round_and_returns_to_lobby(self):
        store, _, _ = self.make_room(3)
        store.start("host")
        first = store.leave("guest2")
        self.assertIsNone(first.round_ended)
        self.assertEqual(first.state["status"], "playing")
        last = store.leave("guest1")
        self.assertEqual(last.round_ended["reason"], "not_enough_players")
        self.assertIsNone(last.round_started)
        self.assertEqual(last.state["status"], "lobby")

    def test_last_artist_finishes_match(self):
        store, code, _ = self.make_room(4)
        store.start("host")
        store._rooms[code].artist_queue.clear()
        result = store.leave("host")
        self.assertIsNotNone(result.round_ended)
        self.assertIsNotNone(result.game_over)
        self.assertIsNone(result.round_started)
        self.assertEqual(result.state["status"], "lobby")

    def test_empty_room_is_removed(self):
        store, code, _ = self.make_room(2)
        store.start("host")
        for sid in ("host", "guest0", "guest1"):
            result = store.leave(sid)
        self.assertIsNone(result.state)
        with self.assertRaises(RoomError) as cm:
            store.join("later", "Later", code)
        self.assertEqual(cm.exception.code, "ROOM_NOT_FOUND")

    def test_concurrent_artist_and_guest_departures_advance_once(self):
        store, _, _ = self.make_room(4)
        store.start("host")
        gate = Barrier(2)

        def depart(sid):
            gate.wait(timeout=5)
            return store.leave(sid)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(depart, ("host", "guest0")))
        self.assertEqual(sum(r.round_ended is not None for r in results), 1)
        self.assertEqual(sum(r.round_started is not None for r in results), 1)
        final = store._rooms[next(iter(store._rooms))]
        self.assertEqual(final.round, 2)


class MatchEventsTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.io = SocketIO(self.app, async_mode="threading")
        self.empty = []
        self.store = register_room_events(
            self.io,
            topic_exists={"animals"}.__contains__,
            on_empty=self.empty.append,
        )

    def client(self):
        client = self.io.test_client(self.app)
        self.addCleanup(lambda: client.disconnect() if client.is_connected() else None)
        return client

    def payloads(self, client, event):
        return [e["args"][0] for e in client.get_received() if e["name"] == event]

    def room_code(self, client):
        return self.payloads(client, "room_state")[0]["code"]

    def join(self, client, code, name):
        ack = client.emit("join_room", {"code": code, "name": name}, callback=True)
        self.assertTrue(ack["ok"])
        return ack["playerId"]

    def test_artist_host_disconnect_produces_one_round_transition(self):
        host = self.client()
        created = host.emit(
            "create_room", {"name": "Host", "topic": "animals"}, callback=True
        )
        self.assertTrue(created["ok"])
        code = self.room_code(host)
        guests = [self.client() for _ in range(3)]
        ids = [created["playerId"]]
        ids.extend(self.join(client, code, f"Guest {i}") for i, client in enumerate(guests))
        for client in (host, *guests):
            client.get_received()

        ack = host.emit("start_game", callback=True)
        self.assertEqual(ack, {"ok": True})
        for client in (host, *guests):
            events = client.get_received()
            started = [e["args"][0] for e in events if e["name"] == "round_started"]
            states = [e["args"][0] for e in events if e["name"] == "room_state"]
            self.assertEqual(len(started), 1)
            self.assertEqual((states[-1]["status"], states[-1]["round"]),
                             ("playing", 1))

        host.emit("leave_room", callback=True)
        for client in guests:
            events = client.get_received()
            payload = lambda name: [e["args"][0] for e in events if e["name"] == name]
            ended = payload("round_ended")
            started = payload("round_started")
            states = payload("room_state")
            self.assertEqual(len(ended), 1)
            self.assertEqual(len(started), 1)
            self.assertEqual(ended[0]["reason"], "artist_left")
            self.assertEqual((ended[0]["round"], started[0]["round"]), (1, 2))
            self.assertEqual(started[0]["artistId"], ids[1])
            self.assertEqual(states[-1]["hostId"], ids[1])
            self.assertEqual(states[-1]["round"], 2)

        # A repeated departure of the same connection must not emit again.
        self.assertEqual(host.emit("leave_room", callback=True), {"ok": True})
        for client in guests:
            self.assertEqual(client.get_received(), [])

    def test_start_game_permissions_and_phase(self):
        host = self.client()
        created = host.emit(
            "create_room", {"name": "Host", "topic": "animals"}, callback=True
        )
        code = self.room_code(host)
        guest = self.client()
        guest_id = self.join(guest, code, "Guest")

        ack = guest.emit("start_game", callback=True)
        self.assertEqual(ack["code"], "NOT_HOST")
        self.assertEqual(len(self.payloads(guest, "room_error")), 1)
        host.get_received()
        ack = host.emit("start_game", callback=True)
        self.assertEqual(ack["code"], "TOO_FEW_PLAYERS")
        self.assertEqual(len(self.payloads(host, "room_error")), 1)

        others = [self.client(), self.client()]
        for index, client in enumerate(others):
            self.join(client, code, f"Extra {index}")
        for client in (host, guest, *others):
            client.get_received()
        self.assertTrue(host.emit("start_game", callback=True)["ok"])
        self.assertEqual(host.emit("start_game", callback=True)["code"],
                         "GAME_ALREADY_STARTED")
        self.assertNotEqual(guest_id, created["playerId"])

    def test_guest_departure_keeps_round_and_artist(self):
        host = self.client()
        created = host.emit(
            "create_room", {"name": "Host", "topic": "animals"}, callback=True
        )
        code = self.room_code(host)
        guests = [self.client() for _ in range(3)]
        for index, client in enumerate(guests):
            self.join(client, code, f"Guest {index}")
        for client in (host, *guests):
            client.get_received()
        self.assertTrue(host.emit("start_game", callback=True)["ok"])
        for client in (host, *guests):
            client.get_received()

        guests[2].disconnect()
        for client in (host, guests[0], guests[1]):
            events = client.get_received()
            self.assertNotIn("round_ended", [e["name"] for e in events])
            self.assertNotIn("round_started", [e["name"] for e in events])
            states = [e["args"][0] for e in events if e["name"] == "room_state"]
            self.assertEqual(states[-1]["status"], "playing")
            self.assertEqual(states[-1]["artistId"], created["playerId"])

    def test_last_departure_removes_room_without_round_events(self):
        host = self.client()
        host.emit("create_room", {"name": "Host", "topic": "animals"}, callback=True)
        code = self.room_code(host)
        guests = [self.client() for _ in range(2)]
        for index, client in enumerate(guests):
            self.join(client, code, f"Guest {index}")
        for client in (host, *guests):
            client.get_received()
        self.assertTrue(host.emit("start_game", callback=True)["ok"])
        for client in (host, *guests):
            client.get_received()

        # Explicit leave is final even during the active reconnect grace.
        for client in (host, *guests):
            client.emit("leave_room", callback=True)
            client.disconnect()
        self.assertEqual(self.empty, [code])
        self.assertFalse(self.store._rooms)
