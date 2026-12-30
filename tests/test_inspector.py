"""Fictional, isolated fixtures for the local analysis surface."""

import datetime
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import activity
import cleanup
import digest
import history
import inspector
import tracker

KEY = "C:demo"
GB = history.GB


class Insights(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = history.History(self.root)
        self.keys = {"C": KEY}
        self.drive = [self.root.drive[:1]]

    def test_daily_boundaries(self):
        now = int(datetime.datetime(2026, 2, 5, 9).timestamp())
        edge = digest.midnight(datetime.date(2026, 2, 5))
        with self.db.connect() as db:
            for t in [edge - 100, edge - 10, edge + 5, edge + 90]:
                history.evaluate(db, KEY, t, 50 * GB, 100 * GB)
            path = r"C:\Projects\Sample\build.zip"
            history.log_changes(
                db,
                KEY,
                [
                    tracker.Change(edge - 20, edge - 15, path, GB),
                    tracker.Change(edge + 20, edge + 24, path, 3 * GB),
                ],
            )
        today = digest.read(self.db, self.keys, 0, now)
        yesterday = digest.read(self.db, self.keys, 1, now)
        self.assertEqual(today["drives"][0]["grew"][0]["net"], 3 * GB)
        self.assertEqual(yesterday["drives"][0]["grew"][0]["net"], GB)
        digest.save_previous(self.db, self.keys, now)
        digest.save_previous(self.db, self.keys, now)
        self.assertTrue((self.root / "Daily" / "2026-02-04.md").is_file())

    def test_forecasts_require_coverage(self):
        data = [(i * 60, 50 * GB - i * 1000000) for i in range(3 * 1440 + 1)]
        self.assertEqual(digest.forecast(data[::100], 10)["state"], "Collecting")
        trend = digest.forecast(data, 10)
        self.assertEqual(trend["days"], 3)
        self.assertEqual(trend["daily"], 1440000000)
        self.assertLess(trend["untilLow"], trend["untilZero"])
        self.assertIsNone(
            digest.forecast([(t, 50 * GB) for t, _ in data], 10)["untilZero"]
        )

    def test_pid_reuse(self):
        b = {(10, 21): ("worker", 300)}
        self.assertEqual(activity.differences(b, {(10, 22): ("worker", 500)}), [])
        self.assertEqual(
            activity.differences(b, {(10, 21): ("worker", 500)}), [("worker", 200)]
        )
        act = activity.Activity(self.db, self.drive)
        act.consider(
            [
                SimpleNamespace(added=100 * GB, size=0),
                SimpleNamespace(added=GB, size=GB),
            ]
        )
        self.assertEqual(act.pending[0].size, GB)

    def test_git_tracked_build_stays_protected(self):
        with patch.object(cleanup.worktrees, "git", return_value=(0, "bundle.pack\0")):
            level, _ = cleanup.guard(
                "Next.js cache",
                self.root,
                {"shared": 0, "skipped": 0, "cold": True},
                True,
            )
            self.assertEqual(level, "protected")

    def test_receipt_requires_matching_digest(self):
        book = inspector.Receipts()
        book.add("alpha", "disk", "example", 5000, "f" * 64)
        self.assertEqual(
            book.match(dict(path="alpha", bytes=5000))[0], "Historical path only"
        )
        self.assertEqual(
            book.match(dict(path="beta", bytes=5000, sha256="f" * 64))[0],
            "SHA-256 matches receipt",
        )
        self.assertEqual(
            book.match(dict(path="alpha", bytes=5000, sha256="a" * 64))[0],
            "Different recorded content",
        )
        self.assertEqual(book.lookup("unrelated")["count"], 0)

    def test_review_marks_are_local_and_reversible(self):
        p = self.root / "only"
        marker = self.root / "cleanup.json"
        marker.write_text(json.dumps({"items": [dict(path=str(p), tier="low")]}))
        app = inspector.Inspector(self.root, self.drive)
        key = inspector.identifier(str(self.root))
        app.mark(key, "keep")
        self.assertEqual(app.inspect("cleanup")["items"][0]["tier"], "protected")
        app.mark(key, "clear")
        self.assertEqual(app.inspect("cleanup")["items"][0]["tier"], "low")
        self.assertFalse(p.exists())
        with self.assertRaises(ValueError):
            app.mark("path", "keep")
        with self.assertRaises(ValueError):
            app.inspect("../private")

    def test_guard_links_and_protected_descendants(self):
        root = self.root / "cache"
        root.mkdir()
        path = root / "resource"
        path.write_bytes(b"example")
        os.link(path, root / "hardlink")
        self.assertEqual(cleanup.measure(root, 0)["bytes"], 0)
        with patch.object(
            cleanup, "candidates", return_value=[("package cache", root, True)]
        ):
            self.assertEqual(cleanup.scan(self.drive, protected=[path])["items"], [])

    def test_local_csv_ledger(self):
        csv = self.root / "table.csv"
        csv.write_text(
            "original,provider,destination,bytes,sha256\nx,disk,y,100,"
            + "a" * 64
            + "\n"
        )
        (self.root / "sources.json").write_text(json.dumps({"ledger": str(csv)}))
        app = inspector.Inspector(self.root, self.drive)
        self.assertEqual(app.receipts.lookup("disk")["count"], 1)
        self.assertFalse(cleanup.local(self.root / ".." / "xyz", self.drive))
