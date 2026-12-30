"""Read-only worktree and development checkout inventory.

Never execute repository hooks or run cleanup commands. Inventory is a point-in-time
observation. No status is an authorization to remove a checkout or its files.
"""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

GENERATED = {
    "node_modules": "Dependencies",
    ".venv": "Environment",
    ".next": "Framework build",
    ".nuxt": "Framework build",
    ".svelte-kit": "Framework build",
    ".turbo": "Build cache",
    ".vite": "Build cache",
    ".pytest_cache": "Test cache",
    ".mypy_cache": "Type cache",
    ".ruff_cache": "Lint cache",
    "__pycache__": "Bytecode",
}
NAMES = {"worktrees", ".worktrees", "git-worktrees", "codex-worktrees"}
PRUNE = set(GENERATED) | {
    ".git",
    "venv",
    "dist",
    "build",
    "site-packages",
    "vendor",
    "target",
    "cache",
    ".cache",
    "__macosx",
}
RECENT = 7 * 86400
COMPARE_MIN = 64 * 1024


def blocked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & (0x400 | 0x1000 | 0x40000 | 0x400000)
    )


def key(path):
    return os.path.normcase(os.path.normpath(str(path)))


def allowed(path, volumes):
    path = Path(os.path.abspath(path))
    if path.drive.casefold() not in volumes:
        return False
    try:
        return all(not blocked(p.lstat()) for p in [*reversed(path.parents), path])
    except OSError:
        return False


def default_roots():
    home = Path.home()
    roots = [
        home / ".codex" / "worktrees",
        home / "Documents",
        home / "source" / "repos",
        home / "Projects",
    ]
    if os.name == "nt":
        for letter in ("C", "D"):
            base = Path(letter + ":\\")
            try:
                with os.scandir(base) as it:
                    for e in it:
                        if not e.is_dir(follow_symlinks=False) or blocked(
                            e.stat(follow_symlinks=False)
                        ):
                            continue
                        if e.name.casefold() in NAMES:
                            roots.append(Path(e.path))
                        elif not re.search(
                            "recovery|backup|restore|windows|system volume|recycle",
                            e.name,
                            re.I,
                        ):
                            for name in ("worktrees", ".worktrees"):
                                p = Path(e.path) / name
                                if p.is_dir():
                                    roots.append(p)
                            if (Path(e.path) / ".git").is_file():
                                roots.append(Path(e.path))
            except OSError:
                continue
    return list(dict.fromkeys(str(r) for r in roots if r.is_dir()))


def git(path, *args):
    # Disable optional index refresh, external tools and prompts. Never emit stderr,
    # as repository diagnostics may include private or unrelated configuration.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    cmd = [
        "git",
        "--no-optional-locks",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=",
        "-c",
        "core.untrackedCache=false",
        "-c",
        "maintenance.auto=false",
        "-c",
        "submodule.recurse=false",
        "-C",
        str(path),
        *args,
    ]
    try:
        p = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=35,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return p.returncode, p.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""


def metadata(path, volumes):
    marker = path / ".git"
    if not allowed(marker, volumes):
        return None
    if marker.is_dir():
        return marker
    try:
        if marker.stat().st_size > 4096:
            return None
        data = marker.read_text("utf-8").strip()
        if not data.startswith("gitdir: "):
            return None
        admin = Path(os.path.abspath(path / data[8:]))
        common = admin.parent.parent
        if (
            admin.parent.name != "worktrees"
            or common.name != ".git"
            or not allowed(admin, volumes)
        ):
            return None
        link = admin / "commondir"
        if (
            not allowed(link, volumes)
            or link.stat().st_size > 4096
            or key(admin / link.read_text("utf-8").strip()) != key(common)
        ):
            return None
        return common
    except (OSError, ValueError):
        return None


def registry(common):
    code, raw = git(common.parent, "worktree", "list", "--porcelain", "-z")
    if code:
        return {}
    records = {}
    for group in raw.split("\0\0"):
        fields = {}
        for line in group.split("\0"):
            k, _, v = line.partition(" ")
            fields[k] = v
        if "worktree" in fields:
            records[key(fields["worktree"])] = fields
    return records


