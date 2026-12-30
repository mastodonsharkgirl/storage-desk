"""Size a narrow allowlist of regenerable caches. Never delete files."""

import ctypes
import worktrees
import os
from pathlib import Path
import re
import time

BLOCKED = re.compile(
    r"(?i)(recovery|backups?|safety|archive|evidence|footage|originals|camera roll|personal vault|onedrive|\.git\\)"
)
MIB = 1024**2


def local(path, letters):
    """Refuse UNC, device paths, traversals, junctions and offline trees."""
    p = Path(path)
    if not p.is_absolute() or ".." in p.parts:
        return False
    if os.name == "nt" and (
        p.drive.upper() not in {d.upper() + ":" for d in letters} or ":" in str(p)[2:]
    ):
        return False
    try:
        for node in (*reversed(p.parents), p):
            st = node.lstat()
            if node.is_symlink() or getattr(st, "st_file_attributes", 0) & (
                0x400 | 0x1000 | 0x40000 | 0x400000
            ):
                return False
    except OSError:
        return False
    return True


def allocated(path, st):
    if os.name != "nt":
        return getattr(st, "st_blocks", 0) * 512
    k = ctypes.windll.kernel32
    high = ctypes.c_uint32()
    low = k.GetCompressedFileSizeW(str(path), ctypes.byref(high)) & 0xFFFFFFFF
    if low == 0xFFFFFFFF:
        raise OSError("Allocation size unavailable")
    return high.value * 2**32 + low


def measure(path, now):
    pending = [Path(path)]
    size = count = skipped = newest = shared = 0
    while pending:
        root = pending.pop()
        try:
            with os.scandir(root) as entries:
                for e in entries:
                    try:
                        st = e.stat(follow_symlinks=False)
                        if (
                            e.is_symlink()
                            or getattr(st, "st_file_attributes", 0) & 0x441400
                        ):
                            skipped += 1
                            continue
                        if e.is_dir(follow_symlinks=False):
                            pending.append(Path(e.path))
                            continue
                        if not e.is_file(follow_symlinks=False):
                            continue
                        # Windows directory listings omit the link count.
                        s = os.stat(e.path, follow_symlinks=False)
                        newest = max(
                            newest, int(s.st_mtime), int(getattr(s, "st_birthtime", 0))
                        )
                        if s.st_nlink != 1:
                            shared += 1
                            continue
                        size += allocated(e.path, s)
                        count += 1
                    except OSError:
                        skipped += 1
        except OSError:
            skipped += 1
    return dict(
        bytes=size,
        files=count,
        skipped=skipped,
        shared=shared,
        modified=newest,
        cold=bool(newest and now - newest >= 86400 and not skipped),
    )


def candidates(roots, trees):
    home = Path.home()
    localapp = Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local"))
    # Never include application data, broad temp folders, dependencies or model hubs.
    for name, folder, low in [
        ("npm package cache", localapp / "npm-cache/_cacache", True),
        ("pip downloads", localapp / "pip/cache/http-v2", True),
        ("pip wheels", localapp / "pip/cache/wheels", True),
        ("NuGet HTTP cache", localapp / "NuGet/v3-cache", True),
        ("Electron downloads", localapp / "electron/Cache", True),
        ("Node headers", localapp / "node-gyp/Cache", False),
        ("One-off npm tools", localapp / "npm-cache/_npx", False),
        ("Gradle dependencies and builds", home / ".gradle/caches", False),
        ("Bun package store", home / ".bun/install/cache", False),
        ("uv shared cache", localapp / "uv/cache", False),
        ("Crash diagnostics", localapp / "CrashDumps", False),
        ("Codex runtime cache", home / ".codex/cache", False),
    ]:
        yield name, folder, low
    locations = {Path(p) for p in roots if isinstance(p, str)}
    for r in trees:
        p = Path(r["path"])
        for d in ["", "web", "frontend", "apps/web", "client", "app"]:
            locations.add(p / d / ".next/cache")
        for f in r.get("folders", []):
            q = Path(f["path"])
            if q.name.lower() == ".next":
                locations.add(q / "cache")
    for p in sorted(locations):
        if p.name.lower() == "_cacache":
            yield "npm package cache", p, True
        if p.name.lower() == "cache" and p.parent.name.lower() == ".next":
            for k in ["webpack", "swc", "turbopack"]:
                yield "Next.js " + k + " build cache", p / k, True
        if p.name.lower() == ".cache" and p.parent.name.lower() == "node_modules":
            yield "Local build cache", p, False


def guard(name, p, item, low):
    if item["shared"] or item["skipped"]:
        return "review", "Shared files or incomplete coverage. Check separately."
    if name.startswith("Next.js") or any(
        (parent / ".git").exists() for parent in (p, *p.parents)
    ):
        code, names = worktrees.git(p, "ls-files", "--cached", "-z", "--", ".")
        if code:
            return "review", "Unable to verify the Git index. Keep until reviewed."
        if names:
            return (
                "protected",
                f"Git tracks {len(names.rstrip(chr(0)).split(chr(0)))} entries here. Clearing this folder changes the checkout.",
            )
    if low and item["cold"]:
        return (
            "low",
            "Rebuildable, no new or modified files in 24 hours. Close related tools first.",
        )
    return "review", "Recently touched or may contain tools. Review separately."


def scan(letters, roots=(), trees=(), protected=(), progress=None, shortlist=()):
    now = int(time.time())
    seen = [str(x).casefold().rstrip("\\") + "\\" for x in protected]
    items = []
    for name, p, low in candidates(roots, trees):
        key = str(p).casefold() + "\\"
        if BLOCKED.search(str(p)) or any(
            key.startswith(a) or a.startswith(key) for a in seen
        ):
            continue
        if any(
            key.startswith(str(x).casefold().rstrip("\\") + "\\") for x in protected
        ):
            continue
        if not local(p, letters) or not p.is_dir():
            continue
        if progress:
            progress("Measuring " + name)
        seen.append(key)
        item = measure(p, now)
        if item["bytes"] > 0 or item["shared"]:
            tier, reason = guard(name, p, item, low)
            items.append(
                dict(
                    item,
                    name=name,
                    path=str(p),
                    drive=p.drive[:1].upper(),
                    tier=tier,
                    reason=reason,
                )
            )
    for row in shortlist:
        key = row["path"].casefold().rstrip("\\") + "\\"
        if any(key.startswith(a) or a.startswith(key) for a in seen) or BLOCKED.search(
            key
        ):
            continue
        if any(
            key.startswith(str(x).casefold().rstrip("\\") + "\\") for x in protected
        ):
            continue
        if row["bytes"] > 0 and local(row["path"], letters):
            p = Path(row["path"])
            if p.name not in ("__pycache__", ".pytest_cache"):
                continue
            try:
                fresh = worktrees.inspect_cache(p, now)
            except OSError:
                continue
            if not fresh:
                continue
            code, tracked = worktrees.git(p, "ls-files", "--cached", "-z", "--", ".")
            if code or tracked:
                continue
            row = dict(row, **fresh)
            seen.append(key)
            items.append(
                dict(
                    row,
                    tier="low",
                    reason="Untracked cache files at least 7 days old from the worktree scan. Count includes qualifying files only. Recheck before clearing.",
                )
            )
    return dict(
        finished=int(time.time()), items=sorted(items, key=lambda i: -i["bytes"])
    )
