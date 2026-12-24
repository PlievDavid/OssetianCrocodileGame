"""Thread-safe, process-local lobby and match state; no network code."""

from dataclasses import dataclass, field
import re
import secrets
import string
from threading import RLock
import time
import unicodedata
from uuid import uuid4

MAX_PLAYERS = 8
MIN_PLAYERS = 3
MAX_NAME_LENGTH = 32
CHOICE_SECONDS = 15
ROUND_SECONDS = 90
HINT_LIMIT = 3

MESSAGES = {
    "INVALID_NAME": (
        "Введите имя длиной от 1 до 32 символов без управляющих знаков."
    ),
    "INVALID_CODE": "Код комнаты должен состоять из четырёх латинских букв.",
    "INVALID_TOPIC": "Выберите существующую категорию.",
    "ALREADY_IN_ROOM": "Сначала выйдите из текущей комнаты.",
    "ROOM_NOT_FOUND": "Комната с таким кодом не найдена.",
    "ROOM_FULL": "В комнате нет свободных мест.",
    "NOT_IN_ROOM": "Сначала создайте комнату или войдите в неё.",
    "NOT_HOST": "Начать матч может только хост комнаты.",
    "TOO_FEW_PLAYERS": f"Для матча нужно не менее {MIN_PLAYERS} игроков.",
    "GAME_ALREADY_STARTED": "Игра в этой комнате уже началась.",
    "INVALID_RESUME": "Не удалось восстановить участие в комнате.",
    "INVALID_STROKE": "Некорректные данные рисунка.",
    "STROKE_ORDER": "Нарушена последовательность штриха.",
    "CANVAS_FULL": "Холст заполнен. Очистите его перед новым рисунком.",
    "DRAWING_RATE": "Слишком много запросов к холсту.",
    "INVALID_GAME_STATE": "Сейчас нельзя рисовать.",
    "NO_ACTIVE_ROUND": "Сейчас нет активного раунда.",
    "NO_WORD": "Для раунда ещё не выбрано слово.",
    "PHASE_EXPIRED": "Время этой фазы раунда истекло.",
    "STALE_ROUND": "Ответ относится к завершённому раунду.",
    "NOT_ARTIST": "Выбрать слово может только художник.",
    "INVALID_OPTION": "Такой вариант слова не предлагался.",
    "WORD_ALREADY_CHOSEN": "Слово уже выбрано.",
    "NOT_GUESSER": "Художник не может просить подсказку.",
    "ALREADY_GUESSED": "Ты уже отгадал слово в этом раунде.",
    "HINT_LIMIT": "Все три подсказки уже использованы.",
    "NO_ROOM_CODES": "Свободных кодов комнат не осталось. Попробуйте позднее.",
}


class RoomError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(MESSAGES[code])


def clean_name(name):
    if not isinstance(name, str) or not name.isprintable():
        raise RoomError("INVALID_NAME")
    name = unicodedata.normalize("NFC", name.strip())
    if not 1 <= len(name) <= MAX_NAME_LENGTH:
        raise RoomError("INVALID_NAME")
    return name


def clean_code(code):
    if not isinstance(code, str) or not re.fullmatch(
        r"[A-Za-z]{4}", code.strip()
    ):
        raise RoomError("INVALID_CODE")
    return code.strip().upper()


def normalize_answer(text):
    """Fold case and whitespace without changing Ossetian letters.

    NFC keeps distinct Cyrillic characters distinct; NFKC or transliteration
    would turn ӕ into ае or into the Latin æ, which must not match.
    """
    if not isinstance(text, str):
        return ""
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


@dataclass(frozen=True)
class WordOption:
    """Server-side mission data; only id and word go to the artist."""

    id: int | str
    word: str
    accepted_answers: tuple[str, ...]
    translation_ru: str = field(default="", repr=False)

    def public(self):
        return {"id": self.id, "word": self.word}

    def artist_option(self):
        """For the artist's private option event and resume ACK only."""
        translation = self.translation_ru.strip() if isinstance(self.translation_ru, str) else ""
        return {**self.public(), "translationRu": translation or None}


def hint_text(option, index):
    """One of three progressive hints; never expose teacher notes."""
    # Count displayed alphabetic characters, not separators or combining accents.
    letters = [c for c in unicodedata.normalize("NFC", option.word) if c.isalpha()]
    if index == 0:
        return f"Букв в слове: {len(letters)}."
    if index == 2 and option.translation_ru:
        return f"Перевод: {option.translation_ru}."
    if not letters:
        return "В записи нет букв."
    if index == 1:
        return f"Первая буква: «{letters[0].upper()}»."
    return f"Последняя буква: «{letters[-1].upper()}»."