def discover(roots, volumes, errors):
    """Look for linked checkouts and named worktree stores, not every project."""
    out = {}
    visited = set()
    todo = [(Path(r), 0, False) for r in roots]
    while todo:
        p, depth, child = todo.pop()
        if key(p) in visited or not allowed(p, volumes):
            continue
        visited.add(key(p))
        if len(visited) > 25000:
            errors.append("Directory discovery limit reached")
            break
        store = p.name.casefold() in NAMES
        try:
            with os.scandir(p) as entries:
                dirs = []
                marker = None
                populated = False
                for e in entries:
                    name = e.name.casefold()
                    if name == ".git":
                        marker = (
                            "directory" if e.is_dir(follow_symlinks=False) else "file"
                        )
                    if name != ".codex-worktree-name":
                        populated = True
                    if (
                        e.is_dir(follow_symlinks=False)
                        and name not in PRUNE
                        and not blocked(e.stat(follow_symlinks=False))
                    ):
                        dirs.append(Path(e.path))
            if marker == "file" or (marker == "directory" and (child or depth == 0)):
                out[key(p)] = p
                continue
            if child:
                if not populated:
                    continue
                # Some tools nest one or more checkouts beneath an opaque slot.
                nested = [
                    d
                    for d in dirs
                    if (d / ".git").exists()
                    or (d / "package.json").is_file()
                    or (d / "node_modules").is_dir()
                ]
                if (
                    nested
                    and not (p / "package.json").is_file()
                    and not (p / "node_modules").is_dir()
                ):
                    for d in nested:
                        out[key(d)] = d
                else:
                    out[key(p)] = p
                continue
            for d in dirs:
                if re.search(r"backup|recovery|restore-check|archive", d.name, re.I):
                    continue
                if store or d.name.casefold() in NAMES or depth < 3:
                    todo.append((d, depth + 1, store))
        except OSError:
            errors.append("Could not inspect " + str(p))
    return out


def state(p, common, records):
    result = dict(
        repo=str(common.parent) if common else "",
        main=None,
        locked=None,
        branch="",
        head="",
        merged=None,
        dirty=None,
        untracked=None,
        ignored=None,
    )
    if not common:
        return result
    rec = records.get(key(p))
    if not rec:
        return result
    result.update(
        main=key(common.parent) == key(p),
        locked="locked" in rec,
        branch=rec.get("branch", "").removeprefix("refs/heads/") or "Detached",
        head=rec.get("HEAD", ""),
    )
    main = records.get(key(common.parent), {}).get("HEAD", "")
    if re.fullmatch("[0-9a-f]{40,64}", main) and result["head"]:
        code, _ = git(p, "merge-base", "--is-ancestor", "HEAD", main)
        if code in (0, 1):
            result["merged"] = not code
    if "prunable" in rec:
        return result
    # Disable configured clean/process filters rather than invoking project tools.
    code, names = git(
        p,
        "config",
        "--name-only",
        "--get-regexp",
        r"^filter\..*\.(clean|process|required)$",
    )
    if code not in (0, 1):
        return result
    opts = []
    for name in names.splitlines():
        if not re.fullmatch(r"filter\.[\w.-]+\.(clean|process|required)", name):
            return result
        opts.extend(["-c", name + ("=false" if name.endswith(".required") else "=")])
    code, raw = git(
        p,
        *opts,
        "status",
        "--porcelain=v1",
        "-z",
        "--no-renames",
        "--untracked-files=normal",
        "--ignored=matching",
        "--ignore-submodules=none",
    )
    if not code:
        entries = [s for s in raw.split("\0") if s]
        result.update(
            dirty=any(not s.startswith("!! ") for s in entries),
            untracked=sum(s.startswith("?? ") for s in entries),
            ignored=sum(s.startswith("!! ") for s in entries),
        )
    return result


def classify(item):
    reasons = []
    if item["main"]:
        reasons.append("Primary checkout")
    if item["locked"]:
        reasons.append("Locked")
    if item["dirty"]:
        reasons.append("Local changes or untracked files")
    if item.get("ignored"):
        reasons.append("Ignored paths require separate review")
    if item.get("trackedGenerated"):
        reasons.append("Git tracks files inside generated folders")
    if item["merged"] is False:
        reasons.append("Commits outside the primary checkout's HEAD")
    if item["recent"]:
        reasons.append("Activity within seven days")
    uncertain = item["skipped"] or any(
        item[k] is None for k in ("main", "locked", "dirty", "merged")
    )
    if uncertain:
        reasons.append("Incomplete file or Git checks")
    if item["sharedLinks"]:
        reasons.append("Shared links excluded from totals")
    status = (
        "protected"
        if any(
            (
                item["main"],
                item["locked"],
                item["dirty"],
                item["merged"] is False,
                item["recent"],
            )
        )
        else "unknown"
        if uncertain
        else "review"
    )
    item.update(
        status=status,
        reason=" · ".join(reasons)
        or "Older clean checkout · verify ignored files and current use before acting",
    )


