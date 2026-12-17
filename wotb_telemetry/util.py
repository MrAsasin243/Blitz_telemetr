from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return iso_utc(value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"not JSON serializable: {type(value)!r}")


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, default=json_default)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def append_jsonl(handle, value: Any) -> None:
    handle.write(json.dumps(value, ensure_ascii=False, default=json_default) + "\n")
    handle.flush()


def slug(value: str | None, fallback: str = "unknown", limit: int = 48) -> str:
    text = (value or "").strip().lower()
    text = re.sub(r"[^a-z0-9._-]+", "_", text)
    text = text.strip("._-")
    return (text[:limit] or fallback)


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def file_identity(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        "path": str(path),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "ctime_ns": stat.st_ctime_ns,
    }


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def format_duration(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    sign = "-" if seconds < 0 else ""
    seconds = abs(seconds)
    if seconds < 1:
        return f"{sign}{seconds * 1000:.0f} ms"
    if seconds < 60:
        return f"{sign}{seconds:.1f} s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{sign}{int(minutes)}m {rest:.1f}s"
    hours, minutes = divmod(int(minutes), 60)
    return f"{sign}{hours}h {minutes}m {rest:.0f}s"


class LogClock:
    """Resolve a log line's HH:MM:SS.mmm (UTC) to a full UTC timestamp.

    The game log omits the date. The date is therefore inferred from the file's
    last-write time for offline scans, or from the current UTC date for live
    tailing. The inference is recorded in diagnostics; it must not be presented
    as a directly observed field.
    """

    def __init__(self, anchor: datetime | None = None):
        self.anchor = (anchor or utc_now()).astimezone(UTC)
        self.last: datetime | None = None
        self.rollovers = 0

    def resolve(self, hhmmss_mmm: str) -> datetime:
        hour, minute, second = hhmmss_mmm.split(":")
        sec, millis = second.split(".")
        base = self.anchor.replace(
            hour=int(hour),
            minute=int(minute),
            second=int(sec),
            microsecond=int(millis) * 1000,
        )
        if self.last is None:
            # Choose the date nearest to the anchor (within +/- 12 hours).
            while base < self.anchor - timedelta(hours=12):
                base += timedelta(days=1)
            while base > self.anchor + timedelta(hours=12):
                base -= timedelta(days=1)
        else:
            # Preserve monotonic wall-clock order, including a midnight rollover.
            while base < self.last - timedelta(hours=12):
                base += timedelta(days=1)
                self.rollovers += 1
            while base > self.last + timedelta(hours=12):
                base -= timedelta(days=1)
                self.rollovers += 1
        self.last = base
        return base


def infer_log_date(path: Path) -> datetime:
    """Best-effort UTC date anchor for an existing log file."""
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)
