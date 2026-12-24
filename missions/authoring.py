"""Teacher writes and metadata-only portal exports on the existing SQLite store."""

import json
import unicodedata
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError

from .models import Category, Mission


# Two inconsistent spellings in the portal's requirements document.
PROFILES = {
    "edit": ("idMission", "NameMission", "DescriptionMission"),
    "catalog": ("missionId", "nameMission", "descriptionMission"),
}


class InvalidMission(ValueError):
    pass


class MissionConflict(ValueError):
    pass


def _text(value, label, limit):
    value = unicodedata.normalize("NFC", value.strip()) if isinstance(value, str) else ""
    if not value or len(value) > limit or not value.isprintable():
        raise InvalidMission(f"{label}: введите от 1 до {limit} печатных символов.")
    return " ".join(value.split())


def create_mission(store, fields):
    """Commit a single new row; SQLite assigns the global ID, never the form."""
    title = _text(fields.get("title"), "Название", 160)
    topic = _text(fields.get("topic"), "Тема", 64)
    word = _text(fields.get("word"), "Осетинское слово", 80)
    translation = _text(fields.get("translation"), "Перевод", 160)
    description = _text(fields.get("description"), "Описание", 1000)
    extra = fields.get("answers", "").splitlines()
    if len(extra) > 12:
        raise InvalidMission("Добавьте не более 12 дополнительных вариантов ответа.")
    answers = [word]
    known = {word.casefold()}
    for value in extra:
        if value.strip():
            value = _text(value, "Вариант ответа", 80)
            if value.casefold() not in known:
                answers.append(value)
                known.add(value.casefold())
    with store.transaction() as conn:
        if not conn.scalar(select(Category.id).where(Category.id == topic)):
            raise InvalidMission("Выберите существующую тему.")
        try:
            result = conn.execute(insert(Mission).values(
                seed_key=None, title=title, category_id=topic, word=word,
                teacher_description=description, translation_ru=translation,
                accepted_answers=answers, source_url="",
            ))
        except IntegrityError as exc:
            raise MissionConflict("Это название или слово в выбранной теме уже занято.") from exc
        return result.inserted_primary_key[0]


def catalog_bytes(store, profile="edit"):
    id_key, name_key, desc_key = PROFILES[profile]
    with store.transaction() as conn:
        rows = conn.execute(select(Mission.id, Mission.title, Mission.teacher_description)
                            .order_by(Mission.id))
        data = [{id_key: mid, name_key: name, desc_key: desc} for mid, name, desc in rows]
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def export_file(store, destination, profile="edit"):
    """Atomic standalone snapshot for a portal importer; no partially written file."""
    destination = Path(destination)
    # Only export JSON. A symlink or an oddly named SQLite database must not
    # turn a CLI typo into replacing the live database, journal or WAL files.
    database = store.engine.url.database
    if database and database != ":memory:":
        db = Path(database).resolve()
        protected = [Path(str(db) + suffix).resolve() for suffix in ("", "-journal", "-wal", "-shm")]
        if destination.resolve() in protected:
            raise ValueError("Нельзя записывать экспорт поверх базы SQLite или её журнала.")
    if destination.suffix.lower() != ".json":
        raise ValueError("Для экспорта укажите файл с расширением .json.")
    data = catalog_bytes(store, profile)
    temporary = None
    try:
        with NamedTemporaryFile(dir=destination.parent, prefix=".missions-", delete=False) as out:
            temporary = Path(out.name)
            out.write(data)
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
