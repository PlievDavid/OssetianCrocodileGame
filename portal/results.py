"""Durable, session-bound outbox for the portal's non-idempotent points POST."""

from hashlib import sha256
from time import time

from sqlalchemy import text

from . import client


RETENTION = 30 * 24 * 60 * 60


def _digest(value):
    return sha256(str(value).encode("utf-8")).hexdigest()


def _owner(launch):
    return {"owner": _digest(launch.session_id),
            "actor": _digest(launch.profile.user_id) if launch.profile else None}


def _run(conn, sql, params=None):
    return conn.execute(text(sql), params or {})


class PortalResults:
    def __init__(self, config, transaction, clock=time):
        self._config, self._transaction, self._clock = config, transaction, clock
        with transaction() as conn:
            _run(conn, """CREATE TABLE IF NOT EXISTS portal_matches (
                match_id TEXT NOT NULL, player_id TEXT NOT NULL, owner TEXT NOT NULL,
                actor TEXT, created REAL NOT NULL, PRIMARY KEY(match_id, player_id))""")
            _run(conn, """CREATE INDEX IF NOT EXISTS portal_owner_idx
                         ON portal_matches(owner, created)""")
            _run(conn, """CREATE TABLE IF NOT EXISTS portal_points (
                match_id TEXT NOT NULL, player_id TEXT NOT NULL, round INTEGER NOT NULL,
                mission INTEGER NOT NULL, points INTEGER NOT NULL, delta INTEGER NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending'
                    CHECK(state IN ('pending', 'unconfirmed', 'saved')),
                PRIMARY KEY(match_id, player_id, round, mission),
                FOREIGN KEY(match_id, player_id) REFERENCES portal_matches(match_id, player_id)
                    ON DELETE CASCADE)""")
            self._prune(conn)

    def _prune(self, conn):
        _run(conn, "DELETE FROM portal_matches WHERE created <= :cutoff",
             {"cutoff": self._clock() - RETENTION})

    def _target(self):
        return self._config.get("PORTAL_BASE_URL", ""), self._config.get("PORTAL_API_KEY", "")

    def login(self, session_id, login_name, password):
        return client.login(*self._target(), session_id, login_name, password)

    def capture(self, match_id, entries):
        """Freeze final records in one transaction before a rematch can clear the room."""
        with self._transaction() as conn:
            self._prune(conn)
            for _sid, _ticket, launch, player in entries:
                if not launch or not launch.session_id:
                    continue
                args = {**_owner(launch), "m": match_id, "p": player["id"], "now": self._clock()}
                added = _run(conn, """INSERT INTO portal_matches VALUES (:m,:p,:owner,:actor,:now)
                                  ON CONFLICT(match_id,player_id) DO NOTHING""", args)
                if added.rowcount:
                    for row in player["results"]:
                        _run(conn, """INSERT INTO portal_points
                             (match_id,player_id,round,mission,points,delta)
                             VALUES (:m,:p,:round,:missionId,:points,:deltaTime)""",
                             {**args, **row})

    def owned(self, launch, *, match_id=None, player_id=None, pending_only=False):
        if not launch or not launch.session_id:
            return []
        args = {**_owner(launch), "m": match_id, "p": player_id}
        sql = """SELECT m.match_id, m.player_id FROM portal_matches m
                 WHERE owner=:owner AND (actor IS NULL OR actor=:actor)"""
        if match_id is not None:
            sql += " AND m.match_id=:m"
        if player_id is not None:
            sql += " AND m.player_id=:p"
        if pending_only:
            sql += """ AND EXISTS (SELECT 1 FROM portal_points i WHERE i.match_id=m.match_id
                       AND i.player_id=m.player_id AND i.state != 'saved')"""
        with self._transaction() as conn:
            self._prune(conn)
            return list(_run(conn, sql + " ORDER BY m.created, m.match_id, m.player_id", args))

    @staticmethod
    def _rows(conn, args):
        return list(_run(conn, """SELECT round,mission,points,delta,state FROM portal_points
                            WHERE match_id=:m AND player_id=:p ORDER BY round,mission""", args).mappings())

    @staticmethod
    def _transition(conn, args, before, after):
        return _run(conn, """UPDATE portal_points SET state=:after
                    WHERE match_id=:m AND player_id=:p AND round=:r AND mission=:i AND state=:before""",
                    {**args, "before": before, "after": after}).rowcount == 1

    def summary(self, launch, ref, *, submit=False):
        match_id, player_id = ref
        args = {**_owner(launch), "m": match_id, "p": player_id}
        with self._transaction() as conn:
            permitted = _run(conn, """SELECT 1 FROM portal_matches WHERE match_id=:m AND player_id=:p
                           AND owner=:owner AND (actor IS NULL OR actor=:actor)""", args).first()
            if not permitted:
                return None
            if launch.profile and submit:
                _run(conn, """UPDATE portal_matches SET actor=:actor WHERE match_id=:m AND player_id=:p
                           AND owner=:owner AND actor IS NULL""", args)
            rows = self._rows(conn, args)

        base = {"matchId": match_id, "resultId": f"{match_id}:{player_id}",
                "resultsCount": len(rows), "totalPoints": sum(r["points"] for r in rows)}
        if not launch.profile:
            return {"state": "login_required", "canLogin": True, **base}

        sent = 0
        if submit:
            for row in rows:
                if row["state"] != "pending":
                    continue
                item = {**args, "r": row["round"], "i": row["mission"]}
                # Commit the reservation BEFORE going on the wire. Even a process
                # crash or a second tab must never result in a blind second POST.
                with self._transaction() as conn:
                    claimed = self._transition(conn, item, "pending", "unconfirmed")
                if not claimed:
                    continue
                try:
                    # Session bindings can change on the portal. Recheck the
                    # authenticated account immediately before each POST.
                    # The portal still must guarantee binding across GET/POST.
                    try:
                        verified = client.read_profile(*self._target(), launch.session_id)
                    except client.PortalError as exc:
                        raise client.PointsNotApplied("profile could not be verified") from exc
                    if verified is None or str(verified.user_id) != str(launch.profile.user_id):
                        raise client.PointsNotApplied("session identity changed")
                    client.send_points(*self._target(), launch.session_id, row["mission"],
                                       row["points"], row["delta"])
                except client.PointsNotApplied:
                    with self._transaction() as conn:
                        self._transition(conn, item, "unconfirmed", "pending")
                    break
                except client.PortalError:
                    # An ambiguous POST remains quarantined for reconciliation.
                    # Other items, if still pending, can be submitted separately.
                    break
                else:
                    with self._transaction() as conn:
                        self._transition(conn, item, "unconfirmed", "saved")
                    sent += 1
            with self._transaction() as conn:
                rows = self._rows(conn, args)

        unknown = sum(r["state"] == "unconfirmed" for r in rows)
        pending = sum(r["state"] == "pending" for r in rows)
        saved = len(rows) - pending - unknown
        counts = {"submitted": sent, "alreadySaved": max(0, saved - sent), "unconfirmed": unknown,
                  "pending": pending, "canRetry": bool(pending)}
        if unknown:
            return {"state": "unconfirmed", "message": "Портал не подтвердил часть начислений. "
                    "Мы не отправим их повторно без сверки с порталом.", **base, **counts}
        if pending:
            return {"state": "error", "message": "Есть неотправленные баллы. Можно повторить отправку.",
                    **base, **counts}
        return {"state": "saved", **base, **counts}

    @property
    def sent_count(self):
        with self._transaction() as conn:
            return _run(conn, "SELECT count(*) FROM portal_points WHERE state='saved'").scalar_one()
