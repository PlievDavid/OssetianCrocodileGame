"""Local-only fixture for drawing_browser.cjs; no portal writes outside loopback."""
import argparse
import os
from pathlib import Path
import sys
from http.server import ThreadingHTTPServer
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["CROCODILE_DATABASE_URL"] = "sqlite://"
os.environ["RUDZYNG_BASE_URL"] = os.environ["RUDZYNG_API_KEY"] = ""

from flask import jsonify
from server import create_app
from test_portal_results import PortalStub
from portal.access_log import PortalRequestHandler


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=53461)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", 0), PortalStub) as stub:
        stub.calls = []
        stub.fail_login = stub.fail_get = stub.lose_next_ack = False
        stub.fail_points = stub.applied_before_disconnect = 0
        stub.rebind_after_points = None
        stub.points_receipt = {"result": "points saved", "Points": 10}
        stub.profiles = {}
        stub.accounts = {("guest", "guest_login", "good"): {"userId": 20, "name": "Алан", "points": 0}}
        Thread(target=stub.serve_forever, daemon=True).start()
        app = create_app("sqlite://")
        app.config.update(PORTAL_BASE_URL=f"http://127.0.0.1:{stub.server_port}", PORTAL_API_KEY="fixture-key")

        @app.get("/__drawing_fixture/points")
        def points():
            # Synthetic receipt observations only; never expose keys/passwords.
            return jsonify([{"path": path, "body": body} for method,path,_key,body in stub.calls
                            if method == "POST" and path.endswith("/points")])

        app.extensions["socketio"].run(app, host="127.0.0.1", port=args.port, use_reloader=False,
                                       allow_unsafe_werkzeug=True, request_handler=PortalRequestHandler)