@dataclass
class Player:
    name: str
    sid: str
    is_host: bool = False
    id: str = field(default_factory=lambda: uuid4().hex)
    score: int = 0
    resume_token: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)

    def public(self):
        return {"id": self.id, "name": self.name, "score": self.score}


@dataclass
class Room:
    code: str
    topic: str
    players: dict[str, Player] = field(default_factory=dict)
    max_players: int = MAX_PLAYERS
    status: str = "lobby"
    round: int = 0
    artist_id: str | None = None
    round_id: str | None = None
    artist_queue: list[str] = field(default_factory=list)
    options: list[WordOption] = field(default_factory=list)
    chosen: WordOption | None = None
    guessed: set[str] = field(default_factory=set)
    phase: str | None = None
    phase_deadline: float | None = None
    guess_started_at: float | None = None
    hints: dict[str, int] = field(default_factory=dict)
    match_results: dict[str, list[dict]] = field(default_factory=dict)
    match_id: str = field(default_factory=lambda: uuid4().hex)
    finished: bool = False
    canvas: object | None = field(default=None, repr=False)

    @property
    def host_id(self):
        return next(p.id for p in self.players.values() if p.is_host)

    def public(self):
        state = {
            "code": self.code,
            "hostId": self.host_id,
            "topic": self.topic,
            "maxPlayers": self.max_players,
            "status": self.status,
            "players": [p.public() for p in self.players.values()],
        }
        if self.status == "playing":
            state["round"] = self.round
            state["roundId"] = self.round_id
            state["artistId"] = self.artist_id
            state["phase"] = self.phase
            state["endsAt"] = (
                int(self.phase_deadline * 1000)
                if self.phase_deadline is not None
                else None
            )
        return state


@dataclass(frozen=True)
class Membership:
    player_id: str
    state: dict
    added: bool = True


@dataclass(frozen=True)
class StartResult:
    code: str
    state: dict
    round_started: dict
    word_options: dict | None = None
    artist_sid: str | None = None
    chosen_word: dict | None = None
    timer: dict | None = None


@dataclass(frozen=True)
class Departure:
    code: str
    state: dict | None
    # At most one of these transitions is produced by a single departure.
    # The round is finished once even when the artist was also the host.
    round_ended: dict | None = None
    round_started: dict | None = None
    game_over: dict | None = None
    host_transferred: bool = False
    word_options: dict | None = None
    artist_sid: str | None = None
    timer: dict | None = None


@dataclass(frozen=True)
class GuessResult:
    code: str
    result: dict
    state: dict | None = None
    round_ended: dict | None = None
    round_started: dict | None = None
    game_over: dict | None = None
    word_options: dict | None = None
    artist_sid: str | None = None
    guess_made: dict | None = None
    timer: dict | None = None


@dataclass(frozen=True)
class ChooseResult:
    code: str
    state: dict
    chosen_word: dict
    artist_sid: str
    timer: dict | None = None


@dataclass(frozen=True)
class HintResult:
    code: str
    hint: dict


