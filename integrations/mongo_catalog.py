"""Build the Mongo catalogue using the original SQLite importer as an offline compiler."""
import sqlite3
from collections import Counter
from contextlib import closing

from pymongo import ReplaceOne

import db
from academics import roadmap
from utils import normalize


def _publish_collection(collection, rows, session):
    collection.delete_many({"_id": {"$nin": [row["_id"] for row in rows]}}, session=session)
    if rows:
        collection.bulk_write(
            [ReplaceOne({"_id": row["_id"]}, row, upsert=True) for row in rows],
            session=session,
        )


def seed(csv_path, ued_csv):
    # Invoked by the seed CLI, never by a Mongo web or worker request.
    database = db.mongo()
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        db._init_sqlite(conn)
        db._populate_sqlite(conn, csv_path, ued_csv)
        courses = [dict(r) for r in conn.execute("SELECT * FROM hoc_phan ORDER BY rowid")]
        subjects = [dict(r) for r in conn.execute("SELECT * FROM danh_muc_mon ORDER BY rowid")]
        programs = roadmap._sqlite_programs(conn)
        stats = db._sqlite_stats(conn)

    occurrences = Counter()
    for ordinal, course in enumerate(courses):
        fields = ("ma_hp", "nganh", "ten_mon")
        key = tuple(course[field] for field in fields)
        # SQLite permits repeated keys when the course code is NULL.
        course["_id"] = {**dict(zip(fields, key)), "occurrence": occurrences[key]}
        occurrences[key] += 1
        course["ordinal"] = ordinal
        course["norm"] = normalize(course["ten_mon"])

    for ordinal, subject in enumerate(subjects):
        subject["_id"] = subject["ten_mon"]
        subject["ordinal"] = ordinal
        subject["norm"] = normalize(subject["ten_mon"])

    for program in programs:
        program["_id"] = program["nganh"]

    database.courses.create_index([("ma_hp", 1), ("ordinal", 1)])
    database.courses.create_index([("nganh", 1), ("ten_mon", 1), ("ma_hp", 1), ("ordinal", 1)])
    database.courses.create_index("norm")
    database.subjects.create_index("ten_mon", unique=True)
    database.subjects.create_index("norm")
    database.programs.create_index("nganh", unique=True)
    database.programs.create_index([("khoa", 1), ("nganh", 1)])
    database.calendar_feed.create_index("token", unique=True)
    database.ocr_jobs.create_index("expires", expireAfterSeconds=0)

    def publish(session):
        for collection, rows in ((database.courses, courses), (database.subjects, subjects),
                                 (database.programs, programs)):
            _publish_collection(collection, rows, session)
        database.catalog_meta.replace_one({"_id": "stats"}, stats, upsert=True, session=session)

    with database.client.start_session() as session:
        session.with_transaction(publish)
    return len(subjects)


def import_calendars(source):
    """Run on a quiescent SQLite backup before opening Mongo to traffic."""
    from pathlib import Path
    import json
    database = db.mongo()
    with closing(sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "calendar_feed" in tables:
            for row in conn.execute("SELECT * FROM calendar_feed"):
                database.calendar_feed.update_one({"token": row["token"]}, {"$setOnInsert": {
                    "schedule": json.loads(row["schedule_json"]), "revoked": bool(row["revoked"]),
                    "created_at": row["created_at"]}}, upsert=True)
        if "google_calendar" in tables:
            for row in conn.execute("SELECT * FROM google_calendar"):
                database.google_calendar.update_one({"_id": row["session_id"]},
                    {"$setOnInsert": dict(row)}, upsert=True)
