"""SQLite vocabulary and private, per-room decks."""

import json
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import files
from random import SystemRandom
from threading import RLock

from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateIndex, CreateTable

from .models import Base, Category, Mission


@dataclass(frozen=True)
class MissionInfo:
    """Detached server-side record; never serialize this object to a room."""

    id: int
    title: str
    teacher_description: str
    category_id: str
    word: str
    translation_ru: str
    accepted_answers: tuple[str, ...]
    source_url: str

    @classmethod
    def from_row(cls, row: Mission) -> "MissionInfo":
        return cls(
            row.id, row.title, row.teacher_description, row.category_id,
            row.word, row.translation_ru, tuple(row.accepted_answers),
            row.source_url,
        )


def _enable_foreign_keys(connection, _record):
    cursor = connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


class MissionStore:
    def __init__(self, sqlite_url: str | URL):
        url = make_url(sqlite_url)
        if url.get_backend_name() != "sqlite":
            raise ValueError("MissionStore requires a SQLite URL")
        # An in-memory SQLite database normally belongs to one connection.
        # The lock also guards the shared connection in this testing mode.
        options = {"connect_args": {"check_same_thread": False}}
        if url.database in (None, "", ":memory:"):
            options["poolclass"] = StaticPool
        self.engine = create_engine(url, **options)
        event.listen(self.engine, "connect", _enable_foreign_keys)
        self._lock = RLock()
        self._used: dict[tuple[str, str], set[int]] = {}
        self._random = SystemRandom()

    def initialize(self):
        """Create missing tables/seed rows without overwriting edits."""
        resource = files(__package__).joinpath("seed.json")
        seed = json.loads(resource.read_text(encoding="utf-8"))
        with self._lock, self.engine.begin() as connection:
            # The game and editor can bootstrap the same empty SQLite file together.
            # A separate existence check followed by CREATE races across processes.
            for table in Base.metadata.sorted_tables:
                connection.execute(CreateTable(table, if_not_exists=True))
                for index in table.indexes:
                    connection.execute(CreateIndex(index, if_not_exists=True))
            connection.execute(
                insert(Category).on_conflict_do_nothing(index_elements=["id"]),
                seed["categories"],
            )
            connection.execute(
                insert(Mission).on_conflict_do_nothing(
                    index_elements=["seed_key"]
                ),
                seed["missions"],
            )

    @contextmanager
    def transaction(self):
        """Share the database connection safely, including in-memory test mode."""
        with self._lock, self.engine.begin() as conn:
            yield conn

    def list_topics(self) -> list[dict[str, str]]:
        with self._lock, Session(self.engine) as session:
            rows = session.execute(
                select(Category.id, Category.name).order_by(Category.id)
            )
            return [{"id": id_, "name": name} for id_, name in rows]

    def get_topic(self, topic_id: str) -> dict[str, str] | None:
        with self._lock, Session(self.engine) as session:
            row = session.get(Category, topic_id)
            return {"id": row.id, "name": row.name} if row else None

    def get_mission(self, mission_id: int) -> MissionInfo | None:
        with self._lock, Session(self.engine) as session:
            row = session.get(Mission, mission_id)
            return MissionInfo.from_row(row) if row else None

    def draw(
        self, room_code: str, topic_id: str, count: int = 3
    ) -> list[MissionInfo]:
        """Offer distinct missions; exhaust each room/topic cycle first.

        For small categories, return at most their size. Unknown categories
        raise KeyError; empty categories return an empty list.
        """
        if not isinstance(room_code, str) or not room_code.strip():
            raise ValueError("A room code is required")
        if type(count) is not int or count < 1:
            raise ValueError("count must be a positive integer")
        with self._lock, Session(self.engine) as session:
            if session.get(Category, topic_id) is None:
                raise KeyError(topic_id)
            ids = set(session.scalars(
                select(Mission.id).where(Mission.category_id == topic_id)
            ))
            if not ids:
                return []
            key = (room_code.strip().upper(), topic_id)
            # Work on a copy; a failed read must not consume words.
            used = ids.intersection(self._used.get(key, ()))
            chosen: list[int] = []
            target = min(count, len(ids))
            while len(chosen) < target:
                if used == ids:
                    used.clear()
                eligible = sorted(ids.difference(used, chosen))
                picks = self._random.sample(
                    eligible, min(target - len(chosen), len(eligible))
                )
                chosen.extend(picks)
                used.update(picks)
            query = select(Mission).where(Mission.id.in_(chosen))
            rows = session.scalars(query)
            by_id = {row.id: MissionInfo.from_row(row) for row in rows}
            result = [by_id[id_] for id_ in chosen]
            self._used[key] = used
            return result

    def release_room(self, room_code: str) -> None:
        """Drop every deck when the last participant leaves this room."""
        code = room_code.strip().upper()
        with self._lock:
            for key in [key for key in self._used if key[0] == code]:
                del self._used[key]

    def close(self) -> None:
        with self._lock:
            self._used.clear()
            self.engine.dispose()
