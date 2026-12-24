"""Browser fixture: real game and editor, temporary SQLite, loopback-only fake portal."""

import json
import os
from pathlib import Path
import sys
import threading

from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    db = Path(sys.argv[1]).resolve()
    # Do not let this fixture use a deployment database, API or credentials.
    os.environ.update(CROCODILE_DATABASE_URL="sqlite:///" + db.as_posix(),
                      RUDZYNG_BASE_URL="", RUDZYNG_API_KEY="")
    from server import app as game
    from edit import create_app
    from portal.access_log import PortalRequestHandler
    from missions.models import Category
    from sqlalchemy.dialects.sqlite import insert
    from test_teacher_editor import local_portal

    game_store = game.extensions["missions"]
    # One existing, initially empty category makes a normal word draw deterministic.
    with game_store.transaction() as conn:
        conn.execute(insert(Category).on_conflict_do_nothing(index_elements=["id"]),
                     {"id": "test_class", "name": "Проверка редактора"})
    with local_portal() as (_, config):
        editor = create_app(config=config)
        servers = [make_server("127.0.0.1", 0, app, threaded=True,
                               request_handler=PortalRequestHandler) for app in (game, editor)]
        try:
            for server in servers:
                threading.Thread(target=server.serve_forever, daemon=True).start()
            print(json.dumps({key: f"http://127.0.0.1:{server.server_port}" for key, server
                              in zip(("game", "editor"), servers)}), flush=True)
            sys.stdin.readline()   # parent closes its pipe to release just these servers
        finally:
            for server in servers:
                server.shutdown()
                server.server_close()
            editor.extensions["missions"].close()
            game_store.close()


if __name__ == "__main__":
    main()
