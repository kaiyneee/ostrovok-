import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from app.storage import PostgreSQLSessionStore, SQLiteSessionStore


class StoreContract:
    def test_session_upsert_and_metrics(self):
        sid = uuid4().hex
        self.assertIsNone(self.store.load(sid))
        self.store.save(sid, {"value": "Первое состояние", "bookings": []})
        self.store.save(sid, {"value": "Сохранённая поездка", "bookings": [{"total_rub": 100}]})
        self.assertEqual(self.store.load(sid)["value"], "Сохранённая поездка")
        self.store.record(sid, "chat", 120, 2, True)
        self.store.record(sid, "recommendation", 0, 0, True)
        self.store.record(sid, "purchase", 0, 0, True)
        self.store.record(sid, "chat", 80, 0, False)
        metrics = self.store.metrics(sid)
        self.assertEqual(metrics["messages"], 2)
        self.assertEqual(metrics["tool_calls"], 2)
        self.assertEqual(metrics["average_response_ms"], 100)
        self.assertEqual(metrics["failed_turns"], 1)
        self.assertEqual(metrics["first_recommendation_ms"], 120)
        self.assertEqual(metrics["demo_purchases"], 1)
        self.assertEqual(self.store.metrics(uuid4().hex)["messages"], 0)


class SQLiteStoreTests(StoreContract, unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteSessionStore(str(Path(self.temp.name) / "test.sqlite3"))

    def tearDown(self):
        self.temp.cleanup()


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "PostgreSQL integration runs in CI with TEST_DATABASE_URL")
class PostgreSQLStoreTests(StoreContract, unittest.TestCase):
    def setUp(self):
        self.store = PostgreSQLSessionStore(os.environ["TEST_DATABASE_URL"])
