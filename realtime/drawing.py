"""Ordered, room-local drawing history; never persisted to the mission database."""

from dataclasses import dataclass, field
from copy import deepcopy
import math
import re
from time import monotonic

from rooms import RoomError

MAX_POINTS = 64
MAX_PACKETS = 4096
MAX_HISTORY_POINTS = 32768
STROKE_KEYS = {"roundId", "strokeId", "sequence", "tool", "color", "width", "points"}


def number(x, low, high):
    return type(x) in (int, float) and low <= x <= high and math.isfinite(x)


def normalized_packet(data):
    # The transport also caps ingress at 64 KiB, before JSON decoding.
    if set(data) != STROKE_KEYS:
        raise RoomError("INVALID_STROKE")
    stroke_id, seq = data["strokeId"], data["sequence"]
    if not (isinstance(stroke_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", stroke_id)
            and type(seq) is int and 0 <= seq < MAX_PACKETS
            and data["tool"] in ("brush", "eraser")
            and isinstance(data["color"], str) and re.fullmatch(r"#[0-9a-fA-F]{6}", data["color"])
            and number(data["width"], .001, .1)):
        raise RoomError("INVALID_STROKE")
    points = data["points"]
    if not isinstance(points, list) or not 1 <= len(points) <= MAX_POINTS:
        raise RoomError("INVALID_STROKE")
    clean = []
    for point in points:
        if (not isinstance(point, dict) or set(point) != {"x", "y"}
                or not all(number(point[k], 0, 1) for k in ("x", "y"))):
            raise RoomError("INVALID_STROKE")
        clean.append({"x": round(point["x"], 6), "y": round(point["y"], 6)})
    return {**data, "width": round(data["width"], 6), "points": clean}


@dataclass
class RoundCanvas:
    round_id: str
    revision: int = 0
    strokes: list = field(default_factory=list)
    latest: dict = field(default_factory=dict)
    point_count: int = 0
    budgets: dict = field(default_factory=dict)

    def allow(self, key, rate, burst):
        now = monotonic()
        last, tokens = self.budgets.get(key, (now, burst))
        tokens = min(burst, tokens + (now - last) * rate)
        if tokens < 1:
            raise RoomError("DRAWING_RATE")
        self.budgets[key] = now, tokens - 1

    def public(self):
        return {"roundId": self.round_id, "revision": self.revision,
                "strokes": deepcopy(self.strokes)}

    def append(self, packet):
        key, seq = packet["strokeId"], packet["sequence"]
        if seq != self.latest.get(key, -1) + 1:
            raise RoomError("STROKE_ORDER")
        count = len(packet["points"])
        if len(self.strokes) >= MAX_PACKETS or self.point_count + count > MAX_HISTORY_POINTS:
            raise RoomError("CANVAS_FULL")
        self.point_count += count
        self.revision += 1
        packet = {**packet, "revision": self.revision}
        self.latest[key] = seq
        self.strokes.append(packet)
        return packet

    def clear(self):
        self.revision += 1
        self.strokes.clear()
        self.latest.clear()
        self.point_count = 0
        return {"roundId": self.round_id, "revision": self.revision}


class DrawingService:
    """The adapter calls these with its dispatch lock shared by match transitions."""
    def __init__(self, socketio, store):
        self.socketio, self.store = socketio, store

    @staticmethod
    def current(room):
        if room.status != "playing" or room.round_id is None:
            return None
        if room.canvas is None or room.canvas.round_id != room.round_id:
            room.canvas = RoundCanvas(room.round_id)
        return room.canvas

    def snapshot(self, room):
        with self.store._lock:
            canvas = self.current(room)
            return canvas.public() if canvas else None

    def dispatch(self, event, sid, data):
        with self.store._lock:
            try:
                room, player = self.store.membership(sid)
                if room is None:
                    raise RoomError("NOT_IN_ROOM")
                canvas = self.current(room)
                if not canvas:
                    raise RoomError("NO_ACTIVE_ROUND")
                if not isinstance(data, dict) or data.get("roundId") != canvas.round_id:
                    raise RoomError("STALE_ROUND")
                if event == "request_canvas_state":
                    if set(data) != {"roundId"}:
                        raise RoomError("INVALID_STROKE")
                    canvas.allow(("read", player.id), 1, 4)
                    self.socketio.emit("canvas_state", canvas.public(), to=sid, namespace="/")
                else:
                    if room.phase != "guessing" or room.chosen is None:
                        raise RoomError("INVALID_GAME_STATE")
                    if room.artist_id != player.id:
                        raise RoomError("NOT_ARTIST")
                    self.store._require_open_phase(room)
                    canvas.allow(("draw", player.id), 60, 100)
                    if event == "stroke":
                        patch = canvas.append(normalized_packet(data))
                    else:
                        if set(data) != {"roundId"}:
                            raise RoomError("INVALID_STROKE")
                        patch = canvas.clear()
                    self.socketio.emit(event, patch, to=f"game-room:{room.code}",
                                       skip_sid=sid if event == "stroke" else None,
                                       namespace="/")
                return {"ok": True, "roundId": canvas.round_id, "revision": canvas.revision}
            except RoomError as exc:
                return {"ok": False, "code": exc.code, "message": str(exc)}
