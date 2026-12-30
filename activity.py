"""Sample process I/O independently of volume accounting. Never request write access."""

import ctypes as c
from ctypes import wintypes as w
import os
import time
import threading
import logging

import cleanup

SCHEMA = """
CREATE TABLE IF NOT EXISTS process_io(t INTEGER, name TEXT, written INTEGER);
CREATE INDEX IF NOT EXISTS process_time ON process_io(t);
CREATE TABLE IF NOT EXISTS file_owners(t INTEGER, path TEXT, process TEXT);
"""


def snapshot():
    if os.name != "nt":
        return {}
    k = c.WinDLL("kernel32", use_last_error=True)
    op = k.OpenProcess
    op.restype = w.HANDLE
    pids = (w.DWORD * 16384)()
    used = w.DWORD()
    result = {}
    if not k.K32EnumProcesses(pids, c.sizeof(pids), c.byref(used)):
        raise c.WinError(c.get_last_error())
    for pid in pids[: used.value // 4]:
        if pid in (0, os.getpid()):
            continue
        h = op(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        handle = w.HANDLE(h)
        try:
            counters = (c.c_ulonglong * 6)()
            times = (c.c_ulonglong * 4)()
            name = c.create_unicode_buffer(1024)
            n = w.DWORD(len(name))
            if (
                k.GetProcessIoCounters(handle, c.byref(counters))
                and k.GetProcessTimes(
                    handle, *[c.byref(times, i * 8) for i in range(4)]
                )
                and k.QueryFullProcessImageNameW(handle, 0, name, c.byref(n))
            ):
                result[(pid, times[0])] = (os.path.basename(name.value), counters[4])
        finally:
            k.CloseHandle(handle)
    return result


def differences(before, after):
    totals = {}
    for key, (name, n) in after.items():
        if key in before and before[key][0] == name and n > before[key][1]:
            totals[name] = totals.get(name, 0) + n - before[key][1]
    return sorted(totals.items(), key=lambda x: -x[1])


class UniqueProcess(c.Structure):
    _fields_ = [("pid", w.DWORD), ("started", w.FILETIME)]


class Info(c.Structure):
    _fields_ = [
        ("proc", UniqueProcess),
        ("app", c.c_wchar * 256),
        ("svc", c.c_wchar * 64),
        ("kind", w.DWORD),
        ("flags", w.DWORD),
        ("session", w.DWORD),
        ("restartable", w.BOOL),
    ]


def owners(path):
    """Ask Restart Manager which processes have this path in use. Query only."""
    if os.name != "nt":
        return []
    rm = c.WinDLL("rstrtmgr")
    handle = w.DWORD()
    key = c.create_unicode_buffer(33)
    if rm.RmStartSession(c.byref(handle), 0, key):
        return []
    try:
        resources = (w.LPCWSTR * 1)(path)
        if rm.RmRegisterResources(handle, 1, resources, 0, None, 0, None):
            return []
        reasons = w.DWORD()
        needed = w.UINT()
        count = w.UINT(32)
        data = (Info * 32)()
        if rm.RmGetList(
            handle, c.byref(needed), c.byref(count), data, c.byref(reasons)
        ):
            return []
        return [
            f"{p.app or p.svc or 'Process'} (PID {p.proc.pid})"
            for p in data[: count.value]
        ]
    finally:
        rm.RmEndSession(handle)


class Activity:
    def __init__(self, store, letters):
        self.store = store
        self.letters = letters
        self.last = 0
        self.error = ""
        self.pending = []
        self.signal = threading.Event()
        self.lock = threading.Lock()
        with store.connect() as db:
            db.executescript(SCHEMA)

    def consider(self, items):
        candidates = [r for r in items if r.size and r.added >= 2**20]
        if candidates:
            with self.lock:
                self.pending = sorted(
                    self.pending + candidates, key=lambda r: -r.added
                )[:6]
                self.signal.set()

    def sample_open_files(self):
        while True:
            self.signal.wait()
            with self.lock:
                self.signal.clear()
                items, self.pending = self.pending, []
            try:
                checks = 0
                rows = []
                for change in items:
                    if not cleanup.local(
                        change.path, self.letters
                    ) or not os.path.isfile(change.path):
                        continue
                    tick = int(time.time())
                    checks += 1
                    try:
                        rows.extend((tick, change.path, n) for n in owners(change.path))
                    except (OSError, AttributeError):
                        logging.exception("Open-file query")
                    if checks >= 4:
                        break
                if rows:
                    with self.store.connect() as db:
                        db.executemany("INSERT INTO file_owners VALUES(?,?,?)", rows)
            except Exception:
                logging.exception("Open-file sampler")
            time.sleep(8)

    def run(self):
        threading.Thread(target=self.sample_open_files, daemon=True).start()
        prev = {}
        while True:
            tick = int(time.time())
            try:
                after = snapshot()
                changes = differences(prev, after)
                prev = after
                with self.store.connect() as db:
                    db.executemany(
                        "INSERT INTO process_io VALUES(?,?,?)",
                        [(tick, n, b) for n, b in changes],
                    )
                    db.execute("DELETE FROM process_io WHERE t<?", (tick - 86400,))
                    db.execute("DELETE FROM file_owners WHERE t<?", (tick - 86400,))
                self.last = tick
                self.error = "" if after else "No process counters available"
            except Exception:
                self.error = "Could not sample Windows processes"
                logging.exception("Process sampler")
            time.sleep(30)

    def read(self):
        with self.store.connect() as db:
            recent = int(time.time()) - 900
            procs = [
                dict(r)
                for r in db.execute(
                    "SELECT name,sum(written) AS bytes,max(t) AS t FROM process_io WHERE t>=? GROUP BY name ORDER BY bytes DESC LIMIT 12",
                    (recent,),
                )
            ]
            paths = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM file_owners ORDER BY t DESC LIMIT 12"
                )
            ]
        return dict(last=self.last, error=self.error, programs=procs, paths=paths)
