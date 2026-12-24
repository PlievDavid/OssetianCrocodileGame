"""C3: word choice, server timers, hints, scoreboard and rematch."""

import unittest

from flask import Flask
from flask_socketio import SocketIO

from realtime.rooms import register_room_events
from rooms import RoomError, RoomStore, WordOption
from rooms.store import hint_text

OPTIONS = [
    WordOption(1, "гӕды", ("гӕды",), "кошка"),
    WordOption(2, "куыдз", ("куыдз",), "собака"),
    WordOption(3, "фынг", ("фынг", "стъол"), "стол"),
]


def draw_options(code, topic):
    return OPTIONS


class FakeClock:
    def __init__(self, value=1000.0):
        self.value = value

    def __call__(self):
        return self.value


class FakeTimer:
    def __init__(self, delay, callback):
        self.delay = delay
        self.callback = callback
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class FakeTimers:
    def __init__(self):
        self.created = []

    def __call__(self, delay, callback):
        timer = FakeTimer(delay, callback)
        self.created.append(timer)
        return timer

    def active(self):
        return [t for t in self.created if not t.cancelled]

    def fire(self, timer):
        self.assert_active(timer)
        timer.callback()

    @staticmethod
    def assert_active(timer):
        if timer.cancelled:
            raise AssertionError("timer was cancelled")


