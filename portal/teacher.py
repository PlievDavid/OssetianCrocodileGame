"""Explicit teacher grant adapter for edit. Ordinary game profiles are not grants."""

from .client import (
    PortalError, PortalLoginError, _json, _portal_base, _profile, _request, _valid_session,
)


def verify_teacher(mode, base_url, key, session_id):
    """Return a verified Profile or None. Unknown contracts fail closed.

    session-claim-v1 is a test contract, not part of the published player API.
    A deployment must deliberately select it after confirming the role contract.
    """
    if not _valid_session(session_id):
        return None
    if mode != "session-claim-v1":
        raise PortalError("teacher authorization is not configured")
    base = _portal_base(base_url, key)
    try:
        data = _json(_request(base, key, f"/api/sessions/{session_id}"))
    except PortalLoginError:
        return None
    if not isinstance(data, dict):
        raise PortalError("invalid teacher grant")
    if data.get("canEditMissions") is not True:
        return None
    return _profile(data)
