"""Storage Desk for Windows. Start with python monitor.py."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit
import webbrowser

import activity
import digest
import inspector
import history
import tracker
import windows

BASE = Path(__file__).resolve().parent
PORT = 48732
HOST = f"127.0.0.1:{PORT}"
ORIGIN = "http://" + HOST
ASSETS = {
    "/inspect": ("inspect.html", "text/html"),
    "/inspect.css": ("inspect.css", "text/css"),
    "/inspect.js": ("inspect.js", "text/javascript"),
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
PERIOD = 30


def worker(fn, *args):
    thread = threading.Thread(target=fn, args=args, daemon=True)
    thread.start()
    return thread


class Monitor:
    def __init__(self, folder, keys, overview=False):
        self.store = history.History(folder)
        self.folder = folder
        self.keys = keys
        self.overview = overview
        self.watches = {}
        self.available = {}
        self.start = int(time.time())
        self.last_write = 0
        self.error = ""
        self.lock = threading.Lock()
        self.next_test = 0
        self.next_trim = 0
        self.wake = threading.Event()
        self.since_trim = 0
        self.previous = {}
        self.inspector = inspector.Inspector(folder, keys)
        self.activity = activity.Activity(self.store, keys)
        self.digest_day = None

    def run(self):
        worker(self.activity.run)
        scan_at = 0
        while True:
            self.wake.clear()
            due = time.monotonic() >= scan_at
            try:
                self.tick(due)
                self.error = ""
                if due:
                    scan_at = time.monotonic() + PERIOD
            except Exception:
                logging.exception("History update")
                self.error = (
                    "Recording interrupted. Check available space and the local log."
                )
                time.sleep(5)
                continue
            day = time.strftime("%Y-%m-%d")
            if day != self.digest_day:
                try:
                    digest.save_previous(self.store, self.keys, int(time.time()))
                    self.digest_day = day
                except (OSError, sqlite3.Error):
                    logging.exception("Writing daily report")
            self.wake.wait(timeout=min(10, max(0, scan_at - time.monotonic())))

    def tick(self, due):
        with self.lock:
            pending = []
            now = int(time.time())
            with self.store.connect() as db:
                for letter, key in self.keys.items():
                    root = letter + ":\\"
                    if due:
                        self.available[letter] = False
                        if windows.volume(root) != key[2:]:
                            if letter in self.watches:
                                self.watches.pop(letter).active = False
                            continue
                        try:
                            total, _, free = shutil.disk_usage(root)
                        except OSError:
                            continue
                        self.available[letter] = True
                        if letter not in self.watches:
                            index = tracker.Index(root, str(self.folder), self.wake)
                            self.watches[letter] = index
                            worker(index.listen)
                            worker(index.baseline)
                        self.watches[letter].probe()
                        item = history.evaluate(db, key, now, free, total)
                        if item:
                            pending.append(item)
                    watch = self.watches.get(letter)
                    if watch:
                        batch = watch.drain()
                        self.activity.consider(batch)
                        self.since_trim += len(batch)
                        history.log_changes(db, key, batch)
                        if watch.gaps != self.previous.get(letter, 0):
                            self.previous[letter] = watch.gaps
                            db.execute(
                                "INSERT INTO issues VALUES(?,?,?)",
                                (now, key, f"{letter}: Some file events were missed."),
                            )
                if now >= self.next_trim or self.since_trim >= 20000:
                    history.trim(db, now)
                    self.since_trim = 0
                    self.next_trim = now + 300
            self.last_write = now
            if pending:
                worker(self.deliver, pending)

    def deliver(self, items):
        try:
            state = windows.notify("Storage Desk", " ".join(m for _, m in items))
        except Exception:
            logging.exception("Desktop notification")
            state = "Notification failed"
        with self.store.connect() as db:
            db.executemany(
                "UPDATE alerts SET delivery=? WHERE id=?",
                [(state, i) for i, _ in items],
            )

    def test(self):
        with self.lock:
            if self.next_test > time.monotonic():
                raise ValueError
            self.next_test = time.monotonic() + 60
            with self.store.connect() as db:
                item = history.incident(
                    db,
                    int(time.time()),
                    "*",
                    "Test",
                    "Storage Desk notifications are on.",
                )
            worker(self.deliver, [item])

    def view(self, query):
        def get(k, fallback):
            return query.get(k, [fallback])[0]

        drive = get("drive", "all")
        mode = get("mode", "folders")
        order = get("order", "growth")
        start = int(get("start", 0))
        end = int(get("end", 0)) or int(time.time())
        hours = int(get("hours", 24))
        skip = int(get("skip", 0))
        if (
            (drive != "all" and drive not in self.keys)
            or mode not in ("areas", "files", "folders", "events")
            or order not in ("growth", "freed", "recent", "writes")
        ):
            raise ValueError
        if (
            hours not in (1, 6, 24, 168, 720)
            or not 0 <= skip <= history.LIMIT
            or not 0 <= start <= end <= 2**40
        ):
            raise ValueError
        start = max(start or end - hours * 3600, end - history.KEEP)
        targets = self.keys if drive == "all" else {drive: self.keys[drive]}
        data = self.store.view(
            targets, start, end, get("q", "")[:300], mode, order, skip
        )
        for row in data["drives"]:
            letter = row["letter"]
            watch = self.watches.get(letter)
            row["watch"] = watch.status() if watch else None
            row["available"] = self.available.get(letter, False)
        data.update(
            letters=list(self.keys),
            overview=self.overview,
            started=self.start,
            written=self.last_write,
            error=self.error,
            now=int(time.time()),
        )
        return data


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, obj, status=200, mime="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(status)
        for k, v in {
            "Content-Type": mime + "; charset=utf-8",
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; object-src 'none'",
        }.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        headers = self.headers
        try:
            if headers.get("Host") != HOST or headers.get("Origin", ORIGIN) != ORIGIN:
                return self.respond({}, 403)
            if len(self.path) > 4096:
                return self.respond({}, 414)
            url = urlsplit(self.path)
            if self.command == "GET" and url.path in ASSETS:
                name, mime = ASSETS[url.path]
                return self.respond((BASE / "web" / name).read_bytes(), mime=mime)
            if (
                headers.get("X-Storage-Desk") != "1"
                or headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
            ):
                return self.respond({}, 403)
            app = self.server.app
            if self.command == "GET":
                query = parse_qs(url.query, max_num_fields=12)
                if url.path == "/api/inspect":
                    return self.respond(
                        app.inspector.inspect(query.get("kind", ["worktrees"])[0])
                    )
                if url.path == "/api/job":
                    return self.respond(dict(app.inspector.job))
                if url.path == "/api/activity":
                    return self.respond(app.activity.read())
                if url.path == "/api/digest":
                    offset = int(query.get("day", ["0"])[0])
                    return self.respond(digest.read(app.store, app.keys, offset))
                if url.path == "/api/receipts":
                    return self.respond(
                        app.inspector.receipts.lookup(query.get("q", [""])[0][:500])
                    )
            if self.command == "GET" and url.path == "/api/history":
                return self.respond(app.view(parse_qs(url.query, max_num_fields=12)))
            if self.command == "GET" and url.path == "/api/health":
                return self.respond(
                    {
                        "app": "Storage Desk",
                        "started": app.start,
                        "written": app.last_write,
                        "error": app.error,
                    }
                )
            if self.command == "POST":
                if (
                    headers.get("Origin") != ORIGIN
                    or headers.get_content_type() != "application/json"
                ):
                    return self.respond({}, 403)
                length = int(headers.get("Content-Length", "0"))
                if not 0 < length <= 512:
                    return self.respond({}, 400)
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError
                if url.path == "/api/scan" and set(body) == {"kind"}:
                    started = app.inspector.start(body["kind"])
                    return self.respond(dict(started=started, **app.inspector.job))
                if url.path == "/api/review" and set(body) == {"id", "decision"}:
                    app.inspector.mark(body["id"], body["decision"])
                    return self.respond({"ok": True})
                if url.path == "/api/settings":
                    return self.respond(app.store.change_settings(body))
                if url.path == "/api/test" and not body:
                    app.test()
                    return self.respond({"ok": True})
            return self.respond({}, 404)
        except (ValueError, TypeError, OverflowError):
            self.respond({"error": "Invalid input or test requested too soon."}, 400)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except (OSError, sqlite3.Error):
            logging.exception("Local API")
            self.respond({"error": "Local history unavailable."}, 503)

    do_GET = do_POST = handle_request


class Server(ThreadingHTTPServer):
    allow_reuse_address = False

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(10)
        return sock, addr


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--background", action="store_true", help="Do not open the dashboard"
    )
    parser.add_argument(
        "--overview",
        action="store_true",
        help="Link to a companion dashboard on loopback port 48731",
    )
    parser.add_argument(
        "--drives", default="CD", help="Fixed NTFS drive letters, e.g. CD"
    )
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("This monitor requires Windows.")
    if not args.drives.isascii() or not args.drives.isalpha():
        parser.error("Use only drive letters.")
    folder = Path(os.environ["LOCALAPPDATA"]) / "Storage Desk" / "Monitor"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        server = Server(("127.0.0.1", PORT), Handler)
    except OSError:
        from urllib.request import Request, urlopen

        try:
            with urlopen(
                Request(ORIGIN + "/api/health", headers={"X-Storage-Desk": "1"}),
                timeout=4,
            ) as resp:
                if json.load(resp).get("app") == "Storage Desk":
                    if not args.background:
                        webbrowser.open(ORIGIN)
                    return
        except Exception:
            pass
        sys.exit("Could not open local port 48732.")
    logging.basicConfig(
        handlers=[
            RotatingFileHandler(folder / "monitor.log", maxBytes=512000, backupCount=1)
        ],
        format="%(asctime)s %(message)s",
        level=logging.WARNING,
    )
    try:
        keys = {}
        for letter in args.drives.upper():
            serial = windows.volume(letter + ":\\")
            if serial:
                keys[letter] = letter + ":" + serial
        if not keys:
            raise RuntimeError("No fixed NTFS drive found. Check --drives.")
        server.app = Monitor(folder, keys, args.overview)
        worker(server.app.run)
        if not args.background:
            webbrowser.open(ORIGIN)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    except Exception:
        logging.exception("Startup")
        raise


if __name__ == "__main__":
    main()
