"""Per-tab portal launches for the game's existing single-process deployment."""

from collections import OrderedDict
from dataclasses import dataclass
import os
import secrets
from threading import Lock
from time import monotonic

from flask import Blueprint, current_app, make_response, render_template, request, session
from flask_socketio import emit

from .client import PortalError, Profile, read_profile, SESSION_ID


@dataclass(frozen=True)
class Launch:
    session_id: str | None
    profile: Profile | None
    state: str

    def public(self):
        if self.profile:
            return {"state": self.state, "name": self.profile.name, "points": self.profile.points}
        return {"state": self.state}


class LaunchStore:
    """Bounded server-only records. Handles, never portal IDs, go to the browser."""

    def __init__(self, *, ttl=4 * 60 * 60, limit=4096, clock=monotonic):
        self.ttl, self.limit, self.clock = ttl, limit, clock
        self.records, self.lock = OrderedDict(), Lock()

    def add(self, launch):
        with self.lock:
            now = self.clock()
            # Entries are in creation order, with the same absolute lifetime.
            while self.records:
                _, (expires, _) = next(iter(self.records.items()))
                if expires > now and len(self.records) < self.limit:
                    break
                self.records.popitem(last=False)
            key = secrets.token_urlsafe(32)
            self.records[key] = (now + self.ttl, launch)
            return key

    def get(self, key):
        if not isinstance(key, str) or not 1 <= len(key) <= 64:
            return None
        with self.lock:
            record = self.records.get(key)
            if record and record[0] > self.clock():
                return record[1]
            self.records.pop(key, None)
        return None

    def bind_profile(self, ticket, session_id, profile):
        """Upgrade this live, verified grant; never switch an already bound account."""
        with self.lock:
            now = self.clock()
            current = self.records.get(ticket)
            if not current or current[0] <= now or current[1].session_id != session_id:
                return None
            if current[1].profile and str(current[1].profile.user_id) != str(profile.user_id):
                return None
            updated = Launch(session_id, profile, "player")
            # A fresh launch for the identical verified portal session is the same
            # grant. Never change grants already bound to another account.
            for key, (expires, launch) in self.records.items():
                if expires > now and launch.session_id == session_id and (
                    not launch.profile or str(launch.profile.user_id) == str(profile.user_id)
                ):
                    self.records[key] = (expires, updated)
            return updated


def current_launch():
    """For C5: resolve the caller inside a Socket.IO handler; never trust a player ID from JS."""
    return current_app.extensions["portal_launches"].get(session.get("portal_ticket"))


def install_portal(app, socketio):
    store = app.extensions["portal_launches"] = LaunchStore()
    bp = Blueprint("portal", __name__)

    @bp.get("/start")
    def start():
        ids = request.args.getlist("sessionId")
        if not ids or ids == [""]:
            launch = Launch(None, None, "guest")
        elif len(ids) != 1 or not SESSION_ID.fullmatch(ids[0]) or ids[0] in (".", ".."):
            launch = Launch(None, None, "error")
        else:
            try:
                profile = read_profile(app.config["PORTAL_BASE_URL"], app.config["PORTAL_API_KEY"], ids[0])
            except PortalError:
                launch = Launch(None, None, "error")
            else:
                launch = Launch(ids[0], profile, "player" if profile else "guest")
        response = make_response(render_template("game/index.html", portal_ticket=store.add(launch)))
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    app.config.from_mapping(PORTAL_BASE_URL=os.getenv("RUDZYNG_BASE_URL", ""),
                            PORTAL_API_KEY=os.getenv("RUDZYNG_API_KEY", ""))
    app.register_blueprint(bp)

    @socketio.on("connect", namespace="/")
    def connect_player(auth=None):
        ticket = auth.get("portalSession") if isinstance(auth, dict) else None
        launch = store.get(ticket)
        if launch:
            session["portal_ticket"] = ticket  # Flask-SocketIO's connection-local session.
            emit("portal_state", launch.public())
        elif ticket:
            emit("portal_state", {"state": "expired"})