class MatchCycleStoreTests(unittest.TestCase):
    def make_room(self, guests=2, clock=None):
        store = RoomStore(draw_options=draw_options, clock=clock)
        created = store.create("host", "Host", "animals")
        ids = {"host": created.player_id}
        for index in range(guests):
            sid = f"g{index}"
            ids[sid] = store.join(
                sid, f"Guest {index}", created.state["code"]
            ).player_id
        return store, created.state["code"], ids

    def start_and_choose(self, store, sid="host", option_id=1):
        started = store.start(sid) if sid == "host" else None
        self.assertIsNotNone(started)
        choice = store.choose_word("host", {
            "roundId": started.round_started["roundId"],
            "optionId": option_id,
        })
        return started, choice

    def finish_three_round_match(self, store):
        clients = ["host", "g0", "g1"]
        for _ in range(3):
            room = store._rooms[next(iter(store._rooms))]
            artist_id = room.artist_id
            artist_sid = next(p.sid for p in room.players.values()
                              if p.id == artist_id)
            round_id = room.round_id
            store.choose_word(artist_sid, {
                "roundId": round_id, "optionId": 1,
            })
            for sid in clients:
                if sid != artist_sid:
                    store.guess(sid, {"answer": "гӕды", "roundId": round_id})

    def test_only_artist_chooses_an_offered_word(self):
        store, code, _ = self.make_room()
        started = store.start("host")
        round_id = started.round_started["roundId"]
        self.assertEqual(started.state["phase"], "choosing")
        self.assertIsNone(started.word_options["chosenId"])
        self.assertEqual(started.timer["kind"], "choice")
        self.assertGreater(started.timer["delay"], 14.9)
        self.assertLessEqual(started.timer["delay"], 15.0)

        with self.assertRaises(RoomError) as cm:
            store.guess("g0", {"answer": "гӕды", "roundId": round_id})
        self.assertEqual(cm.exception.code, "NO_WORD")
        with self.assertRaises(RoomError) as cm:
            store.choose_word("g0", {"roundId": round_id, "optionId": 1})
        self.assertEqual(cm.exception.code, "NOT_ARTIST")
        with self.assertRaises(RoomError) as cm:
            store.choose_word("host", {"roundId": round_id, "optionId": 99})
        self.assertEqual(cm.exception.code, "INVALID_OPTION")

        chosen = store.choose_word("host", {
            "roundId": round_id, "optionId": 2,
        })
        self.assertEqual(chosen.chosen_word["word"], "куыдз")
        self.assertEqual(chosen.artist_sid, "host")
        self.assertEqual(chosen.state["phase"], "guessing")
        self.assertEqual(chosen.timer["kind"], "round")
        self.assertGreater(chosen.timer["delay"], 89.9)
        self.assertLessEqual(chosen.timer["delay"], 90.0)
        self.assertNotIn("options", chosen.state)
        self.assertNotIn("word", chosen.state)
        with self.assertRaises(RoomError) as cm:
            store.choose_word("host", {"roundId": round_id, "optionId": 1})
        self.assertEqual(cm.exception.code, "WORD_ALREADY_CHOSEN")
        room = store._rooms[code]
        self.assertEqual(room.chosen.id, 2)

    def test_choice_timeout_auto_selects_only_offered_word(self):
        clock = FakeClock()
        store, code, _ = self.make_room(clock=clock)
        started = store.start("host")
        round_id = started.round_started["roundId"]
        clock.value += 16
        result = store.expire_choice(code, round_id)
        self.assertEqual(result.chosen_word["word"], "гӕды")
        self.assertTrue(result.chosen_word["auto"])
        self.assertEqual(result.state["phase"], "guessing")
        self.assertEqual(result.timer["kind"], "round")
        self.assertIsNone(store.expire_choice(code, round_id))

    def test_round_timeout_ends_round_once_and_advances(self):
        clock = FakeClock()
        store, code, ids = self.make_room(clock=clock)
        _, chosen = self.start_and_choose(store)
        round_id = chosen.chosen_word["roundId"]
        clock.value += 95
        result = store.expire_round(code, round_id)
        self.assertEqual(result.round_ended["reason"], "timeout")
        self.assertEqual(result.round_ended["word"], "гӕды")
        self.assertEqual(result.round_started["round"], 2)
        self.assertEqual(result.round_started["artistId"], ids["g0"])
        self.assertEqual(result.timer["kind"], "choice")
        self.assertIsNone(store.expire_round(code, round_id))

    def test_hints_are_limited_private_and_affect_portal_points(self):
        clock = FakeClock(1000.0)
        store, code, ids = self.make_room(guests=3, clock=clock)
        started = store.start("host")
        round_id = started.round_started["roundId"]
        with self.assertRaises(RoomError) as cm:
            store.request_hint("g0", {"roundId": round_id})
        self.assertEqual(cm.exception.code, "NO_WORD")
        clock.value = 1005.0
        store.choose_word("host", {"roundId": round_id, "optionId": 2})
        with self.assertRaises(RoomError) as cm:
            store.request_hint("host", {"roundId": round_id})
        self.assertEqual(cm.exception.code, "NOT_GUESSER")

        hints = [store.request_hint("g2", {"roundId": round_id}).hint
                 for _ in range(3)]
        self.assertEqual([h["index"] for h in hints], [1, 2, 3])
        self.assertEqual([h["remaining"] for h in hints], [2, 1, 0])
        self.assertEqual(hints[0]["text"], "Букв в слове: 5.")
        self.assertEqual(hints[1]["text"], "Первая буква: «К».")
        self.assertEqual(hints[2]["text"], "Перевод: собака.")
        with self.assertRaises(RoomError) as cm:
            store.request_hint("g2", {"roundId": round_id})
        self.assertEqual(cm.exception.code, "HINT_LIMIT")
        store.request_hint("g1", {"roundId": round_id})
        store.request_hint("g1", {"roundId": round_id})
        self.assertNotIn("hints", store._rooms[code].public())
        self.assertNotIn("hintsUsed", store._rooms[code].public())

        clock.value = 1017.0
        store.guess("g0", {"answer": "куыдз", "roundId": round_id})
        store.guess("g1", {"answer": "куыдз", "roundId": round_id})
        store.guess("g2", {"answer": "куыдз", "roundId": round_id})
        records = store.match_records(code)
        by_id = {p["id"]: p["results"] for p in records["players"]}
        self.assertEqual(by_id[ids["g0"]][0]["points"], 3)
        self.assertEqual(by_id[ids["g1"]][0]["points"], 2)
        self.assertEqual(by_id[ids["g2"]][0]["points"], 1)
        self.assertEqual(by_id[ids["g0"]][0]["hintsUsed"], 0)
        self.assertEqual(by_id[ids["g0"]][0]["missionId"], 2)
        self.assertEqual(by_id[ids["g0"]][0]["deltaTime"], 12)
        self.assertIsInstance(by_id[ids["g0"]][0]["deltaTime"], int)

    def test_personal_hints_use_letters_not_spaces_or_punctuation(self):
        # The catalog may contain teacher-authored phrases and accented words.
        for spelling in ("сырх бӕх", "сырх-бӕх", "«сырх бӕх»", "сырх бӕ\u0301х"):
            with self.subTest(spelling=spelling):
                option = WordOption(90, spelling, (), "")
                self.assertEqual(hint_text(option, 0), "Букв в слове: 7.")
                self.assertEqual(hint_text(option, 1), "Первая буква: «С».")
                self.assertEqual(hint_text(option, 2), "Последняя буква: «Х».")
        number = WordOption(91, "2026", (), "год")
        self.assertEqual(hint_text(number, 0), "Букв в слове: 0.")
        self.assertEqual(hint_text(number, 1), "В записи нет букв.")
        self.assertEqual(hint_text(number, 2), "Перевод: год.")

    def test_rematch_resets_scores_and_records_for_another_match(self):
        store, code, ids = self.make_room()
        store.start("host")
        self.finish_three_round_match(store)
        records = store.match_records(code)
        first_match = records["matchId"]
        self.assertTrue(records["finished"])
        self.assertTrue(all(p["score"] > 0
                            for p in store._rooms[code].public()["players"]))
        with self.assertRaises(RoomError) as cm:
            store.rematch("g0")
        self.assertEqual(cm.exception.code, "NOT_HOST")

        again = store.rematch("host")
        self.assertEqual(again.state["status"], "playing")
        self.assertEqual(again.state["round"], 1)
        self.assertEqual(again.state["phase"], "choosing")
        self.assertEqual([p["score"] for p in again.state["players"]], [0, 0, 0])
        fresh = store.match_records(code)
        self.assertNotEqual(fresh["matchId"], first_match)
        self.assertFalse(fresh["finished"])
        self.assertTrue(all(p["results"] == [] for p in fresh["players"]))
        self.assertEqual(set(ids.values()),
                         {p["id"] for p in again.state["players"]})


class MatchCycleEventsTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.io = SocketIO(self.app, async_mode="threading")
        self.clock = FakeClock()
        self.timers = FakeTimers()
        self.store = RoomStore(draw_options=draw_options, clock=self.clock)
        register_room_events(
            self.io,
            topic_exists={"animals"}.__contains__,
            store=self.store,
            timer_factory=self.timers,
        )

    def client(self):
        client = self.io.test_client(self.app)
        self.addCleanup(
            lambda: client.disconnect() if client.is_connected() else None
        )
        return client

    def events(self, client):
        return [(e["name"], e["args"][0] if e["args"] else None)
                for e in client.get_received()]

    def payloads(self, client, name):
        return [p for event, p in self.events(client) if event == name]

    def setup_room(self, guests=2):
        host = self.client()
        created = host.emit(
            "create_room", {"name": "Host", "topic": "animals"}, callback=True
        )
        code = self.payloads(host, "room_state")[0]["code"]
        clients, ids = [host], [created["playerId"]]
        for index in range(guests):
            guest = self.client()
            ack = guest.emit(
                "join_room", {"code": code, "name": f"Guest {index}"},
                callback=True,
            )
            clients.append(guest)
            ids.append(ack["playerId"])
        for client in clients:
            client.get_received()
        self.assertTrue(host.emit("start_game", callback=True)["ok"])
        return clients, ids, code

    def test_artist_choice_phase_timer_and_hidden_word(self):
        (host, guest0, guest1), _, _ = self.setup_room()
        host_events = self.events(host)
        started = [p for n, p in host_events if n == "round_started"][0]
        self.assertEqual(started["phase"], "choosing")
        options = [p for n, p in host_events if n == "word_options"][0]
        self.assertEqual(len(options["options"]), 3)
        for guest in (guest0, guest1):
            events = self.events(guest)
            self.assertEqual(
                [n for n, _ in events].count("word_options"), 0
            )
            state = [p for n, p in events if n == "room_state"][-1]
            self.assertNotIn("word", state)
            self.assertNotIn("options", state)
        choice_timer = self.timers.active()[-1]
        self.assertAlmostEqual(choice_timer.delay, 15.0)

        self.clock.value += 16
        self.timers.fire(choice_timer)
        chosen = self.payloads(host, "chosen_word")[0]
        self.assertEqual(chosen["word"], "гӕды")
        self.assertTrue(chosen["auto"])
        self.assertEqual(chosen["optionId"], 1)
        guest0_events = self.events(guest0)
        self.assertEqual(
            [n for n, _ in guest0_events].count("chosen_word"), 0
        )
        state = [p for n, p in guest0_events if n == "room_state"][-1]
        self.assertEqual(state["phase"], "guessing")
        self.assertEqual(
            [n for n, _ in self.events(guest1)].count("chosen_word"), 0
        )
        guess_timer = self.timers.active()[-1]
        self.assertGreater(guess_timer.delay, 89.9)
        self.assertLessEqual(guess_timer.delay, 90.0)
        self.assertIsNot(guess_timer, choice_timer)

    def test_late_choice_cannot_beat_delayed_auto_choice(self):
        (host, guest, _), _, _ = self.setup_room()
        options = self.payloads(host, "word_options")[0]
        self.clock.value += 15  # deadline itself is outside [start, end).
        ack = host.emit("choose_word", {
            "roundId": options["roundId"], "optionId": 2,
        }, callback=True)
        self.assertEqual((ack["ok"], ack["code"]), (False, "PHASE_EXPIRED"))
        self.assertEqual(self.payloads(host, "chosen_word"), [])
        self.timers.fire(self.timers.active()[-1])
        chosen = self.payloads(host, "chosen_word")
        self.assertEqual([(p["optionId"], p["auto"]) for p in chosen], [(1, True)])
        self.assertEqual(self.payloads(guest, "chosen_word"), [])

    def test_delayed_round_timer_does_not_accept_late_answers_or_hints(self):
        (host, guest, other), _, code = self.setup_room()
        rid = self.payloads(host, "word_options")[0]["roundId"]
        self.assertTrue(host.emit("choose_word", {"roundId": rid, "optionId": 1}, callback=True)["ok"])
        self.clock.value += 90
        rejected = [("request_hint", {}), ("guess", {"answer": "неверно"}),
                    ("guess", {"answer": "гӕды"})]
        for event, body in rejected:
            ack = guest.emit(event, {"roundId": rid, **body}, callback=True)
            self.assertEqual((ack["ok"], ack["code"]), (False, "PHASE_EXPIRED"))
            self.clock.value += 0.5
        self.assertFalse(any(n in ("hint", "guess_result") for n, _ in self.events(guest)))
        self.assertEqual(self.payloads(other, "guess_made"), [])
        room = self.store._rooms[code]
        self.assertEqual([p.score for p in room.players.values()], [0, 0, 0])
        self.assertEqual(room.hints, {})
        self.assertTrue(all(not p["results"] for p in self.store.match_records(code)["players"]))
        timer = self.timers.active()[-1]
        self.timers.fire(timer)
        timer.callback()  # A duplicate wake must not settle or publish a second time.
        self.assertEqual([p["reason"] for p in self.payloads(guest, "round_ended")], ["timeout"])

    def test_last_in_time_inputs_and_server_relative_timer_samples(self):
        (host, guest, other), _, _ = self.setup_room()
        started = self.payloads(host, "round_started")[0]
        self.assertEqual(started["endsAt"] - started["serverNow"], 15000)
        rid = started["roundId"]
        self.clock.value += 14.999
        self.assertTrue(host.emit("choose_word", {"roundId": rid, "optionId": 2}, callback=True)["ok"])
        state = self.payloads(guest, "room_state")[-1]
        self.assertEqual(state["endsAt"] - state["serverNow"], 90000)
        self.clock.value += 89.998
        self.assertTrue(guest.emit("request_hint", {"roundId": rid}, callback=True)["ok"])
        self.assertTrue(guest.emit("guess", {"roundId": rid, "answer": "куыдз"}, callback=True)["ok"])
        self.assertTrue(self.payloads(guest, "guess_result")[-1]["correct"])
        late_state = self.payloads(other, "room_state")[-1]
        self.assertEqual(late_state["endsAt"], state["endsAt"])
        self.assertLessEqual(late_state["endsAt"] - late_state["serverNow"], 3)
        self.assertGreater(late_state["endsAt"] - late_state["serverNow"], 0)

    def test_round_timer_expires_and_starts_next_round_for_new_artist(self):
        (host, guest0, guest1), _, _ = self.setup_room()
        options = self.payloads(host, "word_options")[0]
        self.assertTrue(host.emit("choose_word", {
            "roundId": options["roundId"], "optionId": 2,
        }, callback=True)["ok"])
        chosen = self.payloads(host, "chosen_word")[0]
        self.assertEqual(chosen["word"], "куыдз")
        for client in (host, guest0, guest1):
            client.get_received()

        self.clock.value += 91
        self.timers.fire(self.timers.active()[-1])
        events = self.events(host)
        ended = [p for n, p in events if n == "round_ended"]
        self.assertEqual(ended[0]["reason"], "timeout")
        self.assertEqual(ended[0]["word"], "куыдз")
        started = [p for n, p in events if n == "round_started"]
        self.assertEqual(started[0]["round"], 2)
        self.assertEqual(started[0]["phase"], "choosing")
        # The next artist is guest0 and only they get the new word options.
        guest0_events = self.events(guest0)
        self.assertEqual(
            [p["round"] for n, p in guest0_events if n == "word_options"], [2]
        )
        self.assertEqual(
            [n for n, _ in self.events(guest1)].count("word_options"), 0
        )

    def test_guess_chat_does_not_reveal_correct_answer(self):
        (host, guest0, guest1), _, _ = self.setup_room()
        options = self.payloads(host, "word_options")[0]
        host.emit("choose_word", {
            "roundId": options["roundId"], "optionId": 1,
        }, callback=True)
        for client in (host, guest0, guest1):
            client.get_received()
        guest0.emit("guess", {
            "answer": "неверно", "roundId": options["roundId"],
        }, callback=True)
        made = self.payloads(guest1, "guess_made")
        self.assertEqual(made[0]["text"], "неверно")
        self.assertFalse(made[0]["correct"])
        guest1.emit("guess", {
            "answer": "гӕды", "roundId": options["roundId"],
        }, callback=True)
        made = self.payloads(host, "guess_made")
        self.assertTrue(made[-1]["correct"])
        self.assertIsNone(made[-1]["text"])
        self.assertEqual(self.payloads(host, "guess_result"), [])

    def test_rematch_event_starts_new_match_from_zero(self):
        clients, ids, code = self.setup_room()
        host = clients[0]
        for client in clients:
            client.get_received()
        # Finish all three rounds, choosing the first offered word each time.
        for _ in range(3):
            room = self.store._rooms[code]
            artist_id = room.artist_id
            artist_client = next(
                client for client, pid in zip(clients, ids)
                if pid == artist_id
            )
            round_id = room.round_id
            self.assertTrue(artist_client.emit("choose_word", {
                "roundId": round_id, "optionId": 1,
            }, callback=True)["ok"])
            for client in clients:
                client.get_received()
            for client, pid in zip(clients, ids):
                if pid == artist_id:
                    continue
                client.emit("guess", {
                    "answer": "гӕды", "roundId": round_id,
                }, callback=True)
            for client in clients:
                client.get_received()
        self.assertTrue(self.store._rooms[code].finished)
        self.assertTrue(all(p.score > 0
                            for p in self.store._rooms[code].players.values()))
        self.assertEqual(self.timers.active(), [])

        self.assertTrue(host.emit("rematch", callback=True)["ok"])
        events = self.events(host)
        started = [p for n, p in events if n == "round_started"]
        self.assertEqual(started[-1]["round"], 1)
        state = [p for n, p in events if n == "room_state"][-1]
        self.assertEqual(state["status"], "playing")
        self.assertEqual(state["round"], 1)
        self.assertEqual([p["score"] for p in state["players"]], [0, 0, 0])
        self.assertEqual(len([n for n, _ in events if n == "game_over"]), 0)
        self.assertEqual(len(self.timers.active()), 1)
        self.assertAlmostEqual(self.timers.active()[-1].delay, 15.0)