class RoomStore:
    """Replaceable membership store. Results are detached public snapshots."""

    def __init__(self, draw_options=None, clock=None):
        self._lock = RLock()
        self._rooms: dict[str, Room] = {}
        self._by_sid: dict[str, str] = {}
        # Server callback returning missions for a room/topic. Optional so
        # membership tests can run without the vocabulary module.
        self._draw_options = draw_options
        self._now = clock or time.time

    def server_now_ms(self):
        """Use the same clock for display metadata and authoritative deadlines."""
        return int(self._now() * 1000)

    def _require_open_phase(self, room):
        # The scheduled transition can still be queued on the dispatch lock.
        now = self._now()
        if room.phase_deadline is not None and now >= room.phase_deadline:
            raise RoomError("PHASE_EXPIRED")
        return now

    def _new_code(self):
        # Random starting point, then bounded probing even under collisions.
        alphabet = string.ascii_uppercase
        space = len(alphabet) ** 4
        start = secrets.randbelow(space)
        for offset in range(space):
            n = (start + offset) % space
            letters = []
            for _ in range(4):
                n, digit = divmod(n, len(alphabet))
                letters.append(alphabet[digit])
            code = "".join(reversed(letters))
            if code not in self._rooms:
                return code
        raise RoomError("NO_ROOM_CODES")

    def _add(self, room, sid, name):
        player = Player(name=name, sid=sid, is_host=not room.players)
        room.players[sid] = player
        room.match_results.setdefault(player.id, [])
        self._by_sid[sid] = room.code
        return Membership(player.id, room.public())

    def create(self, sid, name, topic):
        """The caller must validate topic against the active catalog."""
        name = clean_name(name)
        with self._lock:
            if sid in self._by_sid:
                raise RoomError("ALREADY_IN_ROOM")
            code = self._new_code()
            room = Room(code=code, topic=topic)
            self._rooms[code] = room
            return self._add(room, sid, name)

    def join(self, sid, name, code):
        name = clean_name(name)
        code = clean_code(code)
        with self._lock:
            current = self._by_sid.get(sid)
            if current is not None and current != code:
                raise RoomError("ALREADY_IN_ROOM")
            room = self._rooms.get(code)
            if room is None:
                raise RoomError("ROOM_NOT_FOUND")
            if current == code:
                return Membership(room.players[sid].id, room.public(), False)
            if room.status != "lobby":
                raise RoomError("GAME_ALREADY_STARTED")
            if len(room.players) >= room.max_players:
                raise RoomError("ROOM_FULL")
            return self._add(room, sid, name)

    def membership(self, sid):
        with self._lock:
            room = self._rooms.get(self._by_sid.get(sid))
            return (room, room.players[sid]) if room and sid in room.players else (None, None)

    def resume_candidate(self, sid, code, token):
        """Locate the private capability, never accept public player IDs for resume."""
        with self._lock:
            try:
                code = clean_code(code)
            except RoomError:
                raise RoomError("INVALID_RESUME") from None
            if (not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token)):
                raise RoomError("INVALID_RESUME")
            room = self._rooms.get(code)
            if room is None:
                raise RoomError("INVALID_RESUME")
            player = next((p for p in room.players.values()
                           if secrets.compare_digest(p.resume_token, token)), None)
            if player is None or (sid in self._by_sid and sid != player.sid):
                raise RoomError("INVALID_RESUME")
            return room, player

    def rebind(self, sid, room, player):
        """Called inside dispatch lock after deadline/portal and transport checks."""
        with self._lock:
            old_sid = player.sid
            if old_sid != sid:
                # Preserve insertion order: host succession and round artist order.
                room.players = {sid if key == old_sid else key: p
                                for key, p in room.players.items()}
                self._by_sid.pop(old_sid)
                self._by_sid[sid] = room.code
                player.sid = sid

    def resume_snapshot(self, room, player):
        """Private ACK only; public room_state never reveals these details."""
        with self._lock:
            state = room.public()
            if state.get("endsAt") is not None:
                state["serverNow"] = self.server_now_ms()
            is_artist = room.artist_id == player.id
            options = self._options(room)[0] if is_artist else None
            chosen = self._chosen_payload(room) if is_artist and room.chosen else None
            hints = []
            if room.chosen:
                for index in range(room.hints.get(player.id, 0)):
                    hints.append({"code": room.code, "round": room.round,
                                  "roundId": room.round_id, "index": index + 1,
                                  "text": hint_text(room.chosen, index),
                                  "remaining": HINT_LIMIT - index - 1})
            return {"ok": True, "playerId": player.id, "resumeToken": player.resume_token,
                    "room": state, "wordOptions": options, "chosenWord": chosen,
                    "hints": hints, "guessed": player.id in room.guessed}

    def start(self, sid):
        """Start a match from the lobby; only the room host is allowed to."""
        with self._lock:
            code = self._by_sid.get(sid)
            if code is None:
                raise RoomError("NOT_IN_ROOM")
            room = self._rooms[code]
            if room.status != "lobby":
                raise RoomError("GAME_ALREADY_STARTED")
            if not room.players[sid].is_host:
                raise RoomError("NOT_HOST")
            if len(room.players) < MIN_PLAYERS:
                raise RoomError("TOO_FEW_PLAYERS")
            return self._start_match(room)

    def rematch(self, sid):
        """Start a fresh match from the results/lobby and zero every score."""
        return self.start(sid)

    def _start_match(self, room):
        for player in room.players.values():
            player.score = 0
        room.match_results.clear()
        for player in room.players.values():
            room.match_results[player.id] = []
        room.match_id = uuid4().hex
        room.finished = False
        room.status = "playing"
        room.round = 0
        # The queue holds public player IDs, never connection SIDs.
        room.artist_queue = [p.id for p in room.players.values()]
        started = self._begin_round(room)
        options, artist_sid = self._options(room)
        return StartResult(
            room.code,
            room.public(),
            started,
            options,
            artist_sid,
            timer=self._timer(room),
        )

    @staticmethod
    def _artist(room):
        return next(p for p in room.players.values() if p.id == room.artist_id)

    def _timer(self, room):
        if (
            room.status != "playing"
            or room.round_id is None
            or room.phase not in ("choosing", "guessing")
            or room.phase_deadline is None
        ):
            return None
        return {
            "kind": "choice" if room.phase == "choosing" else "round",
            "roundId": room.round_id,
            "delay": max(0.0, room.phase_deadline - self._now()),
        }

    def _options(self, room):
        """Artist-only options; never put them in a room-wide snapshot."""
        artist = next(
            (p for p in room.players.values() if p.id == room.artist_id), None
        )
        if artist is None or not room.options:
            return None, None
        payload = {
            "code": room.code,
            "round": room.round,
            "roundId": room.round_id,
            "options": [option.artist_option() for option in room.options],
            "chosenId": room.chosen.id if room.chosen else None,
        }
        return payload, artist.sid

    def _chosen_payload(self, room, auto=False):
        payload = {
            "code": room.code,
            "round": room.round,
            "roundId": room.round_id,
            "optionId": room.chosen.id,
            "word": room.chosen.word,
        }
        if auto:
            payload["auto"] = True
        return payload

    def _set_chosen(self, room, option, now):
        room.chosen = option
        room.phase = "guessing"
        room.guess_started_at = now
        room.phase_deadline = room.guess_started_at + ROUND_SECONDS

    def _begin_round(self, room):
        room.round += 1
        room.round_id = uuid4().hex
        room.canvas = None
        room.artist_id = room.artist_queue.pop(0)
        room.guessed.clear()
        room.hints.clear()
        room.options = []
        room.chosen = None
        room.guess_started_at = None
        # No vocabulary callback is used by membership-only tests.
        room.phase = "guessing"
        room.phase_deadline = self._now() + ROUND_SECONDS
        if self._draw_options is not None:
            try:
                offered = list(self._draw_options(room.code, room.topic))
            except (KeyError, ValueError):
                offered = []
            room.options = [
                WordOption(
                    item.id,
                    item.word,
                    tuple(item.accepted_answers),
                    getattr(item, "translation_ru", ""),
                )
                for item in offered
            ]
            if room.options:
                room.phase = "choosing"
                room.phase_deadline = self._now() + CHOICE_SECONDS
        return {
            "code": room.code,
            "round": room.round,
            "roundId": room.round_id,
            "artistId": room.artist_id,
            "phase": room.phase,
            "endsAt": int(room.phase_deadline * 1000),
        }

    def choose_word(self, sid, data):
        data = data if isinstance(data, dict) else {}
        with self._lock:
            code = self._by_sid.get(sid)
            if code is None:
                raise RoomError("NOT_IN_ROOM")
            room = self._rooms[code]
            if room.status != "playing":
                raise RoomError("NO_ACTIVE_ROUND")
            provided = data.get("roundId")
            if provided is not None and provided != room.round_id:
                raise RoomError("STALE_ROUND")
            if room.players[sid].id != room.artist_id:
                raise RoomError("NOT_ARTIST")
            if room.phase != "choosing" or room.chosen is not None:
                raise RoomError("WORD_ALREADY_CHOSEN")
            now = self._require_open_phase(room)
            option_id = data.get("optionId", data.get("option"))
            option = next(
                (
                    item
                    for item in room.options
                    if item.id == option_id or str(item.id) == str(option_id)
                ),
                None,
            )
            if option is None:
                raise RoomError("INVALID_OPTION")
            self._set_chosen(room, option, now)
            artist = self._artist(room)
            return ChooseResult(
                room.code,
                room.public(),
                self._chosen_payload(room),
                artist.sid,
                self._timer(room),
            )

    def expire_choice(self, code, round_id):
        """Pick the first option when the artist's 15 seconds run out."""
        with self._lock:
            room = self._rooms.get(code)
            if (
                room is None
                or room.status != "playing"
                or room.round_id != round_id
                or room.phase != "choosing"
            ):
                return None
            option = room.chosen or (room.options[0] if room.options else None)
            if option is None:
                return None
            self._set_chosen(room, option, self._now())
            artist = self._artist(room)
            return ChooseResult(
                room.code,
                room.public(),
                self._chosen_payload(room, auto=True),
                artist.sid,
                self._timer(room),
            )

    def expire_round(self, code, round_id):
        """End the guessing phase after 90 seconds and advance once."""
        with self._lock:
            room = self._rooms.get(code)
            if (
                room is None
                or room.status != "playing"
                or room.round_id != round_id
                or room.phase != "guessing"
            ):
                return None
            ended, started, over = self._advance_after_round(room, "timeout")
            options = artist_sid = None
            if started is not None:
                options, artist_sid = self._options(room)
            return Departure(
                room.code,
                room.public(),
                round_ended=ended,
                round_started=started,
                game_over=over,
                word_options=options,
                artist_sid=artist_sid,
                timer=self._timer(room),
            )

    def _where(self, sid, data):
        """Resolve membership, active round and optional roundId."""
        data = data if isinstance(data, dict) else {}
        code = self._by_sid.get(sid)
        if code is None:
            raise RoomError("NOT_IN_ROOM")
        room = self._rooms[code]
        if room.status != "playing":
            raise RoomError("NO_ACTIVE_ROUND")
        provided = data.get("roundId")
        if provided is not None and provided != room.round_id:
            raise RoomError("STALE_ROUND")
        return room, room.players[sid], data

    def _finish_round(self, room, reason):
        answers = ()
        if room.chosen is not None:
            answers = tuple(dict.fromkeys(
                [room.chosen.word, *room.chosen.accepted_answers]
            ))
        ended = {
            "code": room.code,
            "round": room.round,
            "roundId": room.round_id,
            "artistId": room.artist_id,
            "reason": reason,
            # The answer is revealed only now, after the round is over.
            "word": room.chosen.word if room.chosen else None,
            "answers": list(answers),
        }
        self._clear_round(room)
        return ended

    def _clear_round(self, room):
        room.artist_id = None
        room.round_id = None
        room.canvas = None
        room.phase = None
        room.phase_deadline = None
        room.guess_started_at = None
        room.chosen = None
        room.options = []
        room.guessed.clear()
        room.hints.clear()

    def _finish_match(self, room):
        players = [p.public() for p in room.players.values()]
        best = max((p.score for p in room.players.values()), default=0)
        over = {
            "code": room.code,
            "matchId": room.match_id,
            "players": players,
            # Equal top scores mean several winners (a draw).
            "winners": [p for p in players if p["score"] == best],
        }
        self._reset_to_lobby(room)
        room.finished = True
        return over

    def _reset_to_lobby(self, room):
        room.status = "lobby"
        room.round = 0
        room.finished = False
        room.artist_queue.clear()
        self._clear_round(room)

    def _advance_after_round(self, room, reason):
        """Settle a finished round once and decide what comes next."""
        ended = self._finish_round(room, reason)
        if len(room.players) < MIN_PLAYERS:
            self._reset_to_lobby(room)
            return ended, None, None
        if room.artist_queue:
            return ended, self._begin_round(room), None
        return ended, None, self._finish_match(room)

    @staticmethod
    def _all_guessed(room):
        return all(
            p.id in room.guessed
            for p in room.players.values()
            if p.id != room.artist_id
        )

    def leave(self, sid):
        """Remove a member and settle host/round/match state in one snapshot.

        Membership removal, host transfer and the round transition are one
        locked operation: leaving an artist who is also the host advances the
        round exactly once and never emits two competing transitions.
        """
        with self._lock:
            code = self._by_sid.pop(sid, None)
            if code is None:
                return None
            room = self._rooms[code]
            departed = room.players.pop(sid)
            if not room.players:
                del self._rooms[code]
                return Departure(code, None)
            host_transferred = False
            if departed.is_host:
                next(iter(room.players.values())).is_host = True
                host_transferred = True

            ended = started = over = None
            options = artist_sid = None
            if room.status == "playing":
                # Prune first: finishing this round may immediately pop the next artist.
                if departed.id in room.artist_queue:
                    room.artist_queue.remove(departed.id)
                if room.artist_id == departed.id:
                    ended, started, over = self._advance_after_round(
                        room, "artist_left"
                    )
                elif len(room.players) < MIN_PLAYERS:
                    ended, started, over = self._advance_after_round(
                        room, "not_enough_players"
                    )
                elif room.phase == "guessing" and self._all_guessed(room):
                    ended, started, over = self._advance_after_round(
                        room, "all_guessed"
                    )
                if started is not None:
                    options, artist_sid = self._options(room)

            return Departure(
                code,
                room.public(),
                round_ended=ended,
                round_started=started,
                game_over=over,
                host_transferred=host_transferred,
                word_options=options,
                artist_sid=artist_sid,
                timer=self._timer(room),
            )

    def guess(self, sid, data):
        """Validate one answer and award at most one point to guesser+artist."""
        with self._lock:
            room, player, data = self._where(sid, data)
            if room.phase != "guessing" or room.chosen is None:
                raise RoomError("NO_WORD")
            now = self._require_open_phase(room)

            result = {"ok": True, "correct": False, "points": 0}
            if player.id == room.artist_id:
                result["reason"] = "artist"
                return GuessResult(room.code, result)
            if player.id in room.guessed:
                result["reason"] = "already_guessed"
                return GuessResult(room.code, result)

            expected = {
                normalize_answer(value)
                for value in (room.chosen.word, *room.chosen.accepted_answers)
            }
            raw_answer = data.get("answer", data.get("text"))
            given = normalize_answer(raw_answer)
            if not given or given not in expected:
                result["reason"] = "wrong"
                text = raw_answer.strip() if isinstance(raw_answer, str) else ""
                guess_made = {
                    "code": room.code,
                    "roundId": room.round_id,
                    "playerId": player.id,
                    "name": player.name,
                    "correct": False,
                    "text": text[:80],
                }
                return GuessResult(
                    room.code, result, guess_made=guess_made
                )

            player.score += 1
            self._artist(room).score += 1
            room.guessed.add(player.id)
            result.update({"correct": True, "points": 1})

            hints_used = room.hints.get(player.id, 0)
            portal_points = 3 if hints_used == 0 else (1 if hints_used >= 3 else 2)
            started_at = room.guess_started_at
            elapsed = (
                max(0, int(now - started_at))
                if started_at is not None
                else 0
            )
            room.match_results.setdefault(player.id, []).append({
                "round": room.round,
                "roundId": room.round_id,
                "missionId": room.chosen.id,
                "points": portal_points,
                "deltaTime": elapsed,
                "hintsUsed": hints_used,
            })
            guess_made = {
                "code": room.code,
                "roundId": room.round_id,
                "playerId": player.id,
                "name": player.name,
                "correct": True,
                "text": None,
            }

            ended = started = over = None
            options = artist_sid = None
            if self._all_guessed(room):
                ended, started, over = self._advance_after_round(
                    room, "all_guessed"
                )
                if started is not None:
                    options, artist_sid = self._options(room)
            return GuessResult(
                room.code,
                result,
                room.public(),
                round_ended=ended,
                round_started=started,
                game_over=over,
                word_options=options,
                artist_sid=artist_sid,
                guess_made=guess_made,
                timer=self._timer(room),
            )

    def request_hint(self, sid, data):
        with self._lock:
            room, player, data = self._where(sid, data)
            if room.phase != "guessing" or room.chosen is None:
                raise RoomError("NO_WORD")
            self._require_open_phase(room)
            if player.id == room.artist_id:
                raise RoomError("NOT_GUESSER")
            if player.id in room.guessed:
                raise RoomError("ALREADY_GUESSED")
            used = room.hints.get(player.id, 0)
            if used >= HINT_LIMIT:
                raise RoomError("HINT_LIMIT")
            text = hint_text(room.chosen, used)
            used += 1
            room.hints[player.id] = used
            return HintResult(room.code, {
                "code": room.code,
                "round": room.round,
                "roundId": room.round_id,
                "index": used,
                "text": text,
                "remaining": HINT_LIMIT - used,
            })

    def match_records(self, code):
        """Private match results for C5; includes connection SIDs for routing."""
        code = clean_code(code)
        with self._lock:
            room = self._rooms.get(code)
            if room is None:
                return None
            return {
                "code": room.code,
                "matchId": room.match_id,
                "finished": room.finished,
                "players": [
                    {
                        "id": player.id,
                        "sid": player.sid,
                        "name": player.name,
                        "results": [
                            dict(item)
                            for item in room.match_results.get(player.id, [])
                        ],
                    }
                    for player in room.players.values()
                ],
            }

    def player_location(self, sid):
        """Resolve the current room/player for a Socket.IO connection."""
        with self._lock:
            code = self._by_sid.get(sid)
            if code is None:
                return None
            room = self._rooms.get(code)
            if room is None:
                return None
            player = room.players.get(sid)
            if player is None:
                return None
            return {"code": room.code, "id": player.id, "name": player.name}
