from uuid import uuid4

from flask_socketio import SocketIO

from realtime.rooms import register_room_events


def register_events(
    socketio: SocketIO,
    *,
    topic_exists,
    on_empty,
    draw_options=None,
    resolve_launch=None,
    portal_results=None,
    launches=None,
    resume_grace=120,
):
    @socketio.on("probe", namespace="/diagnostics")
    def handle_probe():
        socketio.emit(
            "probe_result", {"id": uuid4().hex}, namespace="/diagnostics"
        )

    return register_room_events(
        socketio,
        topic_exists=topic_exists,
        on_empty=on_empty,
        draw_options=draw_options,
        resolve_launch=resolve_launch,
        portal_results=portal_results,
        launches=launches,
        resume_grace=resume_grace,
    )
