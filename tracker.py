"""In-memory file sizes and short, bounded batches of observed changes."""

from collections import OrderedDict
from dataclasses import dataclass
import os
import threading
import time

import windows

MIB = 1024**2
# Write a batch early under pressure. Keep headroom for the next Windows buffer
# while the consumer is committing the previous one.
FLUSH_AT = 4096
MAX_PENDING = 65536
MAX_SMALL = 90000
MAX_LARGE = 350000


@dataclass
class Change:
    first: int
    last: int
    path: str
    added: int = 0
    removed: int = 0
    size: int = 0
    unknown: bool = False
    observations: int = 0

    def apply(self, now, delta, size):
        self.last = now
        self.size = size
        self.added += max(0, delta)
        self.removed += max(0, -delta)
        self.observations += 1


class Index:
    def __init__(self, root, private, wake=None):
        self.wake = wake
        self.root = root
        self.excluded = private.casefold().rstrip("\\") + "\\"
        self.lock = threading.Lock()
        self.large = {}
        self.small = OrderedDict()
        self.pending = {}
        self.renames = OrderedDict()
        self.phase = "Starting"
        self.watch = "Starting"
        self.skipped = self.scanned = self.gaps = 0
        self.last_gap = 0
        self.active = True

    def status(self):
        with self.lock:
            return dict(
                phase=self.phase,
                watch=self.watch,
                skipped=self.skipped,
                scanned=self.scanned,
                indexed=len(self.large),
                gaps=self.gaps,
                lastGap=self.last_gap,
            )

    def lost(self):
        self.gaps += 1
        self.last_gap = int(time.time())

    def remember(self, key, size):
        self.small.pop(key, None)
        self.large.pop(key, None)
        if size is None:
            return
        if size >= MIB and len(self.large) < MAX_LARGE:
            self.large[key] = size
        else:
            self.small[key] = size
            if len(self.small) > MAX_SMALL:
                self.small.popitem(last=False)

    def record(self, now, path, old, new):
        if old is None and new < MIB:
            return
        if old == new:
            return
        if path not in self.pending:
            if len(self.pending) >= MAX_PENDING:
                self.lost()
                return
            self.pending[path] = Change(now, now, path)
            if len(self.pending) == FLUSH_AT and self.wake is not None:
                self.wake.set()
        row = self.pending[path]
        row.unknown |= old is None
        row.apply(now, 0 if old is None else new - old, new)

    def events(self, batch, now):
        with self.lock:
            if batch is None:
                self.lost()
                self.renames.clear()
                return
            for action, path, fid, size in batch:
                key = path.casefold()
                if key.startswith(self.excluded) or size < 0:
                    continue
                old = self.large.get(key, self.small.get(key))
                if action == windows.OLD_NAME:
                    self.remember(key, None)
                    self.renames[fid] = (path, old, size)
                    if len(self.renames) > 1024:
                        self.renames.popitem(last=False)
                    continue
                if action == windows.NEW_NAME:
                    pair = self.renames.pop(fid, None)
                    if pair:
                        before, previous, length = pair
                        self.record(
                            now,
                            before,
                            previous if previous is not None else length,
                            size,
                        )
                    self.remember(key, size)
                    continue
                if action == windows.DELETE:
                    self.record(now, path, old if old is not None else size, 0)
                    self.remember(key, None)
                else:
                    if action == windows.CREATE:
                        old = 0
                    self.record(now, path, old, size)
                    self.remember(key, size)

    def drain(self):
        with self.lock:
            rows, self.pending = self.pending, {}
        return list(rows.values())

    def seed(self, path, size):
        key = path.casefold()
        with self.lock:
            if key not in self.large and key not in self.small:
                if len(self.large) < MAX_LARGE:
                    self.large[key] = size
                else:
                    self.skipped += 1

    def baseline(self):
        """One metadata walk per launch. Never enter junctions or online-only trees."""
        self.phase = "Indexing"
        # Keep the initial file walk at a lower scheduling priority than live events.
        try:
            k = windows.kernel()
            k.SetThreadPriority(windows.w.HANDLE(-2), -2)
        except (AttributeError, OSError):
            pass
        paths = [self.root]
        while paths and self.active:
            directory = paths.pop()
            try:
                with os.scandir(directory) as entries:
                    for e in entries:
                        if not self.active:
                            return
                        try:
                            info = e.stat(follow_symlinks=False)
                            if info.st_file_attributes & (0x400 | 0x1000):
                                continue
                            if info.st_file_attributes & 0x10:
                                if e.path.casefold() + "\\" != self.excluded:
                                    if directory == self.root and e.name.lower() in (
                                        "windows",
                                        "program files",
                                        "program files (x86)",
                                    ):
                                        paths.insert(0, e.path)
                                    else:
                                        paths.append(e.path)
                            else:
                                self.scanned += 1
                                if info.st_size >= MIB:
                                    self.seed(e.path, info.st_size)
                                if self.scanned % 10000 == 0:
                                    time.sleep(0.04)
                        except OSError:
                            self.skipped += 1
            except OSError:
                self.skipped += 1
        self.phase = "Ready"

    def listen(self):
        def ready():
            self.watch = "Watching"

        while self.active:
            try:
                for batch in windows.read(self.root, ready):
                    if not self.active:
                        return
                    self.events(batch, int(time.time()))
            except (AttributeError, OSError, ValueError) as exc:
                self.watch = "Retrying Windows watcher (%s)" % getattr(
                    exc, "winerror", "error"
                )
                with self.lock:
                    self.lost()
                time.sleep(20)

    def probe(self):
        # Paging and hibernation files may grow without a normal size notification.
        for name in ("pagefile.sys", "swapfile.sys", "hiberfil.sys"):
            path = self.root + name
            try:
                info = os.stat(path, follow_symlinks=False)
                if not info.st_file_attributes & windows.SKIP:
                    self.events(
                        [(windows.MODIFY, path, 0, info.st_size)], int(time.time())
                    )
            except OSError:
                pass
