"""Event-driven directory change notifications for the live log watcher.

Uses the Win32 ``FindFirstChangeNotificationW`` API through ``ctypes`` to wake
the watcher when the log directory changes, such as a new rotated log file or a
closed/renamed file.

Windows may defer or coalesce size/last-write notifications for handles that
are still open, and the game keeps its active log open. The watcher therefore
combines this notifier with a fast active-log stat check and a bounded fallback
poll, so a missed notification can delay a line but never lose it.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

FILE_NOTIFY_CHANGE_FILE_NAME = 0x00000001
FILE_NOTIFY_CHANGE_SIZE = 0x00000008
FILE_NOTIFY_CHANGE_LAST_WRITE = 0x00000010
FILE_NOTIFY_CHANGE_CREATION = 0x00000040
DEFAULT_FILTER = (
    FILE_NOTIFY_CHANGE_FILE_NAME
    | FILE_NOTIFY_CHANGE_SIZE
    | FILE_NOTIFY_CHANGE_LAST_WRITE
    | FILE_NOTIFY_CHANGE_CREATION
)
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class DirectoryChangeNotifier:
    """Wait for a change in one directory without busy polling.

    ``supported`` is false on non-Windows platforms or if the API call fails;
    callers are expected to fall back to a timed sleep in that case.
    """

    def __init__(self, directory: Path, *, filter_flags: int = DEFAULT_FILTER):
        self.directory = Path(directory)
        self.supported = False
        self.error: str | None = None
        self._handle: int | None = None
        self._next = None
        self._close = None
        self._wait = None

        if os.name != "nt":
            self.error = "directory change notifications require Windows"
            return
        try:
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            find_first = kernel32.FindFirstChangeNotificationW
            find_first.argtypes = [wintypes.LPCWSTR, wintypes.BOOL, wintypes.DWORD]
            find_first.restype = wintypes.HANDLE
            find_next = kernel32.FindNextChangeNotification
            find_next.argtypes = [wintypes.HANDLE]
            find_next.restype = wintypes.BOOL
            find_close = kernel32.FindCloseChangeNotification
            find_close.argtypes = [wintypes.HANDLE]
            find_close.restype = wintypes.BOOL
            wait = kernel32.WaitForSingleObject
            wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            wait.restype = wintypes.DWORD
        except (AttributeError, OSError) as exc:
            self.error = f"kernel32 change-notification API unavailable: {exc}"
            return

        handle = find_first(str(self.directory), False, int(filter_flags))
        if not handle or handle in (INVALID_HANDLE_VALUE, -1):
            code = ctypes.get_last_error()
            self.error = (
                f"FindFirstChangeNotificationW failed ({code}): "
                f"{ctypes.FormatError(code).strip()}"
            )
            return
        self._handle = handle
        self._next = find_next
        self._close = find_close
        self._wait = wait
        self.supported = True

    def wait(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds; return True if the directory changed."""
        if not self.supported or self._handle is None or self._wait is None:
            return False
        milliseconds = max(
            0, min(int(round(max(0.0, float(timeout)) * 1000.0)), 0xFFFFFFFF)
        )
        result = self._wait(self._handle, milliseconds)
        if result == WAIT_OBJECT_0:
            # Re-arm immediately so a write during processing is not missed.
            if self._next is not None and not self._next(self._handle):
                code = ctypes.get_last_error()
                self.error = f"FindNextChangeNotification failed ({code})"
                self._close_handle()
            return True
        if result == WAIT_TIMEOUT:
            return False
        code = ctypes.get_last_error()
        self.error = f"WaitForSingleObject failed ({result}, {code})"
        self._close_handle()
        return False

    def _close_handle(self) -> None:
        if self._handle is not None and self._close is not None:
            self._close(self._handle)
        self._handle = None
        self.supported = False

    def close(self) -> None:
        self._close_handle()

    def __enter__(self) -> "DirectoryChangeNotifier":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
