"""Synthetic paths only. Integration tests stay in a disposable local directory."""

import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import areas
import history
from history import GB, DAY
import monitor
import tracker
import windows

NOW = 2_000_000_000
KEY = "C:example"
SAMPLE = r"C:\Example\video.mp4"


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = history.History(Path(tmp.name))

    def view(self, mode="files", needle="", start=NOW - 200):
        return self.store.view({"C": KEY}, start, NOW, needle, mode, "growth", 0)

    def test_low_critical_dedup_and_daily_reminder(self):
        with self.store.connect() as db:

            def sample(t, n):
                return history.evaluate(db, KEY, t, n * GB, 100 * GB)

            self.assertIsNone(sample(NOW, 40))
            alert = sample(NOW + 30, 39)
            self.assertIn("C: has 39.00 GB", alert[1])
            self.assertNotIn("example", alert[1])
            self.assertIsNone(sample(NOW + 60, 39))
            self.assertIn("9.00 GB", sample(NOW + 90, 9)[1])
            self.assertIsNone(sample(NOW + 120, 9))
            self.assertIsNotNone(sample(NOW + DAY + 91, 9))

    def test_burst_above_low_limit_and_cooldown(self):
        with self.store.connect() as db:
            history.evaluate(db, KEY, NOW, 80 * GB, 100 * GB)
            a = history.evaluate(db, KEY, NOW + 30, 78 * GB, 100 * GB)
            self.assertIn("2.00 GB within 15 minutes", a[1])
            self.assertIsNone(history.evaluate(db, KEY, NOW + 65, 75 * GB, 100 * GB))
            self.assertIsNone(history.evaluate(db, KEY, NOW + 2200, 72 * GB, 100 * GB))

    def test_snooze_and_persistence(self):
        with patch("history.time.time", return_value=NOW):
            self.store.change_settings({"quiet": 1})
        with self.store.connect() as db:
            self.assertIsNone(history.evaluate(db, KEY, NOW + 30, 5 * GB, 100 * GB))
            self.assertTrue(history.evaluate(db, KEY, NOW + 3601, 5 * GB, 100 * GB))
        again = history.History(self.store.folder)
        self.assertEqual(
            again.view({"C": KEY}, NOW, NOW + 4000, "", "events", "growth", 0)[
                "drives"
            ][0]["count"],
            2,
        )

    def test_validation(self):
        for obj in (
            {"low": 2, "critical": 3, "drop": 1},
            {"quiet": True},
            {"quiet": 99},
            {"low": 5, "critical": 3, "drop": 0},
            {"quiet": 1, "other": 10},
        ):
            with self.assertRaises(ValueError):
                self.store.change_settings(obj)

    def test_measured_and_inferred_are_independent(self):
        with self.store.connect() as db:
            history.evaluate(db, KEY, NOW - 90, 70 * GB, 100 * GB)
            history.evaluate(db, KEY, NOW - 60, 65 * GB, 100 * GB)
            history.evaluate(db, KEY, NOW, 66 * GB, 100 * GB)
            history.log_changes(
                db,
                KEY,
                [tracker.Change(NOW - 72, NOW - 69, SAMPLE, 2 * GB, GB, GB, False, 2)],
            )
        for mode in ["files", "events", "folders", "areas"]:
            data = self.view(mode)
            drive = data["drives"][0]
            self.assertEqual(drive["used"], 4 * GB)
            self.assertEqual(drive["attributed"], GB)
            self.assertEqual(drive["spike"], (5 * GB, NOW - 90, NOW - 60))
            self.assertEqual(data["entries"][0]["net"], GB)
        self.assertEqual(self.view(needle="absent")["count"], 0)
        self.assertEqual(self.view(needle="VIDEO.")["count"], 1)
        self.assertEqual(self.view(start=NOW - 30)["count"], 0)

    def test_partial_hour_avoids_late_changes(self):
        with self.store.connect() as db:
            history.log_changes(
                db,
                KEY,
                [
                    tracker.Change(NOW - 81, NOW - 81, SAMPLE, GB),
                    tracker.Change(NOW - 12, NOW - 12, SAMPLE, 3 * GB),
                ],
            )
        early = self.store.view(
            {"C": KEY}, NOW - 100, NOW - 20, "", "areas", "growth", 0
        )
        self.assertEqual(early["entries"][0]["net"], GB)
        self.assertEqual(
            self.view("areas", start=NOW - 20)["entries"][0]["net"], 3 * GB
        )
        later = self.store.view(
            {"C": KEY}, NOW - 3600, NOW + 3600, "", "areas", "growth", 0
        )
        self.assertEqual(later["entries"][0]["net"], 4 * GB)

    def test_old_rows_and_different_volumes(self):
        with self.store.connect() as db:
            history.evaluate(db, KEY, NOW - 31 * DAY, 20, GB)
            history.evaluate(db, "C:replacement", NOW - 3, 100, GB)
            history.trim(db, NOW)
        self.assertIsNone(self.view()["drives"][0]["recent"])

    def test_gap_does_not_invent_a_drop_time(self):
        with self.store.connect() as db:
            history.evaluate(db, KEY, NOW - 190, 70 * GB, 100 * GB)
            history.evaluate(db, KEY, NOW, 50 * GB, 100 * GB)
        drive = self.view()["drives"][0]
        self.assertEqual(drive["gaps"], 1)
        self.assertIsNone(drive["spike"])

    def test_drill_down(self):
        self.assertEqual(
            areas.area(r"D:\Projects\Notepad\bin\build.tmp"), r"D:\Projects\Notepad"
        )
        self.assertEqual(
            areas.area(r"C:\Users\Example\AppData\Local\Widget\cache\data"),
            r"C:\Users\Example\AppData\Local\Widget",
        )
        self.assertEqual(areas.area(r"C:\pagefile.sys"), "C:\\")


