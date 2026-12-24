"""B3: answer validation, private guesses, scoring and draws."""

import unittest

from flask import Flask
from flask_socketio import SocketIO

from realtime.rooms import register_room_events
from rooms import RoomError, RoomStore, WordOption, normalize_answer


OPTIONS = [
    WordOption(1, "гӕды", ("гӕды",)),
    WordOption(2, "куыдз", ("куыдз",)),
    WordOption(3, "фынг", ("фынг", "стъол")),
]


def draw_options(code, topic, count=3):
    return OPTIONS


class NormalizeTests(unittest.TestCase):
    def test_case_and_extra_spaces_are_ignored(self):
        self.assertEqual(normalize_answer("  ГӔДЫ  "), normalize_answer("гӕды"))
        self.assertEqual(normalize_answer("гӕ   ды"), normalize_answer("гӕ ды"))
        self.assertEqual(normalize_answer("\n\tФЫНГ "), normalize_answer("фынг"))
        self.assertEqual(normalize_answer(None), "")

    def test_ossetian_letters_stay_distinct(self):
        cyrillic = normalize_answer("гӕды")   # ӕ, U+04D5
        latin = normalize_answer("гæды")      # æ, U+00E6
        decomposed = normalize_answer("гаеды")
        self.assertNotEqual(cyrillic, latin)
        self.assertNotEqual(cyrillic, decomposed)
        self.assertNotEqual(normalize_answer("ГӔДЫ"), latin)


class AnswerStoreTests(unittest.TestCase):
    def make_room(self, guests=2, options=OPTIONS):
        store = RoomStore(
            draw_options=lambda code, topic, count=3: options
        )
        created = store.create("host", "Host", "animals")
        ids = {"host": created.player_id}
        for index in range(guests):
            sid = f"guest{index}"
            ids[sid] = store.join(
                sid, f"Guest {index}", created.state["code"]
            ).player_id
        started = store.start("host")
        store.choose_word("host", {
            "roundId": started.round_started["roundId"],
            "optionId": started.word_options["options"][0]["id"],
        })
        return store, started, ids

    def scores(self, store):
        room = next(iter(store._rooms.values()))
        return {p.name: p.score for p in room.players.values()}

    def test_answer_variants_are_accepted(self):
        for text in ("гӕды", "ГӔДЫ", "  гӕды  ", "гӕды\n"):
            with self.subTest(text=text):
                store, _, _ = self.make_room()
                result = store.guess("guest0", {"answer": text})
                self.assertTrue(result.result["correct"])
                self.assertEqual(result.result["points"], 1)

    def test_latin_ae_and_plain_ae_are_rejected(self):
        for text in ("гæды", "гаеды", "гӕда", ""):
            with self.subTest(text=text):
                store, _, _ = self.make_room()
                result = store.guess("guest0", {"answer": text})
                self.assertFalse(result.result["correct"])
                self.assertEqual(result.result["points"], 0)
                self.assertEqual(result.result["reason"], "wrong")
                self.assertEqual(self.scores(store),
                                 {"Host": 0, "Guest 0": 0, "Guest 1": 0})

    def test_second_accepted_answer_counts(self):
        store, _, _ = self.make_room(
            options=[WordOption(1, "фынг", ("фынг", "стъол"))]
        )
        result = store.guess("guest0", {"answer": "  СТЪОЛ "})
        self.assertTrue(result.result["correct"])
        self.assertEqual(self.scores(store),
                         {"Host": 1, "Guest 0": 1, "Guest 1": 0})

    def test_artist_and_repeat_answers_give_no_points(self):
        store, _, _ = self.make_room()
        artist = store.guess("host", {"answer": "гӕды"})
        self.assertEqual(artist.result["reason"], "artist")
        self.assertEqual(artist.result["points"], 0)

        first = store.guess("guest0", {"answer": "гӕды"})
        self.assertTrue(first.result["correct"])
        repeat = store.guess("guest0", {"answer": "гӕды"})
        self.assertEqual(repeat.result["reason"], "already_guessed")
        self.assertEqual(repeat.result["points"], 0)
        self.assertEqual(self.scores(store),
                         {"Host": 1, "Guest 0": 1, "Guest 1": 0})

    def test_answer_is_hidden_until_round_end(self):
        store, started, _ = self.make_room()
        self.assertNotIn("word", started.state)
        self.assertNotIn("answers", started.state)
        self.assertNotIn("options", started.state)
        self.assertEqual(set(started.word_options["options"][0]), {"id", "word", "translationRu"})
        self.assertNotIn("translationRu", started.state)

        first = store.guess("guest0", {"answer": "гӕды"})
        for key in ("word", "answers", "options"):
            self.assertNotIn(key, first.result)
            self.assertNotIn(key, first.state)

        last = store.guess("guest1", {"answer": "гӕды"})
        self.assertEqual(last.round_ended["word"], "гӕды")
        self.assertEqual(last.round_ended["answers"], ["гӕды"])
        room = next(iter(store._rooms.values()))
        self.assertEqual(room.round, 2)
        for key in ("options", "chosen", "guessed"):
            self.assertNotIn(key, room.public())

    def test_stale_round_is_rejected(self):
        store, _, _ = self.make_room()
        with self.assertRaises(RoomError) as cm:
            store.guess("guest0", {"answer": "гӕды", "roundId": "old"})
        self.assertEqual(cm.exception.code, "STALE_ROUND")

    def test_full_match_scores_and_draw(self):
        store, _, ids = self.make_room()
        # Round 1: Host draws; both guests guess.
        first = store.guess("guest0", {"answer": "гӕды"})
        last = store.guess("guest1", {"answer": "гӕды"})
        self.assertEqual(last.round_ended["reason"], "all_guessed")
        self.assertEqual(last.round_ended["word"], "гӕды")
        self.assertEqual(last.round_ended["answers"], ["гӕды"])
        self.assertEqual(last.round_started["round"], 2)
        self.assertEqual(last.round_started["artistId"], ids["guest0"])
        self.assertIsNone(first.round_ended)

        # Round 2: Guest 0 draws.
        store.choose_word("guest0", {
            "roundId": last.round_started["roundId"],
            "optionId": last.word_options["options"][0]["id"],
        })
        store.guess("host", {"answer": "гӕды"})
        third = store.guess("guest1", {"answer": "гӕды"})
        self.assertEqual(third.round_started["round"], 3)
        self.assertEqual(third.round_started["artistId"], ids["guest1"])

        # Round 3: Guest 1 draws; the match ends in a draw.
        store.choose_word("guest1", {
            "roundId": third.round_started["roundId"],
            "optionId": third.word_options["options"][0]["id"],
        })
        store.guess("guest0", {"answer": "гӕды"})
        final = store.guess("host", {"answer": "гӕды"})
        self.assertIsNotNone(final.game_over)
        self.assertEqual(final.state["status"], "lobby")
        self.assertEqual(
            {p["id"] for p in final.game_over["winners"]}, set(ids.values())
        )
        self.assertEqual([p["score"] for p in final.game_over["players"]],
                         [4, 4, 4])


class AnswerEventsTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.io = SocketIO(self.app, async_mode="threading")
        self.store = register_room_events(
            self.io,
            topic_exists={"animals"}.__contains__,
            draw_options=draw_options,
        )

    def client(self):
        client = self.io.test_client(self.app)
        self.addCleanup(lambda: client.disconnect() if client.is_connected() else None)
        return client

    def events(self, client):
        return [(e["name"], e["args"][0] if e["args"] else None)
                for e in client.get_received()]

    def payloads(self, client, name):
        return [payload for event, payload in self.events(client) if event == name]

    def setup_room(self, guests=2):
        host = self.client()
        created = host.emit(
            "create_room", {"name": "Host", "topic": "animals"}, callback=True
        )
        self.assertTrue(created["ok"])
        code = self.payloads(host, "room_state")[0]["code"]
        clients = [host]
        ids = [created["playerId"]]
        for index in range(guests):
            guest = self.client()
            ack = guest.emit(
                "join_room", {"code": code, "name": f"Guest {index}"},
                callback=True,
            )
            self.assertTrue(ack["ok"])
            clients.append(guest)
            ids.append(ack["playerId"])
        for client in clients:
            client.get_received()
        self.assertTrue(host.emit("start_game", callback=True)["ok"])
        # Leave start events queued: tests inspect who received word_options.
        return clients, ids, code

    def test_options_only_to_artist_and_result_only_to_guesser(self):
        (host, guest0, guest1), _, _ = self.setup_room()
        options = self.payloads(host, "word_options")
        self.assertEqual(len(options), 1)
        self.assertIsNone(options[0]["chosenId"])
        self.assertEqual(self.payloads(guest0, "word_options"), [])
        self.assertEqual(self.payloads(guest1, "word_options"), [])

        self.assertTrue(host.emit("choose_word", {
            "roundId": options[0]["roundId"], "optionId": 1,
        }, callback=True)["ok"])
        host_events = self.events(host)
        chosen = [p for n, p in host_events if n == "chosen_word"]
        self.assertEqual(chosen[0]["word"], "гӕды")
        self.assertNotIn("auto", chosen[0])
        for guest in (guest0, guest1):
            guest_events = self.events(guest)
            self.assertEqual(
                [name for name, _ in guest_events].count("chosen_word"), 0
            )
            guest_states = [p for n, p in guest_events if n == "room_state"]
            self.assertEqual(guest_states[-1]["phase"], "guessing")

        guest0.emit("guess", {"answer": "ГӔДЫ"}, callback=True)
        result = self.payloads(guest0, "guess_result")
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["correct"])
        self.assertEqual(result[0]["points"], 1)
        for key in ("word", "answers", "options"):
            self.assertNotIn(key, result[0])
        self.assertEqual(self.payloads(host, "guess_result"), [])
        guest1_events = self.events(guest1)
        self.assertEqual(
            [name for name, _ in guest1_events].count("guess_result"), 0
        )
        states = [payload for name, payload in guest1_events
                  if name == "room_state"]
        self.assertEqual(
            [p["score"] for p in states[-1]["players"]], [1, 1, 0]
        )

        host.emit("guess", {"answer": "гӕды"}, callback=True)
        artist_result = self.payloads(host, "guess_result")[0]
        self.assertEqual(artist_result["reason"], "artist")
        self.assertEqual(artist_result["points"], 0)

        guest0.emit("guess", {"answer": "гӕды"}, callback=True)
        repeat = self.payloads(guest0, "guess_result")[-1]
        self.assertEqual(repeat["reason"], "already_guessed")
        self.assertEqual(repeat["points"], 0)

        guest1.emit("guess", {"answer": "гӕды"}, callback=True)
        # Guest 0 is the next artist, so it receives the new word options.
        guest0_events = self.events(guest0)
        ended = [p for n, p in guest0_events if n == "round_ended"]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["reason"], "all_guessed")
        self.assertEqual(ended[0]["word"], "гӕды")
        self.assertEqual(ended[0]["answers"], ["гӕды"])

        options = [p for n, p in guest0_events if n == "word_options"]
        self.assertEqual(len(options), 1)
        self.assertEqual(options[0]["round"], 2)
        guest1_events = self.events(guest1)
        self.assertEqual(
            [p for n, p in guest1_events if n == "round_ended"][0]["word"],
            "гӕды",
        )
        self.assertEqual(
            [p["score"] for p in self.payloads(host, "room_state")[-1]["players"]],
            [2, 1, 1],
        )

    def test_last_remaining_guesser_leaves_and_next_present_artist_gets_options(self):
        (host, leaving, next_artist, other), ids, _ = self.setup_room(guests=3)
        options = self.payloads(host, "word_options")[0]
        self.assertTrue(host.emit("choose_word", {
            "roundId": options["roundId"], "optionId": 1,
        }, callback=True)["ok"])
        for client in (next_artist, other):
            self.assertTrue(client.emit("guess", {"answer": "гӕды"}, callback=True)["ok"])
        for client in (host, leaving, next_artist, other):
            client.get_received()
        self.assertTrue(leaving.emit("leave_room", callback=True)["ok"])
        for client in (host, next_artist, other):
            events = self.events(client)
            ended = [p for n, p in events if n == "round_ended"]
            self.assertEqual([p["reason"] for p in ended], ["all_guessed"])
            started = [p for n, p in events if n == "round_started"]
            self.assertEqual([(p["round"], p["artistId"]) for p in started], [(2, ids[2])])
            options = [p["round"] for n, p in events if n == "word_options"]
            self.assertEqual(options, [2] if client is next_artist else [])

    def test_match_winners_are_revealed_as_a_draw(self):
        clients, ids, _ = self.setup_room()
        host = clients[0]
        state = self.payloads(host, "room_state")[-1]
        over = []

        def drain():
            nonlocal state
            for client in clients:
                for name, payload in self.events(client):
                    if name == "game_over":
                        over.append(payload)
                    if client is host and name == "room_state":
                        state = payload

        # Three rounds, each artist chooses and draws while the other two guess.
        for _ in range(3):
            artist_id = state["artistId"]
            artist = next(client for client, pid in zip(clients, ids)
                          if pid == artist_id)
            artist.emit("choose_word", {
                "roundId": state["roundId"], "optionId": 1,
            }, callback=True)
            drain()
            guessers = [client for client, pid in zip(clients, ids)
                        if pid != artist_id]
            for guesser in guessers:
                guesser.emit("guess", {"answer": "гӕды"}, callback=True)
                drain()

        self.assertEqual(len(over), len(clients))
        winners = over[0]["winners"]
        self.assertEqual({p["id"] for p in winners}, set(ids))
        self.assertTrue(all(p["score"] == 4 for p in winners))

        # Final standings are immutable; scores reset only when the host starts again.
        self.assertTrue(host.emit("start_game", callback=True)["ok"])
        for client in clients:
            state = self.payloads(client, "room_state")[-1]
            self.assertEqual([p["score"] for p in state["players"]], [0, 0, 0])
        self.assertTrue(all(p["score"] == 4 for p in winners))
