"""Verify the development access log without contacting the real portal."""

import io
import logging
from threading import Thread
import unittest
from urllib.request import urlopen
from unittest.mock import patch

from werkzeug.serving import make_server

from portal.access_log import PortalRequestHandler
from server import create_app


class PortalAccessLogTests(unittest.TestCase):
    def test_launch_query_never_reaches_access_log(self):
        app = create_app("sqlite+pysqlite:///:memory:")
        self.addCleanup(app.extensions["missions"].close)
        server = make_server("127.0.0.1", 0, app, request_handler=PortalRequestHandler)
        self.addCleanup(server.server_close)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        log = logging.getLogger("werkzeug")
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        level = log.level
        log.setLevel(logging.INFO)
        log.addHandler(handler)
        self.addCleanup(log.setLevel, level)
        self.addCleanup(log.removeHandler, handler)
        base = f"http://127.0.0.1:{server.server_port}"
        with patch("portal.read_profile", return_value=None) as lookup:
            with urlopen(base + "/start?x=private-pair&sessionId=fake-test-session") as response:
                self.assertEqual(response.status, 200)
                response.read()
            self.assertEqual(lookup.call_args.args[-1], "fake-test-session")
        with urlopen(base + "/diagnostics") as response:
            response.read()
        lines = stream.getvalue()
        self.assertIn("GET /start HTTP", lines)
        self.assertIn("GET /diagnostics HTTP", lines)
        self.assertNotIn("sessionId", lines)
        self.assertNotIn("fake-test-session", lines)
        self.assertNotIn("private-pair", lines)
