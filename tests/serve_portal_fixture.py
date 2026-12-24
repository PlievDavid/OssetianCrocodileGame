"""Local-only fixture for browser_portal.cjs; no real portal requests or credentials."""
import argparse
from pathlib import Path
import sys
import threading
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import create_app
from test_portal_sessions import PortalStub


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5091)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", 0), PortalStub) as stub:
        stub.calls = []
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        app = create_app("sqlite+pysqlite:///:memory:")
        app.config.update(PORTAL_BASE_URL=f"http://127.0.0.1:{stub.server_port}", PORTAL_API_KEY="fixture-key")
        app.extensions["socketio"].run(app, host="127.0.0.1", port=args.port,
                                       use_reloader=False, allow_unsafe_werkzeug=True)
