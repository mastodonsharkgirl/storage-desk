"""Small Windows adapters. No elevated service or filesystem driver required."""

import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import struct
import subprocess

# FILE_NOTIFY_EXTENDED_INFORMATION, before the variable-length UTF-16 name.
HEADER = struct.Struct("<II32xqqIIqqI")
CREATE, DELETE, MODIFY, OLD_NAME, NEW_NAME = range(1, 6)
# Compression and encryption change physical attribution, but length is still useful.
SKIP = 0x10 | 0x400 | 0x1000  # directory, reparse point, offline


def decode(buf, root):
    offset = 0
    while offset < len(buf):
        step, action, _, size, attrs, _, fid, _, length = HEADER.unpack_from(
            buf, offset
        )
        start = offset + HEADER.size
        if (
            start + length > len(buf)
            or length % 2
            or (step and step < HEADER.size + length)
        ):
            raise ValueError("invalid change buffer")
        if not attrs & SKIP and action in range(1, 6):
            name = buf[start : start + length].decode("utf-16-le", "replace")
            yield action, root + name, fid, size
        if not step:
            break
        offset += step


def kernel():
    return c.WinDLL("kernel32", use_last_error=True)


def volume(root):
    k = kernel()
    if k.GetDriveTypeW(root) != 3:
        return None
    fs = c.create_unicode_buffer(32)
    serial = w.DWORD()
    if not k.GetVolumeInformationW(root, None, 0, c.byref(serial), None, None, fs, 32):
        return None
    if fs.value != "NTFS":
        return None
    return f"{serial.value:08x}"


def read(root, ready):
    k = kernel()
    op = k.CreateFileW
    op.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    op.restype = w.HANDLE
    # FILE_LIST_DIRECTORY, all sharing, OPEN_EXISTING, BACKUP_SEMANTICS
    handle = op(root, 1, 7, None, 3, 0x02000000, None)
    if handle == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        notify = k.ReadDirectoryChangesExW
        notify.argtypes = [
            w.HANDLE,
            w.LPVOID,
            w.DWORD,
            w.BOOL,
            w.DWORD,
            c.POINTER(w.DWORD),
            w.LPVOID,
            w.LPVOID,
            w.DWORD,
        ]
        buf = c.create_string_buffer(256 * 1024)
        count = w.DWORD()
        ready()
        while True:
            # Name, size, last write. Extended records contain the file ID.
            if not notify(
                handle, buf, len(buf), True, 0x19, c.byref(count), None, None, 2
            ):
                raise c.WinError(c.get_last_error())
            if not count.value:
                yield None
            else:
                yield list(decode(buf.raw[: count.value], root))
    finally:
        k.CloseHandle(w.HANDLE(handle))


def notify(title, message):
    """Pass plain text only. Never interpolate paths or settings into shell code."""
    import winreg

    with winreg.CreateKey(
        winreg.HKEY_CURRENT_USER, r"Software\Classes\AppUserModelId\StorageDesk.Monitor"
    ) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "Storage Desk")
    ps = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    script = """
    $ErrorActionPreference = 'Stop'
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $title = [System.Security.SecurityElement]::Escape($env:SD_TITLE)
    $message = [System.Security.SecurityElement]::Escape($env:SD_TEXT)
    $xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text>' + $title + '</text><text>' + $message + '</text></binding></visual></toast>')
    $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
    $sender = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('StorageDesk.Monitor')
    $sender.Show($toast)
    Start-Sleep -Milliseconds 500
    if ($sender.get_Setting().ToString() -ne 'Enabled') {exit 5}
    """
    r = subprocess.run(
        [str(ps), "-NoProfile", "-NonInteractive", "-Command", script],
        creationflags=subprocess.CREATE_NO_WINDOW,
        capture_output=True,
        env={**os.environ, "SD_TITLE": title, "SD_TEXT": message},
        timeout=20,
    )
    return {0: "Sent to Windows", 5: "Notifications disabled"}.get(
        r.returncode, "Notification failed"
    )
