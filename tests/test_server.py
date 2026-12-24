import unittest

from server import create_app


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app("sqlite+pysqlite:///:memory:")
        self.socketio = self.app.extensions["socketio"]
        self.addCleanup(self.app.extensions["missions"].close)

    def test_game_page(self):
        response = self.app.test_client().get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Крокодил", response.get_data(as_text=True))

    def test_diagnostics_page(self):
        client = self.app.test_client()
        self.assertEqual(client.get("/diagnostics").status_code, 200)
        with client.get("/static/vendor/socket.io.min.js") as response:
            self.assertEqual(response.status_code, 200)

    def test_topics_api_only_exposes_category_ids_and_labels(self):
        response = self.app.test_client().get("/api/topics")
        self.assertEqual(response.status_code, 200)
        topics = response.get_json()
        self.assertCountEqual(
            topics,
            [
                {"id": "animals", "name": "Животные"},
                {"id": "objects", "name": "Предметы"},
            ],
        )

    def test_room_routes_use_the_dictionary(self):
        player = self.socketio.test_client(self.app)
        self.addCleanup(player.disconnect)
        invalid = player.emit(
            "create_room", {"name": "Давид", "topic": "unknown"}, callback=True
        )
        self.assertEqual(invalid["code"], "INVALID_TOPIC")
        player.get_received()
        created = player.emit(
            "create_room", {"name": "Давид", "topic": "animals"}, callback=True
        )
        self.assertTrue(created["ok"])
        state = next(
            event["args"][0]
            for event in player.get_received()
            if event["name"] == "room_state"
        )
        self.assertEqual(state["topic"], "animals")
        self.assertEqual(state["hostId"], created["playerId"])

    def test_start_and_artist_host_departure_are_wired(self):
        clients = [self.socketio.test_client(self.app) for _ in range(4)]
        for client in clients:
            self.addCleanup(client.disconnect)
        created = clients[0].emit(
            "create_room", {"name": "Host", "topic": "animals"}, callback=True
        )
        self.assertTrue(created["ok"])
        state = next(
            e["args"][0] for e in clients[0].get_received()
            if e["name"] == "room_state"
        )
        guest_ids = []
        for index, client in enumerate(clients[1:], 1):
            ack = client.emit(
                "join_room", {"name": f"Guest {index}", "code": state["code"]},
                callback=True,
            )
            self.assertTrue(ack["ok"])
            guest_ids.append(ack["playerId"])
        for client in clients:
            client.get_received()

        self.assertTrue(clients[0].emit("start_game", callback=True)["ok"])
        for client in clients:
            client.get_received()
        clients[0].emit("leave_room", callback=True)
        events = clients[1].get_received()
        names = [e["name"] for e in events]
        self.assertEqual(names.count("round_ended"), 1)
        self.assertEqual(names.count("round_started"), 1)
        states = [e["args"][0] for e in events if e["name"] == "room_state"]
        self.assertEqual(states[-1]["round"], 2)
        self.assertEqual(states[-1]["hostId"], guest_ids[0])

    def test_word_options_and_guess_are_wired_to_dictionary(self):
        clients = [self.socketio.test_client(self.app) for _ in range(3)]
        for client in clients:
            self.addCleanup(client.disconnect)
        created = clients[0].emit(
            "create_room", {"name": "Host", "topic": "animals"}, callback=True
        )
        self.assertTrue(created["ok"])
        state = next(
            e["args"][0] for e in clients[0].get_received()
            if e["name"] == "room_state"
        )
        for index, client in enumerate(clients[1:], 1):
            ack = client.emit(
                "join_room", {"name": f"Guest {index}", "code": state["code"]},
                callback=True,
            )
            self.assertTrue(ack["ok"])
        for client in clients:
            client.get_received()

        self.assertTrue(clients[0].emit("start_game", callback=True)["ok"])
        options = next(
            e["args"][0] for e in clients[0].get_received()
            if e["name"] == "word_options"
        )
        self.assertEqual(len(options["options"]), 3)
        word = options["options"][0]["word"]
        for client in clients:
            client.get_received()

        choose_ack = clients[0].emit(
            "choose_word",
            {"roundId": options["roundId"], "optionId": options["options"][0]["id"]},
            callback=True,
        )
        self.assertTrue(choose_ack["ok"])
        for client in clients:
            client.get_received()
        ack = clients[1].emit(
            "guess", {"answer": word.upper(), "roundId": options["roundId"]},
            callback=True,
        )
        self.assertTrue(ack["ok"])
        result = next(
            e["args"][0] for e in clients[1].get_received()
            if e["name"] == "guess_result"
        )
        self.assertTrue(result["correct"])
        self.assertEqual(result["points"], 1)

    def test_signal_reaches_both_diagnostic_clients_only(self):
        namespace = "/diagnostics"
        first = self.socketio.test_client(self.app, namespace=namespace)
        second = self.socketio.test_client(self.app, namespace=namespace)
        other = self.socketio.test_client(self.app)
        self.addCleanup(other.disconnect)
        for client in (first, second):
            self.addCleanup(client.disconnect, namespace)

        previous = None
        for sender in (first, second):
            sender.emit("probe", namespace=namespace)
            events = first.get_received(namespace)
            self.assertEqual(events, second.get_received(namespace))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["name"], "probe_result")
            signal = events[0]["args"][0]["id"]
            self.assertRegex(signal, r"^[0-9a-f]{32}$")
            self.assertNotEqual(signal, previous)
            previous = signal
            self.assertEqual(other.get_received(), [])
