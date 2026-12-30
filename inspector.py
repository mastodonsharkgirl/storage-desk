"""Local catalogue, backup receipts and non-destructive review decisions."""

import csv
import hashlib
import json
import logging

from pathlib import Path
import re
import sqlite3
import threading
import time

import cleanup
import models
import worktrees

CATEGORIES = ("worktrees", "models", "cleanup")
HEX = re.compile(r"[0-9a-f]{64}")
QUERIES = {
    "verified_cloud": "SELECT local_path,provider,cloud_path,bytes,sha256 FROM verified_cloud",
    "offload": "SELECT source_path,'SSD',ssd_path,bytes,sha256 FROM offload",
    "moves": "SELECT original,'Move receipt',destination,bytes,sha256 FROM moves",
    "uploaded": "SELECT original,'Cloud',location,bytes,sha256 FROM uploaded",
    "onedrive_uploads_29": "SELECT source,provider,cloud_path,bytes,sha256 FROM onedrive_uploads_29",
}


def read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default


def save(path, data):
    tmp = path.with_suffix(".writing")
    tmp.write_text(json.dumps(data, ensure_ascii=True), encoding="utf8")
    tmp.replace(path)


def identifier(path):
    return hashlib.sha256(path.casefold().encode("utf8")).hexdigest()