class ChangeTests(unittest.TestCase):
    def setUp(self):
        self.index = tracker.Index("C:\\", r"C:\History")

    def test_add_grow_shrink_rename_delete(self):
        idx = self.index
        idx.events(
            [(windows.CREATE, SAMPLE, 1, 0), (windows.MODIFY, SAMPLE, 1, 123456)], NOW
        )
        idx.events(
            [
                (windows.MODIFY, SAMPLE, 1, 110000),
                (windows.OLD_NAME, SAMPLE, 1, 110000),
                (windows.NEW_NAME, SAMPLE + "x", 1, 110000),
                (windows.DELETE, SAMPLE + "x", 1, 110000),
            ],
            NOW + 1,
        )
        a, b = idx.drain()
        self.assertEqual((a.added, a.removed, b.removed), (123456, 13456, 110000))
        self.assertFalse(idx.pending)

    def test_large_burst_wakes_writer_before_overflow(self):
        wake = threading.Event()
        index = tracker.Index("C:\\", r"C:\History", wake)
        received = []
        for i in range(0, 50000, 250):
            index.events(
                [
                    (windows.CREATE, rf"C:\Demo\item-{n}.bin", n, 8192)
                    for n in range(i, i + 250)
                ],
                NOW,
            )
            if wake.is_set():
                wake.clear()
                received.extend(index.drain())
        self.assertGreaterEqual(len(received), 40000)
        received.extend(index.drain())
        self.assertEqual(len(received), 50000)
        self.assertEqual(sum(x.added for x in received), 50000 * 8192)
        self.assertEqual(index.gaps, 0)

    def test_first_seen_is_not_counted_as_growth(self):
        self.index.events([(windows.MODIFY, SAMPLE, 1, 5 * GB)], NOW)
        first = self.index.drain()[0]
        self.assertTrue(first.unknown)
        self.assertEqual(first.added, 0)
        self.index.events([(windows.MODIFY, SAMPLE, 1, 6 * GB)], NOW + 1)
        self.assertEqual(self.index.drain()[0].added, GB)

    def test_seed_and_no_feedback(self):
        self.index.seed(SAMPLE, GB)
        self.index.events(
            [
                (windows.MODIFY, SAMPLE, 1, 3 * GB),
                (windows.CREATE, r"C:\history\history.sqlite3", 2, GB),
            ],
            NOW,
        )
        self.assertEqual([e.added for e in self.index.drain()], [2 * GB])
        self.index.events(None, NOW)
        self.assertEqual(self.index.gaps, 1)

    def test_unicode_and_offline(self):
        name = "media\\année.mov".encode("utf-16-le")
        for attr in [0, 0x400, 0x10, 0x1000]:
            buf = windows.HEADER.pack(0, 1, 0, 999, attr, 0, 42, 7, len(name)) + name
            rows = list(windows.decode(buf, "C:\\"))
            self.assertEqual(len(rows), 0 if attr else 1)
            if rows:
                self.assertEqual(rows[0][1], "C:\\media\\année.mov")

    @unittest.skipUnless(os.name == "nt", "Windows directory notifications")
    def test_windows_events(self):
        with tempfile.TemporaryDirectory() as d:
            ready = threading.Event()
            done = threading.Event()
            seen = []

            def listen():
                for batch in windows.read(d + "\\", ready.set):
                    seen.extend(batch or [])
                    if any(r[3] == 8192 for r in seen):
                        done.set()
                        break

            t = threading.Thread(target=listen, daemon=True)
            t.start()
            self.assertTrue(ready.wait(3))
            for i in range(12):
                (Path(d) / f"item-{i}.txt").write_bytes(b"x" * 8192)
                if done.wait(0.15):
                    break
            t.join(timeout=2)
            self.assertTrue(done.is_set())
            self.assertTrue(any(r[0] == windows.CREATE for r in seen))


class LoopbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server = monitor.Server(("127.0.0.1", 0), monitor.Handler)
        self.addCleanup(server.server_close)
        server.app = monitor.Monitor(Path(tmp.name), {"C": KEY})
        monitor.worker(server.serve_forever)
        self.addCleanup(server.shutdown)
        self.url = "http://127.0.0.1:" + str(server.server_port)
        self.headers = {"Host": monitor.HOST, "X-Storage-Desk": "1"}

    def request(self, path, headers=None, body=None):
        req = Request(
            self.url + path,
            data=body,
            headers=self.headers if headers is None else headers,
        )
        try:
            with urlopen(req, timeout=3) as resp:
                return resp.status
        except HTTPError as err:
            return err.code

    def test_only_local_api(self):
        self.assertEqual(self.request("/api/history"), 200)
        self.assertEqual(self.request("/api/history", {"Host": monitor.HOST}), 403)
        for key, value in {
            "Host": "example.invalid",
            "Origin": "https://example.invalid",
            "Sec-Fetch-Site": "cross-site",
        }.items():
            self.assertEqual(
                self.request("/api/history", {**self.headers, key: value}), 403
            )
        self.assertEqual(self.request("/history.sqlite3"), 404)
        self.assertEqual(self.request("/api/history?mode=unknown"), 400)
        self.assertEqual(self.request("/api/history?skip=-2"), 400)

    def test_inspection_routes_do_not_accept_arbitrary_paths(self):
        for route in (
            "inspect?kind=worktrees",
            "inspect?kind=models",
            "inspect?kind=cleanup",
            "receipts?q=test",
            "activity",
            "digest?day=0",
            "job",
        ):
            self.assertEqual(self.request("/api/" + route), 200)
            self.assertEqual(
                self.request(
                    "/api/" + route,
                    {**self.headers, "Origin": "https://example.invalid"},
                ),
                403,
            )
        headers = {
            **self.headers,
            "Content-Type": "application/json",
            "Origin": monitor.ORIGIN,
        }
        self.assertEqual(self.request("/api/inspect?kind=../private"), 400)
        self.assertEqual(self.request("/api/digest?day=-1"), 400)
        self.assertEqual(
            self.request("/api/scan", headers, b'{"kind":"../private"}'), 400
        )
        self.assertEqual(
            self.request("/api/review", headers, b'{"id":"test","decision":"delete"}'),
            400,
        )

    def test_limits_need_same_origin(self):
        headers = {**self.headers, "Content-Type": "application/json"}
        self.assertEqual(self.request("/api/settings", headers, b'{"quiet":1}'), 403)
        headers["Origin"] = monitor.ORIGIN
        self.assertEqual(self.request("/api/settings", headers, b'{"quiet":1}'), 200)
        self.assertEqual(self.request("/api/settings", headers, b'{"quiet":-1}'), 400)


if __name__ == "__main__":
    unittest.main()
