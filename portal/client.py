"""Portal HTTP client. Credentials and API keys stay on the server."""

from dataclasses import dataclass
import http.client
import json
import re
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request


SESSION_ID = re.compile(r"[A-Za-z0-9._~-]{1,256}")
MAX_RESPONSE = 16_384


class PortalError(Exception):
    """The portal is unavailable or returned something other than its contract."""


class PointsNotApplied(PortalError):
    """Known pre-send failure or explicit rejection; safe to try later."""


class PortalLoginError(PortalError):
    """The portal rejected the login or password, not the transport."""


class PortalSessionChanged(PortalError):
    """The portal returned a different session grant; do not move the ledger."""


@dataclass(frozen=True)
class Profile:
    user_id: int | str
    name: str
    points: int


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Never forward a developer key to a redirected destination.


def _portal_base(base_url, key):
    try:
        parts = urlsplit(base_url or "")
        _ = parts.port  # reject malformed/out-of-range ports
    except ValueError:
        raise PortalError("invalid portal address") from None
    local_http = parts.scheme == "http" and parts.hostname in (
        "127.0.0.1", "::1", "localhost"
    )
    if (
        not key
        or (parts.scheme != "https" and not local_http)
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise PortalError("portal not configured")
    base = base_url.rstrip("/")
    # The official template exposes SERVER_URI ending in /api, while this
    # client owns the /api/... route prefix. Accept either form.
    if parts.path.rstrip("/").endswith("/api"):
        base = base[:-len("/api")]
    return base


def _valid_session(session_id):
    return (
        isinstance(session_id, str)
        and SESSION_ID.fullmatch(session_id) is not None
        and session_id not in (".", "..")
    )


def _request(base, key, path, payload=None, timeout=3, *, writing_points=False):
    headers = {"X-API-Key": key, "Accept": "application/json"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = Request(
        base + path,
        data=data,
        headers=headers,
        method="POST" if payload is not None else "GET",
    )
    try:
        with build_opener(NoRedirect()).open(req, timeout=timeout) as response:
            if writing_points and response.status not in (200, 201, 204):
                # 202, for example, only acknowledges asynchronous acceptance.
                raise PortalError("points outcome unconfirmed")
            if not 200 <= response.status < 300:
                raise PortalError("unexpected status")
            raw = response.read(MAX_RESPONSE + 1)
    except HTTPError as exc:
        status = exc.code
        exc.close()
        if writing_points:
            if status in (400, 401, 403, 404, 405, 415, 422, 429):
                raise PointsNotApplied("points rejected") from None
            # A gateway or portal can fail *after* applying a POST.
            raise PortalError("points outcome unconfirmed") from None
        if status in (400, 401, 403):
            raise PortalLoginError("login rejected") from None
        raise PortalError("unexpected status") from None
    except (OSError, URLError, ValueError, UnicodeError,
            http.client.HTTPException, RecursionError) as exc:
        cause = exc.reason if isinstance(exc, URLError) else exc
        if writing_points and isinstance(cause, (ConnectionRefusedError, socket.gaierror)):
            raise PointsNotApplied("connection not established") from None
        raise PortalError("invalid portal response") from None
    if len(raw) > MAX_RESPONSE:
        raise PortalError("oversized response")
    return raw


def _json(raw):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise PortalError("invalid portal response") from None


def _profile(data):
    if not isinstance(data, dict):
        raise PortalError("invalid profile")
    # Accept both the documented DTO spelling and ASP.NET's camel-case serialization.
    user_id = data.get("UserId", data.get("userId"))
    name = data.get("Name", data.get("name"))
    points = data.get("Points", data.get("points"))
    if (
        type(user_id) not in (int, str)
        or not str(user_id).strip()
        or not isinstance(name, str)
        or not name.strip()
        or len(name) > 256
        or not name.isprintable()
        or type(points) is not int
    ):
        raise PortalError("incomplete profile")
    return Profile(user_id, name.strip(), points)


def read_profile(base_url, key, session_id):
    """Only an empty JSON object is an anonymous player; failures are not guests."""
    if not _valid_session(session_id):
        raise PortalError("invalid session")
    base = _portal_base(base_url, key)
    raw = _request(base, key, f"/api/sessions/{session_id}")
    data = _json(raw)
    if data == {}:
        return None
    profile = _profile(data)
    if "sessionId" in data and data["sessionId"] != session_id:
        raise PortalSessionChanged("portal returned a different session")
    return profile


def login(base_url, key, session_id, login_name, password):
    """POST /api/account/login with the launch session, login and password."""
    if not _valid_session(session_id):
        raise PortalError("invalid session")
    if not isinstance(login_name, str) or not login_name.strip() or len(login_name) > 256:
        raise PortalLoginError("invalid login")
    if not isinstance(password, str) or not password or len(password) > 1024:
        raise PortalLoginError("invalid password")
    base = _portal_base(base_url, key)
    raw = _request(
        base,
        key,
        "/api/account/login",
        {"sessionId": session_id, "login": login_name, "password": password},
    )
    data = _json(raw)
    # The portal contract uses an empty JSON object for wrong credentials.
    if data == {}:
        raise PortalLoginError("login rejected")
    profile = _profile(data)
    # The sample portal returns the input ID. Replacement grants can only
    # be supported once the portal specifies safe ownership/rotation rules.
    if "sessionId" in data and data["sessionId"] != session_id:
        raise PortalSessionChanged("portal returned a different session")
    return profile


def send_points(base_url, key, session_id, mission_id, points, delta_time):
    """POST one mission result to the portal; only a completed response is success."""
    if not _valid_session(session_id):
        raise PointsNotApplied("invalid session")
    if type(mission_id) is not int:
        raise PointsNotApplied("invalid mission id")
    if type(points) is not int or not 0 <= points <= 3:
        raise PointsNotApplied("invalid points")
    if type(delta_time) is not int or delta_time < 0:
        raise PointsNotApplied("invalid deltaTime")
    try:
        base = _portal_base(base_url, key)
    except PortalError as exc:
        raise PointsNotApplied(str(exc)) from None
    raw = _request(
        base,
        key,
        f"/api/sessions/{session_id}/points",
        {
            "missionId": mission_id,
            "points": points,
            "deltatime": delta_time,
        },
        writing_points=True,
    )
    # A transport-level success does not prove a credit. The executable
    # official API fixture produces this receipt; anything else is ambiguous.
    receipt = _json(raw)
    if (not isinstance(receipt, dict) or receipt.get("result") != "points saved"
            or type(receipt.get("Points", receipt.get("points"))) is not int):
        raise PortalError("points outcome unconfirmed")
