"""Local calendar digests and a conservative multi-day free-space trend."""

from datetime import date, datetime, timedelta
import statistics
import time

from history import DAY, GB, config
import areas


def midnight(day):
    return int(datetime.combine(day, datetime.min.time()).timestamp())


def forecast(series, critical):
    """Compare complete 24-hour windows, ignoring poorly covered and stale ones."""
    rates = []
    if series:
        end = series[-1][0]
        for i in range(14):
            lo = end - (i + 1) * DAY
            window = [r for r in series if lo <= r[0] <= lo + DAY]
            if len(window) < 2 or window[-1][0] - window[0][0] < 23 * 3600:
                continue
            if (
                sum(min(60, b[0] - a[0]) for a, b in zip(window, window[1:]))
                < 18 * 3600
            ):
                continue
            rate = (window[0][1] - window[-1][1]) * DAY / (window[-1][0] - window[0][0])
            rates.append(rate)
    info = dict(
        days=len(rates),
        daily=None,
        untilLow=None,
        untilZero=None,
        critical=critical,
        state="Collecting",
    )
    if len(rates) < 3:
        return info
    median = statistics.median(rates)
    info["daily"] = round(median)
    if median < 1_000_000 or sum(r > 0 for r in rates) < len(rates) * 2 / 3:
        info["state"] = "No sustained decline"
    else:
        free = series[-1][1]
        info.update(
            state="Estimated",
            untilLow=round(max(0, free - critical * GB) / median, 1),
            untilZero=round(free / median, 1),
        )
    return info


def summary(db, letter, key, start, stop):
    readings = list(
        db.execute(
            "SELECT t,free FROM samples WHERE drive=? AND t>=? AND t<? ORDER BY t",
            (key, start, stop),
        )
    )
    if not readings:
        return dict(letter=letter, count=0)
    first, last = readings[0], readings[-1]
    covered = sum(min(60, b[0] - a[0]) for a, b in zip(readings, readings[1:]))
    db.create_function("area_name", 1, areas.area, deterministic=True)
    query, args = areas.rollup_query([key], start, stop - 1, "")
    folders = [dict(r) for r in db.execute(query + " ORDER BY net DESC", args)]
    issues = db.execute(
        "SELECT count(*) FROM issues WHERE drive=? AND t>=? AND t<?", (key, start, stop)
    ).fetchone()[0]
    return dict(
        letter=letter,
        count=len(readings),
        first=first[0],
        last=last[0],
        free=last[1],
        before=first[1],
        covered=covered,
        used=first[1] - last[1],
        minimum=min(x[1] for x in readings),
        issues=issues,
        grew=[f for f in folders if f["net"] > 0][:8],
        shrank=[f for f in reversed(folders) if f["net"] < 0][:5],
    )


def read(store, keys, offset=0, now=None):
    if not 0 <= offset <= 29:
        raise ValueError
    now = now or int(time.time())
    selected = datetime.fromtimestamp(now).date() - timedelta(days=offset)
    start = midnight(selected)
    stop = min(now + 1, midnight(selected + timedelta(days=1)))
    items = []
    with store.connect() as db:
        db.execute("BEGIN")
        cfg = config(db)
        for letter, key in keys.items():
            item = summary(db, letter, key, start, stop)
            series = list(
                db.execute(
                    "SELECT t,free FROM samples WHERE drive=? AND t>=? ORDER BY t",
                    (key, now - 15 * DAY),
                )
            )
            trend = forecast(series, cfg["critical"])
            if not series or now - series[-1][0] > 120:
                trend.update(state="Offline", untilLow=None, untilZero=None)
            item["forecast"] = trend
            items.append(item)
    return dict(date=selected.isoformat(), offset=offset, drives=items, asof=now)


def save_previous(store, keys, now):
    """At midnight or on resume, archive yesterday locally. Keep a rolling month."""
    folder = store.folder / "Daily"
    folder.mkdir(exist_ok=True)
    today = datetime.fromtimestamp(now).date()
    for path in folder.glob("????-??-??.md"):
        try:
            day = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if (today - day).days >= 30 and not path.is_symlink() and path.is_file():
            with path.open("rb") as stream:
                own = stream.readline().strip() == b"<!-- storage-desk-daily -->"
            if own:
                path.unlink()
    path = folder / ((today - timedelta(days=1)).isoformat() + ".md")
    if path.exists():
        return
    report = read(store, keys, 1, now)
    if not any(x["count"] for x in report["drives"]):
        return
    lines = [
        "<!-- storage-desk-daily -->",
        "# Storage Desk daily summary · " + report["date"],
        "",
        "Windows capacity and observed folder changes use different measurements. Coverage excludes long gaps. Partial hours use retained detail.",
        "",
    ]
    for d in report["drives"]:
        lines.extend(["## Drive " + d["letter"], ""])
        if not d["count"]:
            lines.append("No readings.")
            continue
        lines.extend(
            [
                f"{d['covered'] / 3600:.1f} hours observed. Free space went from {d['before'] / GB:.2f} to {d['free'] / GB:.2f} GB. Recorded event gaps {d['issues']}.",
                "",
            ]
        )
        for r in d["grew"] + d["shrank"]:
            safe = r["name"].replace(chr(96), "'").replace("\n", " ")
            lines.append(f"- {r['net'] / 1e6:+.1f} MB in {chr(96)}{safe}{chr(96)}")
        lines.append("")
    with path.open("x", encoding="utf8") as f:
        f.write("\n".join(lines))
