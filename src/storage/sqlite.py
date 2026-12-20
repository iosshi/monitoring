import sqlite3
from contextlib import closing
from pathlib import Path
from pydantic import HttpUrl

from src.extraction.schemas import CompetitorOffer


DB_PATH = "data/monitoring.db"
SNAPSHOTS_PER_URL = 90


def init_db(*, db_path: str | Path | None = None) -> None:
    path = Path(db_path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_url TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS snapshots_url_latest
            ON snapshots(source_url, id DESC)
        """)


def save_snapshot(snapshot: CompetitorOffer, *, db_path: str | Path | None = None) -> dict:
    """Commit the new row and prune older confirmed observations atomically."""
    url = str(snapshot.source_url)
    with closing(sqlite3.connect(db_path or DB_PATH)) as connection, connection:
        connection.execute(
            "INSERT INTO snapshots (source_url, snapshot_json) VALUES (?, ?)",
            (url, snapshot.model_dump_json()),
        )
        deleted = connection.execute("""
            DELETE FROM snapshots WHERE source_url = ? AND id <= (
                SELECT id FROM snapshots WHERE source_url = ?
                ORDER BY id DESC LIMIT 1 OFFSET ?
            )
        """, (url, url, SNAPSHOTS_PER_URL)).rowcount
        rows_after = connection.execute(
            "SELECT count(*) FROM snapshots WHERE source_url = ?", (url,)
        ).fetchone()[0]
    return {"rows_after": rows_after, "rows_pruned": deleted,
            "retention_limit": SNAPSHOTS_PER_URL}


def get_latest_snapshot(source_url: str, *, db_path: str | Path | None = None) -> CompetitorOffer | None:
    # The writer stores str(CompetitorOffer.source_url), already parsed as HttpUrl.
    key = str(HttpUrl(source_url))
    with closing(sqlite3.connect(db_path or DB_PATH)) as connection:
        row = connection.execute("""
            SELECT snapshot_json FROM snapshots
            WHERE source_url = ? ORDER BY id DESC LIMIT 1
        """, (key,)).fetchone()
    return CompetitorOffer.model_validate_json(row[0]) if row else None
