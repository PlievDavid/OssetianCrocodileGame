"""Separate teacher editor. Run python edit.py --help; the game serves no teacher routes."""

import argparse
import hmac
import os
from pathlib import Path
import secrets

from flask import Flask, Response, flash, redirect, render_template, request, session, url_for

from missions import MissionStore
from missions.authoring import PROFILES, InvalidMission, MissionConflict, catalog_bytes, create_mission, export_file
from portal import Launch, LaunchStore
from portal.access_log import PortalRequestHandler
from portal.client import PortalError
from portal.teacher import verify_teacher


def create_app(database_url=None, *, config=None):
    app = Flask(__name__, static_folder="static/edit", static_url_path="/assets")
    app.config.from_mapping(
        SECRET_KEY=secrets.token_bytes(32), SESSION_COOKIE_NAME="croc_edit",
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("CROCODILE_EDIT_HTTPS") == "1",
        MAX_CONTENT_LENGTH=32 * 1024,
        TEACHER_MODE=os.getenv("RUDZYNG_TEACHER_AUTH", ""),
        PORTAL_BASE_URL=os.getenv("RUDZYNG_BASE_URL", ""),
        PORTAL_API_KEY=os.getenv("RUDZYNG_API_KEY", ""),
        EXPORT_PROFILE=os.getenv("CROCODILE_MISSIONS_PROFILE", "edit"),
    )
    if config:
        app.config.update(config)
    if app.config["EXPORT_PROFILE"] not in PROFILES:
        raise ValueError("Unknown missions.json export profile")

    db_url = database_url or os.getenv("CROCODILE_DATABASE_URL")
    if not db_url:
        # Same instance directory and default SQLite location as server.py.
        path = Path(app.instance_path) / "crocodile.sqlite3"
        path.parent.mkdir(parents=True, exist_ok=True)
        db_url = f"sqlite+pysqlite:///{path.as_posix()}"
    store = app.extensions["missions"] = MissionStore(db_url)
    store.initialize()
    grants = LaunchStore(ttl=30 * 60, limit=1024)

    def verify(sid):
        return verify_teacher(app.config["TEACHER_MODE"], app.config["PORTAL_BASE_URL"],
                              app.config["PORTAL_API_KEY"], sid)

    def denied(status):
        return render_template("edit/denied.html", unavailable=status == 503), status

    @app.after_request
    def headers(response):
        response.headers.update({
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        })
        return response

    @app.get("/start")
    def start():
        session.clear()
        ids = request.args.getlist("sessionId")
        if len(ids) != 1:
            return denied(403)
        try:
            profile = verify(ids[0])
        except PortalError:
            return denied(503)
        if profile is None:
            return denied(403)
        session["ticket"] = grants.add(Launch(ids[0], profile, "teacher"))
        session["csrf"] = secrets.token_urlsafe(32)
        return redirect(url_for("index"), code=303)

    @app.before_request
    def require_teacher():
        if request.endpoint not in {"index", "missions_json"}:
            return None
        launch = grants.get(session.get("ticket"))
        if launch is None:
            return denied(403)
        try:
            live = verify(launch.session_id)
        except PortalError:
            return denied(503)
        if live is None or live.user_id != launch.profile.user_id:
            session.clear()
            return denied(403)
        return None

    @app.route("/", methods=["GET", "POST"])
    def index():
        error, status = None, 200
        if request.method == "POST":
            supplied = request.form.get("csrf", "")
            if not supplied.isascii() or not hmac.compare_digest(supplied, session["csrf"]):
                return denied(403)
            try:
                mid = create_mission(store, request.form)
            except InvalidMission as exc:
                error, status = str(exc), 422
            except MissionConflict as exc:
                error, status = str(exc), 409
            else:
                flash(f"Миссия № {mid} сохранена. Она уже доступна в игре.")
                return redirect(url_for("index"), code=303)
        return render_template("edit/form.html", topics=store.list_topics(), error=error,
                               values=request.form, csrf=session["csrf"]), status

    @app.get("/missions.json")
    def missions_json():
        return Response(catalog_bytes(store, app.config["EXPORT_PROFILE"]),
                        content_type="application/json; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="missions.json"'})

    return app


def main():
    parser = argparse.ArgumentParser(description="Редактор миссий для учителя")
    parser.add_argument("--port", type=int, default=5001)
    parser.add_argument("--export", type=Path, metavar="PATH", help="снимок missions.json для импорта")
    args = parser.parse_args()
    app = create_app()
    store = app.extensions["missions"]
    try:
        if args.export:
            export_file(store, args.export, app.config["EXPORT_PROFILE"])
        else:
            app.run(host="127.0.0.1", port=args.port, debug=False, use_reloader=False,
                    request_handler=PortalRequestHandler)
    finally:
        store.close()


if __name__ == "__main__":
    main()
