"""Read-only external monitors: client process, window and log file state."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .util import iso_utc, utc_now

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def _filetime_to_datetime(value: FILETIME) -> datetime:
    ticks = (value.dwHighDateTime << 32) | value.dwLowDateTime
    # 100 ns intervals since 1601-01-01.
    seconds = ticks / 10_000_000 - 11644473600
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


class ProcessMonitor:
    def __init__(self, executable_names: tuple[str, ...] = ("tanksblitz.exe",)):
        self.executable_names = {name.lower() for name in executable_names}
        self.supported = True
        try:
            self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._configure_ctypes()
        except (AttributeError, OSError):
            self.supported = False

    def _configure_ctypes(self) -> None:
        kernel32 = self._kernel32
        user32 = self._user32
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
        ]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

    def sample(self) -> dict[str, Any]:
        if not self.supported:
            return {
                "supported": False,
                "running": None,
                "processes": [],
                "sampled_at": iso_utc(utc_now()),
                "reason": "not_windows",
            }
        processes = self._snapshot_processes()
        matched = [item for item in processes if item["exe"].lower() in self.executable_names]
        windows = self._windows_for_pids({item["pid"] for item in matched}) if matched else {}
        for item in matched:
            item["windows"] = windows.get(item["pid"], [])
            item["started_at"] = self._process_start(item["pid"])
        return {
            "supported": True,
            "running": bool(matched),
            "processes": matched,
            "sampled_at": iso_utc(utc_now()),
        }

    def _snapshot_processes(self) -> list[dict[str, Any]]:
        snapshot = self._kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snapshot == INVALID_HANDLE_VALUE or snapshot is None:
            return []
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        rows: list[dict[str, Any]] = []
        try:
            if not self._kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                return rows
            while True:
                rows.append(
                    {
                        "pid": int(entry.th32ProcessID),
                        "parent_pid": int(entry.th32ParentProcessID),
                        "exe": entry.szExeFile,
                        "threads": int(entry.cntThreads),
                    }
                )
                if not self._kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
        finally:
            self._kernel32.CloseHandle(snapshot)
        return rows

    def _windows_for_pids(self, pids: set[int]) -> dict[int, list[str]]:
        result: dict[int, list[str]] = {}
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd, _lparam):  # type: ignore[no-untyped-def]
            try:
                if not self._user32.IsWindowVisible(hwnd):
                    return True
                pid = wintypes.DWORD()
                self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if int(pid.value) not in pids:
                    return True
                length = self._user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buffer = ctypes.create_unicode_buffer(length + 1)
                self._user32.GetWindowTextW(hwnd, buffer, length + 1)
                title = buffer.value.strip()
                if title:
                    result.setdefault(int(pid.value), []).append(title)
            except Exception:
                return True
            return True

        self._user32.EnumWindows(callback_type(callback), 0)
        return result

    def _process_start(self, pid: int) -> str | None:
        handle = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            creation = FILETIME()
            exit_time = FILETIME()
            kernel = FILETIME()
            user = FILETIME()
            if not self._kernel32.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel),
                ctypes.byref(user),
            ):
                return None
            return iso_utc(_filetime_to_datetime(creation))
        finally:
            self._kernel32.CloseHandle(handle)


def log_file_state(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {"path": None, "exists": False}
    try:
        stat = path.stat()
    except OSError:
        return {"path": str(path), "exists": False}
    mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
    return {
        "path": str(path),
        "exists": True,
        "size": stat.st_size,
        "mtime": iso_utc(mtime),
        "age_seconds": round((utc_now() - mtime).total_seconds(), 1),
        "identity": [getattr(stat, "st_dev", 0), getattr(stat, "st_ino", 0)],
    }


def system_utc_offset_seconds() -> int:
    offset = datetime.now().astimezone().utcoffset()
    return int(offset.total_seconds()) if offset else 0