class Receipts:
    def __init__(self):
        self.rows = []
        self.protected = []
        self.index = {}
        self.matches = {}
        self.state = "No local ledger configured"

    def add(self, src, provider, dest, n, digest):
        if not (src and dest and n is not None):
            return
        h = str(digest or "").strip().lower()
        if not HEX.fullmatch(h):
            h = ""
        row = dict(
            path=str(src),
            source=str(provider),
            destination=str(dest),
            bytes=int(n),
            sha256=h,
        )
        self.index.setdefault(str(src).casefold(), []).append(row)
        if h:
            self.matches.setdefault((int(n), h), []).append(row)
        self.rows.append(row)

    def load(self, paths, letters):
        for extra in paths.get("additional", []):
            if Path(extra).suffix.casefold() == ".csv":
                self.load({"ledger": extra}, letters)
        filename = paths.get("ledger")
        if not filename:
            return
        file = Path(filename)
        if not cleanup.local(file, letters):
            self.state = "Ledger unavailable on monitored drives"
            return
        if file.suffix.lower() == ".csv":
            with file.open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    self.add(
                        *(
                            row[k]
                            for k in (
                                "original",
                                "provider",
                                "destination",
                                "bytes",
                                "sha256",
                            )
                        )
                    )
        else:
            db = sqlite3.connect(
                file.resolve().as_uri() + "?mode=ro", uri=True, timeout=3
            )
            try:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA query_only=ON")
                tables = {
                    r[0]
                    for r in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                if "protected_locations" in tables:
                    self.protected = [
                        r[0]
                        for r in db.execute("SELECT folder FROM protected_locations")
                    ]
                for name, sql in QUERIES.items():
                    if name in tables:
                        for row in db.execute(sql):
                            self.add(*row)
            finally:
                db.close()
        self.state = "Loaded" if self.rows else "No supported receipts found"

    def lookup(self, q):
        q = q.strip().casefold()
        found = [
            r
            for r in self.rows
            if q
            and q
            in (
                r["path"]
                + " "
                + r["destination"]
                + " "
                + r["source"]
                + " "
                + r["sha256"]
            ).casefold()
        ]
        return dict(
            state=self.state, total=len(self.rows), count=len(found), items=found[:60]
        )

    def match(self, row):
        digest = row.get("sha256", "")
        if digest:
            same = self.matches.get((row["bytes"], digest.lower()), [])
            if same:
                return "SHA-256 matches receipt", same[:4]
        known = self.index.get(row["path"].casefold(), [])
        if known:
            if digest and any(r["sha256"] for r in known):
                return "Different recorded content", known[:4]
            return "Historical path only", known[:4]
        return "No receipt", []


class Inspector:
    def __init__(self, folder, letters):
        self.folder = Path(folder)
        self.letters = list(letters)
        self.lock = threading.Lock()
        self.job = dict(running=False, stage="Idle", error="")
        self.receipts = Receipts()
        self.refresh_receipts()

    def settings(self):
        return read(self.folder / "sources.json", {})

    def refresh_receipts(self):
        found = Receipts()
        try:
            found.load(self.settings(), self.letters)
        except (OSError, sqlite3.Error, KeyError, ValueError, TypeError, csv.Error):
            logging.exception("Loading backup ledger")
            found = Receipts()
            found.state = "Ledger read failed"
        self.receipts = found

    def marks(self):
        return read(self.folder / "review.json", {})

    def mark(self, key, decision):
        if (
            not isinstance(key, str)
            or not HEX.fullmatch(key)
            or decision not in ("keep", "later", "clear")
        ):
            raise ValueError
        with self.lock:
            marks = self.marks()
            if decision == "clear":
                marks.pop(key, None)
            elif len(marks) < 10000 or key in marks:
                marks[key] = decision
            else:
                raise ValueError
            save(self.folder / "review.json", marks)

    def inspect(self, category):
        if category not in CATEGORIES:
            raise ValueError
        data = read(self.folder / (category + ".json"), {"items": []})
        marks = self.marks()
        for row in data["items"]:
            row["id"] = identifier(row["path"])
            row["mark"] = marks.get(row["id"], "")
            if category == "cleanup":
                if any(
                    marks.get(identifier(str(parent))) == "keep"
                    for parent in Path(row["path"]).parents
                ):
                    row["tier"] = "protected"
                    row["reason"] = "The parent checkout is marked Keep."
                if row["tier"] == "low" and (
                    row["mark"]
                    or self.receipts.state
                    not in ("Loaded", "No local ledger configured")
                ):
                    row["tier"] = "protected"
                    row["reason"] = (
                        "Held by your review mark."
                        if row["mark"]
                        else "Backup protections unavailable. Reload the ledger before considering cleanup."
                    )
            if category == "models":
                row["backup"], row["receipts"] = self.receipts.match(row)
        return dict(
            **data,
            job=dict(self.job),
            ledger=self.receipts.state,
            receipts=len(self.receipts.rows),
        )

    def start(self, kind):
        if kind not in (*CATEGORIES, "receipts", "all"):
            raise ValueError
        with self.lock:
            if self.job["running"]:
                return False
            self.job = dict(running=True, stage="Starting", error="")
            threading.Thread(target=self.run, args=(kind,), daemon=True).start()
            return True

    def run(self, kind):
        def progress(label):
            self.job["stage"] = str(label)[:160]

        try:
            self.refresh_receipts()
            for task in CATEGORIES if kind == "all" else (kind,):
                if task == "receipts":
                    continue
                progress("Scanning " + task)
                if task == "cleanup":
                    roots = self.settings().get("cache_roots", [])
                    catalog = read(self.folder / "worktrees.json", {})
                    trees = catalog.get("items", [])
                    shortlist = (
                        catalog.get("shortlist", [])
                        if time.time() - catalog.get("timestamp", 0) < 3600
                        else []
                    )
                    result = cleanup.scan(
                        self.letters,
                        roots,
                        trees,
                        self.receipts.protected,
                        progress,
                        shortlist,
                    )
                else:
                    module = worktrees if task == "worktrees" else models
                    roots = [
                        str(r)
                        for r in module.default_roots()
                        if Path(r).drive[:1].upper() in self.letters
                    ]
                    if task == "models":
                        result = module.scan(
                            roots,
                            progress,
                            receipt_sizes={s for s, _ in self.receipts.matches},
                        )
                    else:
                        result = module.scan(roots, progress)
                save(self.folder / (task + ".json"), result)
            progress("Scan complete")
        except Exception:
            logging.exception("Local scan failed")
            self.job["error"] = (
                "Scan failed. The last completed results are still available."
            )
        finally:
            self.job["running"] = False
