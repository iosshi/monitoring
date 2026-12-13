import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from src.extraction.schemas import CompetitorOffer
from src.storage.sqlite import SNAPSHOTS_PER_URL, get_latest_snapshot, init_db, save_snapshot


class RetentionTests(unittest.TestCase):
    def test_old_schema_gains_index_and_retains_latest_per_url(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "legacy.db"
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("""
                    CREATE TABLE snapshots (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, source_url TEXT NOT NULL,
                        snapshot_json TEXT NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
            quiet = CompetitorOffer(source_url="https://example.test/quiet", price=300)
            save_snapshot(quiet, db_path=db_path)
            init_db(db_path=db_path)
            pruned = 0
            for price in range(SNAPSHOTS_PER_URL + 2):
                active = CompetitorOffer(source_url="https://example.test/active", price=price)
                write = save_snapshot(active, db_path=db_path)
                pruned += write["rows_pruned"]
            self.assertEqual(pruned, 2)
            self.assertEqual(write["rows_after"], SNAPSHOTS_PER_URL)
            self.assertEqual(get_latest_snapshot(str(quiet.source_url), db_path=db_path), quiet)
            self.assertEqual(get_latest_snapshot(str(active.source_url), db_path=db_path), active)
            with closing(sqlite3.connect(db_path)) as db:
                plan = db.execute("""
                    EXPLAIN QUERY PLAN SELECT snapshot_json FROM snapshots
                    WHERE source_url = ? ORDER BY id DESC LIMIT 1
                """, (str(active.source_url),)).fetchall()
            self.assertIn("snapshots_url_latest", str(plan))
