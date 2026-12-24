"""Socket.IO adapter for the lobby and match events in the default namespace."""

from itertools import count
from threading import RLock, Timer
from time import monotonic

from flask import request, session

from portal.client import PortalError, PortalLoginError, PortalSessionChanged
from rooms import RoomError, RoomStore
from .drawing import DrawingService

NAMESPACE = "/"


def _channel(code):
    return f"game-room:{code}"


def _default_timer(delay, callback):
    timer = Timer(max(0.0, delay), callback)
    timer.daemon = True
    timer.start()
    return timer


def register_room_events(
    socketio,
    *,
    topic_exists,
    store=None,
    on_empty=None,
    draw_options=None,
    timer_factory=None,
    resolve_launch=None,
    portal_results=None,
    launches=None,
    resume_grace=120,
    resume_clock=monotonic,
    resume_timer_factory=None,
):
    """Install room handlers linked to the server-side topic catalog."""
    store = (
        RoomStore(draw_options=draw_options) if store is None else store
    )
    timer_factory = timer_factory or _default_timer
    resume_timer_factory = resume_timer_factory or _default_timer
    resume_grace = float(resume_grace)
    if not 0 <= resume_grace <= 600:
        raise ValueError("resume grace must be in [0, 600] seconds")
    # Keep enter/leave and the associated broadcast in snapshot order even
    # when requests from two players are handled on different threads.
    dispatch_lock = RLock()
    timers = {}
    timer_versions = {}
    versions = count(1)
    identities = {}
    pending = {}  # old connection SID -> (expiry, nonce, cancel handle)
    superseded = set()  # connected old SIDs may not steal the role back
    drawing = DrawingService(socketio, store)
    login_locks = tuple(RLock() for _ in range(32))

    def emit(event, payload, target):
        if event in ("round_started", "room_state") and payload.get("endsAt") is not None:
            # Stamp immediately before dispatch, on the clock used to compute endsAt.
            payload = {**payload, "serverNow": store.server_now_ms()}
        socketio.emit(event, payload, to=target, namespace=NAMESPACE)

    def reject(sid, error):
        payload = {"code": error.code, "message": str(error)}
        emit("room_error", payload, sid)
        return {"ok": False, **payload}

    def portal_fail(sid, code, message):
        payload = {"code": code, "message": message}
        emit("room_error", payload, sid)
        return {"ok": False, **payload}

    def capture_finished(code):
        # Called under dispatch_lock, before rematch/leave can reset the room.
        if portal_results is None:
            return None
        records = store.match_records(code)
        if not records or not records["finished"]:
            return None
        entries = []
        for player in records["players"]:
            ticket, initial = identities.get(player["sid"], (None, None))
            live = launches.get(ticket)
            entries.append((player["sid"], ticket, live or initial, player))
        portal_results.capture(records["matchId"], entries)
        return records["matchId"], entries

    def deliver_finished(frozen):
        # Network I/O is outside the room lock; only frozen records are used.
        if frozen is None:
            return
        match_id, entries = frozen
        for sid, ticket, initial, player in entries:
            launch = launches.get(ticket)
            if launch and launch.session_id and initial and launch.session_id == initial.session_id:
                result = portal_results.summary(launch, (match_id, player["id"]), submit=True)
            else:
                result = {"state": "login_required", "canLogin": False, "matchId": match_id,
                          "resultsCount": len(player["results"]),
                          "totalPoints": sum(r["points"] for r in player["results"])}
            if result is not None:
                emit("portal_result", result, sid)

    def publish_owned(sid, launch, *, match_id=None, submit=False, restore=False):
        if not launch or not launch.session_id:
            return False
        refs = portal_results.owned(launch, match_id=match_id, pending_only=not match_id)
        if not refs and not restore and not match_id:
            refs = portal_results.owned(launch)[-1:]  # repeat on the final result is a no-op
        states = []
        for ref in refs:
            result = portal_results.summary(launch, ref, submit=submit)
            if result is not None:
                emit("portal_result", result, sid)
                states.append(result["state"])
        return bool(states) and all(state == "saved" for state in states)

    def send_options(options, artist_sid):
        if options is not None and artist_sid is not None:
            emit("word_options", options, artist_sid)

    def cancel_timer(code):
        timer_versions[code] = next(versions)
        handle = timers.pop(code, None)
        if handle is not None:
            handle.cancel()

    def arm_timer(code, timer):
        cancel_timer(code)
        if timer is None:
            return
        version = timer_versions[code]
        round_id = timer["roundId"]
        kind = timer["kind"]

        def fire():
            if timer_versions.get(code) != version:
                return
            frozen = None
            with dispatch_lock:
                if timer_versions.get(code) != version:
                    return
                if kind == "choice":
                    result = store.expire_choice(code, round_id)
                    if result is None:
                        return
                    emit("chosen_word", result.chosen_word, result.artist_sid)
                    emit("room_state", result.state, _channel(code))
                    arm_timer(code, result.timer)
                else:
                    result = store.expire_round(code, round_id)
                    if result is None:
                        return
                    emit_round_change(result)
                    arm_timer(code, result.timer)
                    if result.game_over is not None:
                        frozen = capture_finished(code)
                    if result.state["status"] == "lobby":
                        prune_offline_lobby(code)
            deliver_finished(frozen)

        handle = timer_factory(timer["delay"], fire)
        if timer_versions.get(code) == version:
            timers[code] = handle
        else:
            handle.cancel()

    def emit_round_change(result):
        channel = _channel(result.code)
        if result.round_ended is not None:
            emit("round_ended", result.round_ended, channel)
        if result.round_started is not None:
            emit("round_started", result.round_started, channel)
        send_options(result.word_options, result.artist_sid)
        if result.game_over is not None:
            emit("game_over", result.game_over, channel)
        if result.state is not None:
            emit("room_state", result.state, channel)

    def start_handler(event):
        sid = request.sid
        with dispatch_lock:
            if sid in pending or not socketio.server.manager.is_connected(sid, NAMESPACE):
                return {"ok": False}
            try:
                if event == "rematch":
                    result = store.rematch(sid)
                else:
                    result = store.start(sid)
            except RoomError as exc:
                return reject(sid, exc)
            channel = _channel(result.code)
            emit("room_state", result.state, channel)
            emit("round_started", result.round_started, channel)
            send_options(result.word_options, result.artist_sid)
            arm_timer(result.code, result.timer)
            return {"ok": True}

    def change(event, data):
        sid = request.sid
        data = data if isinstance(data, dict) else {}
        with dispatch_lock:
            if sid in pending or not socketio.server.manager.is_connected(sid, NAMESPACE):
                # A queued event can run after its disconnect handler.
                return {"ok": False}
            if sid in superseded:
                return reject(sid, RoomError("INVALID_RESUME"))
            try:
                if event == "create_room":
                    topic = data.get("topic")
                    if not isinstance(topic, str) or not topic_exists(topic):
                        raise RoomError("INVALID_TOPIC")
                    result = store.create(sid, data.get("name"), topic)
                else:
                    result = store.join(
                        sid, data.get("name"), data.get("code")
                    )
            except RoomError as exc:
                return reject(sid, exc)

            channel = _channel(result.state["code"])
            if result.added:
                try:
                    socketio.server.enter_room(
                        sid, channel, namespace=NAMESPACE
                    )
                except (ValueError, KeyError):
                    # Connection gone before the transport membership was set.
                    removed = store.leave(sid)
                    identities.pop(sid, None)
                    if removed and removed.state is None and on_empty:
                        on_empty(removed.code)
                    return {"ok": False}
            launch = resolve_launch() if resolve_launch is not None else None
            if result.added:
                identities[sid] = (session.get("portal_ticket"), launch)
            emit("room_state", result.state, channel if result.added else sid)
            _, player = store.membership(sid)
            return {"ok": True, "playerId": result.player_id,
                    "code": result.state["code"], "resumeToken": player.resume_token}

    @socketio.on("create_room", namespace=NAMESPACE)
    def create_room(data=None, *extra):
        return change("create_room", None if extra else data)

    @socketio.on("join_room", namespace=NAMESPACE)
    def join_room(data=None, *extra):
        return change("join_room", None if extra else data)

    @socketio.on("start_game", namespace=NAMESPACE)
    def start_game(*_ignored):
        return start_handler("start_game")

    @socketio.on("rematch", namespace=NAMESPACE)
    def rematch(*_ignored):
        return start_handler("rematch")

    @socketio.on("choose_word", namespace=NAMESPACE)
    def choose_word(data=None, *extra):
        sid = request.sid
        with dispatch_lock:
            if sid in pending or not socketio.server.manager.is_connected(sid, NAMESPACE):
                return {"ok": False}
            try:
                result = store.choose_word(sid, None if extra else data)
            except RoomError as exc:
                return reject(sid, exc)
            channel = _channel(result.code)
            emit("chosen_word", result.chosen_word, result.artist_sid)
            emit("room_state", result.state, channel)
            arm_timer(result.code, result.timer)
            return {"ok": True}

    @socketio.on("request_hint", namespace=NAMESPACE)
    def request_hint(data=None, *extra):
        sid = request.sid
        with dispatch_lock:
            if sid in pending or not socketio.server.manager.is_connected(sid, NAMESPACE):
                return {"ok": False}
            try:
                result = store.request_hint(sid, None if extra else data)
            except RoomError as exc:
                return reject(sid, exc)
            emit("hint", result.hint, sid)
            return {"ok": True, "remaining": result.hint["remaining"]}

    @socketio.on("guess", namespace=NAMESPACE)
    def guess(data=None, *extra):
        sid = request.sid
        frozen = None
        with dispatch_lock:
            if sid in pending or not socketio.server.manager.is_connected(sid, NAMESPACE):
                return {"ok": False}
            try:
                result = store.guess(sid, None if extra else data)
            except RoomError as exc:
                return reject(sid, exc)
            channel = _channel(result.code)
            # The answer and other players' guesses stay private.
            emit("guess_result", result.result, sid)
            if result.guess_made is not None:
                emit("guess_made", result.guess_made, channel)
            if result.state is not None:
                emit_round_change(result)
                arm_timer(result.code, result.timer)
                if result.game_over is not None:
                    frozen = capture_finished(result.code)
                if result.state["status"] == "lobby":
                    prune_offline_lobby(result.code)
        deliver_finished(frozen)
        return {"ok": True}

    def cancel_resume(sid):
        entry = pending.pop(sid, None)
        if entry is not None:
            entry[2].cancel()

    def same_portal_grant(old_sid, current):
        # The resume token grants the local room role, not a different portal
        # user's points. The active server-resolved ticket must corroborate it.
        ticket, initial = identities.get(old_sid, (None, None))
        former = (launches.get(ticket) if launches is not None else None) or initial
        former_id = former.session_id if former else None
        current_id = current.session_id if current else None
        if former_id != current_id:
            return False
        if former and former.profile:
            return bool(current and current.profile and
                        str(current.profile.user_id) == str(former.profile.user_id))
        return True

    @socketio.on("resume_room", namespace=NAMESPACE)
    def resume_room(data=None, *extra):
        sid = request.sid
        if not isinstance(data, dict) or extra or set(data) != {"code", "resumeToken"}:
            return reject(sid, RoomError("INVALID_RESUME"))
        with dispatch_lock:
            if sid in superseded or not socketio.server.manager.is_connected(sid, NAMESPACE):
                return reject(sid, RoomError("INVALID_RESUME"))
            try:
                room, player = store.resume_candidate(sid, data["code"], data["resumeToken"])
                old_sid = player.sid
                former = pending.get(old_sid)
                old_online = socketio.server.manager.is_connected(old_sid, NAMESPACE)
                if former is not None and (room.status != "playing" or resume_clock() >= former[0]):
                    raise RoomError("INVALID_RESUME")
                if not former and not old_online and room.status != "playing":
                    raise RoomError("INVALID_RESUME")
                # The transport may mark the old SID disconnected before its
                # disconnect callback acquires dispatch_lock. Active membership
                # still exists here: bind it now, then the delayed old callback
                # will find no membership. A completed explicit leave cannot
                # reach this branch because resume_candidate found no token.
                launch = resolve_launch() if resolve_launch is not None else None
                if not same_portal_grant(old_sid, launch):
                    raise RoomError("INVALID_RESUME")
                if sid != old_sid:
                    # Enter first: should the new connection vanish, leave the old
                    # capability/expiry intact. No other game event can interleave.
                    socketio.server.enter_room(sid, _channel(room.code), namespace=NAMESPACE)
                    try:
                        socketio.server.leave_room(old_sid, _channel(room.code), namespace=NAMESPACE)
                    except (ValueError, KeyError):
                        socketio.server.leave_room(sid, _channel(room.code), namespace=NAMESPACE)
                        raise
                    cancel_resume(old_sid)
                    store.rebind(sid, room, player)
                    identities.pop(old_sid, None)
                    identities[sid] = (session.get("portal_ticket"), launch)
                    if old_online or former is None:
                        # If a disconnect callback is queued it will remove this
                        # marker. A fully suspended SID is already disconnected.
                        superseded.add(old_sid)
                    if old_online:
                        emit("room_replaced", {}, old_sid)
                ack = store.resume_snapshot(room, player)
                ack["canvas"] = drawing.snapshot(room)
                return ack
            except (ValueError, KeyError) as exc:
                return reject(sid, exc if isinstance(exc, RoomError) else RoomError("INVALID_RESUME"))

    def drawing_handler(event):
        def run(data=None, *extra):
            sid = request.sid
            with dispatch_lock:
                if sid in pending or not socketio.server.manager.is_connected(sid, NAMESPACE):
                    return {"ok": False}
                return drawing.dispatch(event, sid, None if extra else data)
        return run

    for event in ("stroke", "clear_canvas", "request_canvas_state"):
        socketio.on_event(event, drawing_handler(event), namespace=NAMESPACE)

    def prune_offline_lobby(code):
        # Match completion (or an aborted match) has already captured scores.
        # Remove disconnected members before a rematch can count them as players.
        for sid in list(pending):
            room, _ = store.membership(sid)
            if room and room.code == code and room.status == "lobby":
                final_depart(sid, prune=False)

    def final_depart(sid, *, prune=True):
        """Normal A5 departure, including expiration of a reconnect grant.
        Called under dispatch lock; return frozen portal writes for delivery outside.
        """
        cancel_resume(sid)
        identities.pop(sid, None)
        result = store.leave(sid)
        if result is None:
            return None
        channel = _channel(result.code)
        if socketio.server.manager.is_connected(sid, NAMESPACE):
            socketio.server.leave_room(sid, channel, namespace=NAMESPACE)
        frozen = None
        if result.state is not None:
            if result.round_ended is not None:
                emit("round_ended", result.round_ended, channel)
            if result.round_started is not None:
                emit("round_started", result.round_started, channel)
            send_options(result.word_options, result.artist_sid)
            if result.game_over is not None:
                emit("game_over", result.game_over, channel)
                frozen = capture_finished(result.code)
            emit("room_state", result.state, channel)
            arm_timer(result.code, result.timer)
            if prune and result.state["status"] == "lobby":
                prune_offline_lobby(result.code)
        else:
            cancel_timer(result.code)
            if on_empty:
                on_empty(result.code)
        return frozen

    def depart(disconnected=False):
        sid = request.sid
        with dispatch_lock:
            if disconnected:
                superseded.discard(sid)
            room, _ = store.membership(sid)
            if disconnected and room and room.status == "playing" and resume_grace:
                # The transport may still appear connected inside its disconnect
                # callback, but no drawing/match action can use the offline SID.
                socketio.server.leave_room(sid, _channel(room.code), namespace=NAMESPACE)
                if sid in pending:
                    return {"ok": True}
                deadline, nonce = resume_clock() + resume_grace, object()

                def expire():
                    with dispatch_lock:
                        entry = pending.get(sid)
                        if entry is None or entry[1] is not nonce:
                            return
                        frozen = final_depart(sid)
                    deliver_finished(frozen)

                handle = resume_timer_factory(resume_grace, expire)
                pending[sid] = (deadline, nonce, handle)
                emit("room_state", room.public(), _channel(room.code))
                return {"ok": True}
            frozen = final_depart(sid)
        deliver_finished(frozen)
        return {"ok": True}

    @socketio.on("portal_pending", namespace=NAMESPACE)
    def portal_pending(*_ignored):
        if portal_results is not None:
            publish_owned(request.sid, resolve_launch(), restore=True)
        return {"ok": True}

    @socketio.on("portal_login", namespace=NAMESPACE)
    def portal_login(data=None, *extra):
        sid = request.sid
        if portal_results is None:
            return portal_fail(sid, "PORTAL_UNAVAILABLE", "Портал недоступен.")
        data = data if isinstance(data, dict) and not extra else {}
        launch = resolve_launch()
        if not launch or not launch.session_id:
            return portal_fail(sid, "PORTAL_SESSION_MISSING",
                               "Вход в рейтинг доступен только при запуске игры из портала.")
        session_id = launch.session_id
        # Serialize first binding for identical grants, not ordinary gameplay.
        with login_locks[hash(session_id) % len(login_locks)]:
            launch = resolve_launch()
            if not launch or launch.session_id != session_id:
                return portal_fail(sid, "PORTAL_SESSION_MISSING", "Сессия истекла.")
            if not portal_results.owned(launch):
                return portal_fail(sid, "PORTAL_RESULT_MISSING", "Нет завершённых матчей для этого запуска.")
            if not launch.profile:
                try:
                    profile = portal_results.login(session_id, data.get("login"), data.get("password"))
                except PortalLoginError:
                    return portal_fail(sid, "PORTAL_LOGIN_FAILED", "Неверный логин или пароль.")
                except PortalSessionChanged:
                    return portal_fail(sid, "PORTAL_SESSION_CHANGED",
                                       "Портал изменил сессию. Результаты сохранены локально; "
                                       "для их переноса нужна проверка порталом.")
                except PortalError:
                    return portal_fail(sid, "PORTAL_UNAVAILABLE", "Портал недоступен. Попробуй позже.")
                launch = launches.bind_profile(session.get("portal_ticket"), session_id, profile)
                if launch is None:
                    return portal_fail(sid, "PORTAL_SESSION_MISSING", "Сессия изменилась. Открой игру из портала.")
        emit("portal_state", launch.public(), sid)
        return {"ok": True, "saved": publish_owned(sid, launch, submit=True)}

    @socketio.on("retry_result", namespace=NAMESPACE)
    def retry_result(data=None, *extra):
        sid = request.sid
        if portal_results is None:
            return portal_fail(sid, "PORTAL_UNAVAILABLE", "Портал недоступен.")
        launch = resolve_launch()
        if not launch or not launch.session_id:
            return portal_fail(sid, "PORTAL_SESSION_MISSING", "Открой игру из портала.")
        # An optional match selects the item; authorization is always server-side.
        match_id = data.get("matchId") if isinstance(data, dict) else None
        if extra or (match_id is not None and (not isinstance(match_id, str) or len(match_id) > 64)):
            return portal_fail(sid, "PORTAL_RESULT_MISSING", "Матч не найден.")
        return {"ok": True, "saved": publish_owned(sid, launch, match_id=match_id, submit=True)}

    @socketio.on("leave_room", namespace=NAMESPACE)
    def leave_room(*_ignored):
        return depart()

    @socketio.on("disconnect", namespace=NAMESPACE)
    def disconnect(_reason=None):
        depart(disconnected=True)

    return store
