"""Group paths into useful parent folders without inferring who wrote a file."""

import ntpath
from collections import defaultdict


def area(path):
    drive, rest = ntpath.splitdrive(path)
    parts = rest.strip("\\").split("\\")[:-1]
    lower = [p.casefold() for p in parts]
    count = 1
    if lower[:1] == ["users"]:
        count = 3
        if len(parts) > 3 and lower[2] == "appdata":
            count = 5
            if lower[4:5] == ["packages"]:
                count = 6
    for i, name in enumerate(lower):
        if name in {
            "github",
            "worktrees",
            "repos",
            "projects",
            "source",
            "node_modules",
            ".venv",
            "site-packages",
        }:
            count = (
                i + 1 if name in {"node_modules", ".venv", "site-packages"} else i + 2
            )
            break
    return ntpath.join(drive + "\\", *parts[:count])


def accumulate(db, key, changes):
    totals = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
    for r in changes:
        if max(r.added, r.removed) < 4096 and not r.unknown:
            continue
        k = (key, r.last // 3600 * 3600, area(r.path))
        v = totals[k]
        v[0] = min(v[0] or r.first, r.first)
        v[1] = max(v[1], r.last)
        v[2] += r.added
        v[3] += r.removed
        v[4] += int(r.unknown)
        v[5] += r.observations
    db.executemany(
        """INSERT INTO areas VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(drive,hour,name)
        DO UPDATE SET first=min(first,excluded.first),t=max(t,excluded.t),
        added=added+excluded.added,removed=removed+excluded.removed,
        unknown=unknown+excluded.unknown,observations=observations+excluded.observations""",
        [(*key, *v) for key, v in totals.items()],
    )


SCHEMA = """
CREATE TABLE IF NOT EXISTS areas(
 drive TEXT, hour INTEGER, name TEXT, first INTEGER, t INTEGER, added INTEGER,
 removed INTEGER, unknown INTEGER, observations INTEGER, PRIMARY KEY(drive,hour,name));
"""


def rollup_query(keys, start, end, needle):
    """Hourly totals for complete hours. Only count retained events within a partial hour."""
    marks = ",".join("?" for _ in keys)
    lo = (start + 3599) // 3600 * 3600
    hi = (end + 1) // 3600 * 3600
    sql = f"""WITH combined AS (
        SELECT drive,name,first,t,added,removed,unknown,observations FROM areas
        WHERE drive IN ({marks}) AND hour>=? AND hour<?
        UNION ALL
        SELECT drive,area_name(path),first,t,added,removed,unknown,observations FROM changes
        WHERE drive IN ({marks}) AND t BETWEEN ? AND ? AND (t<? OR t>=?)
    )
    SELECT substr(drive,1,1) AS letter, name, max(t) AS t,min(first) AS since,
        sum(added) AS added,sum(removed) AS removed, sum(added-removed) AS net,
        sum(unknown) AS unknown,sum(observations) AS observations,
        NULL as files FROM combined WHERE instr(lower(name),lower(?))>0 GROUP BY drive,name"""
    return sql, keys + [lo, hi] + keys + [start, end, lo, hi, needle]
