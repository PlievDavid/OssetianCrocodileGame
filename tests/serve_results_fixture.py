"""Local-only C5 fixture for browser_portal_results.cjs. No external API or credentials."""
import argparse
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from portal.access_log import PortalRequestHandler
from server import create_app
from test_portal_results import PortalStub


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5092)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", 0), PortalStub) as stub:
        stub.calls = []
        stub.fail_login = stub.fail_get = False
        stub.fail_points = stub.applied_before_disconnect = 0
        stub.lose_next_ack = True
        stub.points_receipt = {"result": "points saved", "Points": 10}
        stub.rebind_after_points = None
        stub.profiles = {"alice": {"userId": 10, "name": "Алиса", "points": 5},
                         "bob": {"userId": 11, "name": "Боб", "points": 0}}
        stub.accounts = {("guest", "guest_login", "good"): {"userId": 20, "name": "Алан", "points": 0}}
        Thread(target=stub.serve_forever, daemon=True).start()
        app = create_app("sqlite+pysqlite:///:memory:")
        app.config.update(PORTAL_BASE_URL=f"http://127.0.0.1:{stub.server_port}", PORTAL_API_KEY="fixture-key")
        app.extensions["socketio"].run(app, host="127.0.0.1", port=args.port, use_reloader=False,
                                       allow_unsafe_werkzeug=True, request_handler=PortalRequestHandler)