def lockfile(folder, root):
    """A lockfile is a recovery lead, not proof of a reproducible build."""
    start = Path(folder)
    if start.name.casefold() != "node_modules" or Path(root) not in start.parents:
        return ""
    for parent in start.parents:
        for name in (
            "package-lock.json",
            "pnpm-lock.yaml",
            "yarn.lock",
            "bun.lock",
            "bun.lockb",
            "npm-shrinkwrap.json",
        ):
            try:
                file = parent / name
                s = file.lstat()
                if stat.S_ISREG(s.st_mode) and not blocked(s) and s.st_size:
                    return str(file)
            except OSError:
                continue
        if parent == Path(root):
            break
    return ""


def mark_tracked(info):
    """A folder name is not evidence of disposal safety. Check index membership."""
    folders = info["folders"]
    info["trackedGenerated"] = 0
    for folder in folders:
        folder["tracked"] = None
    if not folders or info["dirty"] is None:
        return
    root = info["path"]
    code, raw = git(root, "ls-files", "--cached", "-z")
    if code:
        return
    names = {key(os.path.join(root, n)) for n in raw.split("\0") if n}
    # Index each parent once instead of walking a large Git index per cache.
    parents = set()
    for name in names:
        directory = os.path.dirname(name)
        while directory and directory != key(root) and directory not in parents:
            parents.add(directory)
            directory = os.path.dirname(directory)
    for folder in folders:
        name = key(folder["path"])
        folder["tracked"] = name in parents or name in names
        if folder["tracked"]:
            info["trackedGenerated"] += folder["bytes"]


def cache_shortlist(items, now=None):
    """Whole stale, untracked cache folders with an identifiable regeneration path.

    Dependencies, environments, framework builds and unknown contents are held back.
    Never use this historical metadata as a substitute for a fresh preflight.
    """
    now = int(time.time()) if now is None else now
    result = []
    for item in items:
        if item["recent"] or item["locked"] is not False or item["dirty"] is None:
            continue
        for folder in item["folders"]:
            if folder.get("tracked") is not False or folder["kind"] not in {
                "Bytecode",
                "Test cache",
            }:
                continue
            path = Path(folder["path"])
            if any(
                n.lower()
                in {
                    "node_modules",
                    "site-packages",
                    "dist-packages",
                    ".next",
                    "venv",
                    "virtualenv",
                    "vendor",
                    "__pypackages__",
                }
                or "venv" in n.lower()
                for n in path.parts
            ):
                continue
            try:
                candidate = inspect_cache(path, now)
            except (OSError, ValueError):
                continue
            if candidate:
                result.append(
                    dict(
                        path=str(path),
                        drive=item["drive"],
                        name=folder["kind"],
                        **candidate,
                    )
                )
    return sorted(result, key=lambda row: -row["bytes"])


def inspect_cache(path, now):
    if not allowed(path, {path.drive.casefold()}):
        return None
    total = count = latest = 0
    todo = [path]
    while todo:
        base = todo.pop()
        with os.scandir(base) as entries:
            for e in entries:
                file = Path(e.path)
                s = file.lstat()
                if blocked(s) or s.st_mtime > now - RECENT:
                    return None
                rel = file.relative_to(path).as_posix()
                if stat.S_ISDIR(s.st_mode):
                    if path.name != ".pytest_cache" or rel not in {"v", "v/cache"}:
                        return None
                    todo.append(file)
                    continue
                if (
                    not stat.S_ISREG(s.st_mode)
                    or s.st_nlink != 1
                    or getattr(s, "st_file_attributes", 0) & (0x200 | 0x800)
                ):
                    return None
                if path.name == "__pycache__":
                    if not re.fullmatch(r"[^.]+\.(?:cpython|pypy)-[^/]+\.pyc", e.name):
                        return None
                    src = (path.parent / (e.name.split(".", 1)[0] + ".py")).lstat()
                    if blocked(src) or not stat.S_ISREG(src.st_mode):
                        return None
                elif path.name == ".pytest_cache":
                    if rel not in {
                        ".gitignore",
                        "CACHEDIR.TAG",
                        "README.md",
                        "v/cache/lastfailed",
                        "v/cache/nodeids",
                        "v/cache/stepwise",
                    }:
                        return None
                else:
                    return None
                total += s.st_size
                count += 1
                latest = max(latest, int(s.st_mtime))
    if total:
        return dict(bytes=total, files=count, modified=latest)
    return None


