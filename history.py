"""Local history, capacity measurements and alert policy. All units in bytes."""

import ntpath
import areas
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

GB = 10**9
DAY = 86400
KEEP = 30 * DAY
DEFAULTS = {"low": 40, "critical": 10, "drop": 2, "quiet": 0}
LIMIT = 150000
SCHEMA = """
CREATE TABLE IF NOT EXISTS samples(
 t INTEGER, drive TEXT, free INTEGER, total INTEGER, PRIMARY KEY(drive,t));
CREATE TABLE IF NOT EXISTS changes(
 id INTEGER PRIMARY KEY, t INTEGER, first INTEGER, drive TEXT, path TEXT, folder TEXT,
 added INTEGER, removed INTEGER, size INTEGER, unknown INTEGER, observations INTEGER);
CREATE INDEX IF NOT EXISTS change_time ON changes(drive,t);
CREATE TABLE IF NOT EXISTS alerts(
 id INTEGER PRIMARY KEY, t INTEGER, drive TEXT, kind TEXT, message TEXT, delivery TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value INTEGER);
CREATE TABLE IF NOT EXISTS states(drive TEXT PRIMARY KEY, level TEXT, warned INTEGER, burst INTEGER);
CREATE TABLE IF NOT EXISTS issues(t INTEGER, drive TEXT, message TEXT);
"""


def rules(cfg):
    if set(cfg) != {"low", "critical", "drop"} or not all(
        type(x) is int for x in cfg.values()
    ):
        raise ValueError
    if not 1 <= cfg["critical"] < cfg["low"] <= 10000 or not 1 <= cfg["drop"] <= 1000:
        raise ValueError
    return cfg


def config(db):
    return {**DEFAULTS, **dict(db.execute("SELECT key,value FROM settings"))}


def level(free, cfg):
    return (
        "Critical"
        if free < cfg["critical"] * GB
        else "Low"
        if free < cfg["low"] * GB
        else "Healthy"
    )


def evaluate(db, drive, now, free, total):
    cfg = config(db)
    db.execute(
        "INSERT OR REPLACE INTO samples VALUES(?,?,?,?)", (now, drive, free, total)
    )
    prior = db.execute(
        "SELECT level,warned,burst FROM states WHERE drive=?", (drive,)
    ).fetchone()
    before, warned, burst = prior if prior else ("Healthy", 0, 0)
    current = level(free, cfg)
    peak = db.execute(
        "SELECT max(free) FROM samples WHERE drive=? AND t>=? AND t<=?",
        (drive, now - 900, now),
    ).fetchone()[0]
    lost = peak - free
    reasons = []
    muted = now < cfg["quiet"]
    if current != "Healthy" and (
        now - warned >= DAY
        or (current == "Critical" and before != "Critical")
        or (before == "Healthy" and now - warned >= 3600)
    ):
        reasons.append(current)
        if not muted:
            warned = now
    if lost >= cfg["drop"] * GB and now - burst >= 1800:
        reasons.append("Fast drop")
        if not muted:
            burst = now
    if muted:
        current = before
    db.execute(
        "INSERT OR REPLACE INTO states VALUES(?,?,?,?)", (drive, current, warned, burst)
    )
    if reasons and not muted:
        msg = f"{drive[0]}: has {free / GB:.2f} GB free."
        if "Fast drop" in reasons:
            msg += f" Down {lost / GB:.2f} GB within 15 minutes."
        return incident(db, now, drive, " · ".join(reasons), msg)
    return None


def incident(db, now, drive, kind, message):
    i = db.execute(
        "INSERT INTO alerts(t,drive,kind,message,delivery) VALUES(?,?,?,?,?)",
        (now, drive, kind, message, "Queued"),
    ).lastrowid
    return i, message


