import argparse
import atexit
import os
from pathlib import Path

from flask import Flask, jsonify, render_template
from flask_socketio import SocketIO

from missions import MissionStore
from portal import current_launch, install_portal
from portal.access_log import PortalRequestHandler
from portal.results import PortalResults
from realtime import register_events
from rooms import WordOption


def create_app(database_url=None):
    app = Flask(__name__)
    selected_url = database_url or os.environ.get("CROCODILE_DATABASE_URL")
    if not selected_url:
        instance = Path(app.instance_path)
        instance.mkdir(parents=True, exist_ok=True)
        database = instance / "crocodile.sqlite3"
        selected_url = f"sqlite+pysqlite:///{database.as_posix()}"

    missions = MissionStore(selected_url)
    missions.initialize()
    app.extensions["missions"] = missions

    def draw_options(code, topic):
        return [
            WordOption(
                item.id,
                item.word,
                item.accepted_answers,
                item.translation_ru,
            )
            for item in missions.draw(code, topic)
        ]

    # Bound drawing ingress before decoding potentially huge Socket.IO payloads.
    socketio = SocketIO(app, async_mode="threading", max_http_buffer_size=64 * 1024)
    install_portal(app, socketio)
    app.extensions["portal_results"] = PortalResults(app.config, missions.transaction)
    app.extensions["rooms"] = register_events(
        socketio,
        topic_exists=lambda topic: missions.get_topic(topic) is not None,
        on_empty=missions.release_room,
        draw_options=draw_options,
        resolve_launch=current_launch,
        launches=app.extensions["portal_launches"],
        portal_results=app.extensions["portal_results"],
        resume_grace=os.environ.get("CROCODILE_RESUME_GRACE_SECONDS", "120"),
    )

    @app.get("/")
    def index():
        return render_template("game/index.html")

    @app.get("/diagnostics")
    def diagnostics():
        return render_template("diagnostics.html")

    @app.get("/api/topics")
    def list_topics():
        return jsonify(missions.list_topics())

    return app


app = create_app()
socketio = app.extensions["socketio"]
atexit.register(app.extensions["missions"].close)


def main():
    parser = argparse.ArgumentParser(description="Осетинский Крокодил")
    parser.add_argument("--host", default="127.0.0.1", help="Адрес привязки")
    parser.add_argument("--port", default=5000, type=int, help="HTTP-порт")
    args = parser.parse_args()
    socketio.run(
        app,
        host=args.host,
        port=args.port,
        debug=False,
        use_reloader=False,
        allow_unsafe_werkzeug=True,
        request_handler=PortalRequestHandler,
    )


if __name__ == "__main__":
    main()