def measure(p, info, other, now, compare):
    latest = 0
    sizes = defaultdict(int)
    seen = {}
    count = total = skipped = links = 0
    stack = [(str(p), None)]
    while stack:
        parent, bucket = stack.pop()
        try:
            with os.scandir(parent) as entries:
                for e in entries:
                    try:
                        s = e.stat(follow_symlinks=False)
                        if blocked(s):
                            skipped += 1
                            continue
                        if e.name == ".git":
                            continue
                        latest = max(latest, s.st_mtime)
                        if stat.S_ISDIR(s.st_mode):
                            if key(e.path) in other:
                                continue
                            kind = GENERATED.get(e.name.casefold())
                            stack.append(
                                (e.path, bucket or ((e.path, kind) if kind else None))
                            )
                            continue
                        if not stat.S_ISREG(s.st_mode) or not s.st_size:
                            continue
                        if not s.st_nlink:
                            s = os.lstat(e.path)
                        if blocked(s) or s.st_nlink != 1:
                            links += 1
                            continue
                        count += 1
                        total += s.st_size
                        if bucket:
                            sizes[bucket] += s.st_size
                        if compare and s.st_size >= COMPARE_MIN:
                            seen[(e.path[len(str(p)) + 1 :], s.st_size)] = 1
                    except OSError:
                        skipped += 1
        except OSError:
            skipped += 1
    folders = [
        dict(path=k[0], kind=k[1], bytes=n, lockfile=lockfile(k[0], p))
        for k, n in sorted(sizes.items(), key=lambda kv: -kv[1])
    ]
    info.update(
        path=str(p),
        drive=p.drive[:1].upper(),
        modified=int(latest),
        recent=latest > now - RECENT,
        bytes=total,
        files=count,
        sharedLinks=links,
        skipped=skipped,
        generated=sum(sizes.values()),
        folders=folders,
        folderCount=len(folders),
    )
    mark_tracked(info)
    info["folders"] = folders[:60]
    classify(info)
    return info, seen


def scan(roots=None, progress=None):
    now = int(time.time())
    roots = (
        default_roots() if roots is None else [str(Path(p).absolute()) for p in roots]
    )
    volumes = {Path(r).drive.casefold() for r in roots}
    errors = []
    if progress:
        progress("Finding worktree stores and Git registrations")
    candidates = discover(roots, volumes, errors)
    repos = {}
    meta = {}
    for k, p in list(candidates.items()):
        common = metadata(p, volumes)
        meta[k] = common
        if common and key(common) not in repos:
            records = registry(common)
            repos[key(common)] = records
            for name, row in records.items():
                linked = Path(row["worktree"])
                if (
                    name in candidates
                    or name == key(common.parent)
                    or not allowed(linked, volumes)
                ):
                    continue
                if metadata(linked, volumes) == common:
                    candidates[name] = linked
                    meta[name] = common
    items = []
    groups = defaultdict(list)
    matches = defaultdict(lambda: defaultdict(int))

    def job(k, p):
        common = meta[k]
        records = repos.get(key(common), {})
        return measure(p, state(p, common, records), candidates, now, len(records) > 1)

    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {pool.submit(job, k, p): k for k, p in candidates.items()}
        for f in as_completed(jobs):
            try:
                item, found = f.result()
                items.append(item)
                if item["repo"]:
                    groups[item["repo"]].append(item["path"])
                    for pair in found:
                        matches[item["repo"]][pair] += 1
                if progress:
                    progress(f"Measured {len(items)} of {len(candidates)} worktrees")
            except (OSError, ValueError) as e:
                errors.append(
                    f"Could not measure {candidates[jobs[f]]} ({type(e).__name__})"
                )
    comparisons = []
    for repo, paths in groups.items():
        if len(paths) < 2:
            continue
        pairs = [(size, n) for (_, size), n in matches[repo].items() if n > 1]
        comparisons.append(
            dict(
                repo=repo,
                paths=sorted(paths),
                shared=len(pairs),
                files=sum(n - 1 for _, n in pairs),
                bytes=sum(size * (n - 1) for size, n in pairs),
            )
        )
    return dict(
        timestamp=int(time.time()),
        items=sorted(items, key=lambda i: -i["bytes"]),
        comparisons=sorted(comparisons, key=lambda g: -g["bytes"]),
        shortlist=cache_shortlist(items, now),
        errors=errors[:50],
        roots=roots,
        incomplete=bool(errors)
        or any(i["skipped"] or i["dirty"] is None for i in items),
        comparisonMin=COMPARE_MIN,
    )


if __name__ == "__main__":
    folder = Path(os.environ["LOCALAPPDATA"]) / "Storage Desk" / "Monitor"
    folder.mkdir(parents=True, exist_ok=True)
    report = scan(progress=lambda s: print(s, flush=True))
    tmp = folder / f"worktrees-{os.getpid()}.tmp"
    tmp.write_text(json.dumps(report, ensure_ascii=True), encoding="utf-8")
    tmp.replace(folder / "worktrees.json")