def log_changes(db, drive, rows):
    areas.accumulate(db, drive, rows)
    db.executemany(
        """INSERT INTO changes(t,first,drive,path,folder,added,removed,size,unknown,observations)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
        [
            (
                r.last,
                r.first,
                drive,
                r.path,
                ntpath.dirname(r.path),
                r.added,
                r.removed,
                r.size,
                int(r.unknown),
                r.observations,
            )
            for r in rows
            if max(r.added, r.removed) >= 4096 or r.unknown
        ],
    )


def trim(db, now):
    for table in ("samples", "changes", "alerts", "issues", "areas"):
        db.execute(f"DELETE FROM {table} WHERE t<?", (now - KEEP,))
    db.execute(
        "DELETE FROM changes WHERE id<=(SELECT id FROM changes ORDER BY id DESC LIMIT 1 OFFSET ?) AND max(added,removed)<1048576",
        (LIMIT,),
    )
    db.execute(
        "DELETE FROM changes WHERE id<=(SELECT id FROM changes ORDER BY id DESC LIMIT 1 OFFSET 200000)"
    )
    db.execute(
        "DELETE FROM areas WHERE rowid<=(SELECT rowid FROM areas ORDER BY rowid DESC LIMIT 1 OFFSET 100000)"
    )
    db.execute(
        "DELETE FROM issues WHERE rowid<=(SELECT rowid FROM issues ORDER BY rowid DESC LIMIT 1 OFFSET 1000)"
    )


def rows(db, sql, params=()):
    return [dict(row) for row in db.execute(sql, params)]


class History:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "history.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA + areas.SCHEMA)
            if not db.execute("SELECT 1 FROM areas LIMIT 1").fetchone():
                from types import SimpleNamespace

                for (key,) in db.execute("SELECT DISTINCT drive FROM changes"):
                    areas.accumulate(
                        db,
                        key,
                        (
                            SimpleNamespace(last=row["t"], **dict(row))
                            for row in db.execute(
                                "SELECT * FROM changes WHERE drive=?", (key,)
                            )
                        ),
                    )
            db.execute(
                "UPDATE alerts SET delivery='Interrupted' WHERE delivery='Queued'"
            )

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=6)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def change_settings(self, values):
        with self.connect() as db:
            if set(values) == {"quiet"}:
                if type(values["quiet"]) is not int or values["quiet"] not in (
                    0,
                    1,
                    4,
                    24,
                ):
                    raise ValueError
                values = {
                    "quiet": int(time.time()) + 3600 * values["quiet"]
                    if values["quiet"]
                    else 0
                }
            else:
                rules(values)
            db.executemany(
                "INSERT OR REPLACE INTO settings VALUES(?,?)", values.items()
            )
            return config(db)

    def view(self, targets, start, end, needle, mode, order, skip):
        with self.connect() as db:
            db.execute("BEGIN")
            cfg = config(db)
            summary = []
            for letter, key in targets.items():
                recent = db.execute(
                    "SELECT t,free,total FROM samples WHERE drive=? ORDER BY t DESC LIMIT 1",
                    (key,),
                ).fetchone()
                series = list(
                    db.execute(
                        "SELECT t,free FROM samples WHERE drive=? AND t BETWEEN ? AND ? ORDER BY t",
                        (key, start, end),
                    )
                )
                first, last = (
                    series[0] if series else (None, None),
                    series[-1] if series else (None, None),
                )
                # Retain local minima and maxima even at the 30-day scale.
                points = []
                step = max(1, len(series) // 240)
                for j in range(0, len(series), step):
                    bucket = series[j : j + step]
                    points.extend(
                        sorted(
                            {
                                tuple(min(bucket, key=lambda p: p[1])),
                                tuple(max(bucket, key=lambda p: p[1])),
                            }
                        )
                    )
                if series:
                    points = sorted(set(points + [tuple(first), tuple(last)]))
                net = db.execute(
                    "SELECT coalesce(sum(added-removed),0) FROM changes WHERE drive=? AND t>? AND t<=?",
                    (key, first[0], last[0]),
                ).fetchone()[0]
                span = (first[1] - last[1]) if len(series) > 1 else None
                earliest = db.execute(
                    "SELECT min(t) FROM samples WHERE drive=?", (key,)
                ).fetchone()[0]
                detail = db.execute(
                    "SELECT min(t) FROM changes WHERE drive=?", (key,)
                ).fetchone()[0]
                gap = sum(b[0] - a[0] > 95 for a, b in zip(series, series[1:]))
                spike = max(
                    (
                        (a[1] - b[1], a[0], b[0])
                        for a, b in zip(series, series[1:])
                        if b[0] - a[0] <= 95 and a[1] > b[1]
                    ),
                    default=None,
                )
                summary.append(
                    dict(
                        letter=letter,
                        recent=dict(recent) if recent else None,
                        level=level(recent["free"], cfg) if recent else "Starting",
                        first=first[0],
                        last=last[0],
                        points=points,
                        count=len(series),
                        used=span,
                        attributed=net,
                        oldest=earliest,
                        detail=detail,
                        gaps=gap,
                        spike=spike,
                    )
                )
            marks = ",".join("?" for key in targets)
            keys = list(targets.values())
            clause = f"drive IN ({marks}) AND t BETWEEN ? AND ?"
            params = keys + [start, end]
            if needle:
                clause += " AND instr(lower(path),lower(?))>0"
                params.append(needle)
            group = {
                "areas": "folder",
                "folders": "folder",
                "files": "path",
                "events": "id",
            }[mode]
            sort = {
                "growth": "net DESC",
                "freed": "net ASC",
                "recent": "t DESC",
                "writes": "added DESC",
            }[order]
            label = "folder" if mode == "folders" else "path"
            sql = f"""SELECT substr(drive,1,1) AS letter, {label} AS name, max(t) AS t,min(first) AS since,
                 sum(added) AS added,sum(removed) AS removed, sum(added-removed) AS net,
                 sum(unknown) AS unknown,sum(observations) AS observations,
                 count(distinct path) AS files FROM changes WHERE {clause} GROUP BY drive,{group}"""
            if mode == "areas":
                db.create_function("area_name", 1, areas.area, deterministic=True)
                sql, params = areas.rollup_query(keys, start, end, needle)
            data = rows(
                db,
                f"SELECT *,count(*) OVER () AS matches FROM ({sql}) ORDER BY {sort},t DESC,name LIMIT 40 OFFSET ?",
                params + [skip],
            )
            alerts = rows(
                db,
                f"""SELECT t,substr(drive,1,1) AS letter,kind,message,delivery FROM alerts
                             WHERE drive IN ({marks}) OR drive='*' ORDER BY id DESC LIMIT 24""",
                keys,
            )
            issues = rows(
                db,
                f"SELECT t,message FROM issues WHERE drive IN ({marks}) AND t BETWEEN ? AND ? ORDER BY t DESC LIMIT 8",
                keys + [start, end],
            )
            return dict(
                drives=summary,
                settings=cfg,
                entries=data,
                alerts=alerts,
                issues=issues,
                start=start,
                end=end,
                count=data[0]["matches"] if data else 0,
            )
