import json
import re
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from flask import request
from portal import current_launch, Launch, LaunchStore
from server import create_app


class PortalStub(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.calls.append((self.path, self.headers.get("X-API-Key")))
        reply = {
            "sample-alan": {"UserId": 10, "Name": "Алан", "Points": 17},
            "sample-david": {"userId": "id-11", "name": "Давид", "points": 0},
            "sample-guest": {}, "bad": {"Name": "Неполный"}, "array": [],
        }.get(self.path.split("/")[-1])
        if self.path.endswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "/unexpected")
            self.end_headers()
        elif reply is None:
            self.send_error(503)
        else:
            body = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


class PortalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = ThreadingHTTPServer(("127.0.0.1", 0), PortalStub)
        cls.stub.calls = []
        thread = threading.Thread(target=cls.stub.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(cls.stub.server_close)
        cls.addClassCleanup(cls.stub.shutdown)
        cls.app = create_app("sqlite+pysqlite:///:memory:")
        cls.app.config.update(PORTAL_BASE_URL=f"http://127.0.0.1:{cls.stub.server_port}",
                              PORTAL_API_KEY="fixture-key")
        cls.addClassCleanup(cls.app.extensions["missions"].close)
        cls.sio = cls.app.extensions["socketio"]
        cls.observed = {}

        @cls.sio.on("test_capture")
        def capture():
            # Observe the future C5 integration from inside each actual socket context.
            cls.observed[request.sid] = current_launch()
            return request.sid

    def setUp(self):
        self.http = self.app.test_client()
        self.stub.calls.clear()

    def launch(self, query):
        r = self.http.get("/start" + query)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
        self.assertIn("no-store", r.headers["Cache-Control"])
        html = r.get_data(as_text=True)
        self.assertNotIn("fixture-key", html)
        self.assertNotIn("sample-", html)
        return re.search(r'data-portal-ticket="([^"]+)"', html)[1]

    def connect(self, ticket):
        sock = self.sio.test_client(self.app, auth={"portalSession": ticket} if ticket else {})
        self.addCleanup(lambda: sock.disconnect() if sock.is_connected() else None)
        items = [e["args"][0] for e in sock.get_received() if e["name"] == "portal_state"]
        return sock, items

    def local_records(self, *sockets):
        return [self.observed[s.emit("test_capture", callback=True)] for s in sockets]

    def test_two_players_guest_and_reconnect_stay_separate(self):
        a,b,g = [self.launch("?sessionId=sample-" + x) for x in ("alan","david","guest")]
        self.assertEqual(len({a,b,g}), 3)
        p, first = self.connect(a)
        q, second = self.connect(b)
        guest, third = self.connect(g)
        self.assertEqual(first, [{"state":"player","name":"Алан","points":17}])
        self.assertEqual(second, [{"state":"player","name":"Давид","points":0}])
        self.assertEqual(third, [{"state":"guest"}])
        self.assertEqual(p.get_received(), [])
        records = self.local_records(p,q,guest)
        self.assertEqual([x.session_id for x in records], ["sample-alan","sample-david","sample-guest"])
        self.assertEqual([x.profile.user_id if x.profile else None for x in records], [10,"id-11",None])
        p.disconnect()
        p2, again = self.connect(a)
        self.assertEqual(again, first)
        self.assertEqual(self.local_records(p2,q), records[:2])
        self.assertEqual(self.stub.calls, [("/api/sessions/sample-" + x, "fixture-key") for x in ("alan","david","guest")])

    def test_api_failure_is_not_guest_but_lobby_remains_available(self):
        for case in ("down", "bad", "redirect", "array"):
            with self.subTest(case=case):
                sock, events = self.connect(self.launch("?sessionId=" + case))
                self.assertEqual(events, [{"state":"error"}])
                self.assertIsNone(self.local_records(sock)[0].session_id)
                self.assertTrue(sock.emit("create_room", {"name":"Игрок","topic":"animals"}, callback=True)["ok"])
                sock.disconnect()
        self.assertNotIn("/unexpected", [path for path, _ in self.stub.calls])

    def test_missing_empty_and_invalid_launches_do_not_send_requests(self):
        for query, state in [("", "guest"),("?sessionId=","guest"),
                             ("?sessionId=x&sessionId=y","error"),("?sessionId=..","error")]:
            _, events = self.connect(self.launch(query))
            self.assertEqual(events, [{"state":state}])
        self.assertEqual(self.stub.calls, [])

    def test_direct_and_expired_clients_have_no_old_identity(self):
        self.assertNotIn(b"data-portal-ticket=", self.http.get("/").data)
        direct, events = self.connect(None)
        stale, expired = self.connect("no-longer-present")
        self.assertEqual(events, [])
        self.assertEqual(expired, [{"state":"expired"}])
        self.assertEqual(self.local_records(direct, stale), [None, None])

    def test_bounded_store_and_absolute_expiry(self):
        clock = [0]
        store = LaunchStore(ttl=3, limit=2, clock=lambda:clock[0])
        launch = Launch("one",None,"guest")
        one, two, three = [store.add(launch) for _ in range(3)]
        self.assertIsNone(store.get(one))
        self.assertIs(store.get(two), launch)
        clock[0] = 3
        self.assertIsNone(store.get(three))
        self.assertIsNone(store.get([]))
