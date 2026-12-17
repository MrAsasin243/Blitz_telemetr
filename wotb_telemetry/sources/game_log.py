from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator

from ..models import Delivery, ParsedLine
from ..parser import parse_source_line
from ..util import LogClock, iso_utc, utc_now


@dataclass(slots=True)
class TailRecord:
    offset: int
    line_no: int
    raw: str


class TailReader:
    """Incremental binary reader that emits complete, newline-terminated lines."""

    def __init__(self, path: Path, *, start_at_end: bool = False, line_no: int = 0):
        self.path = path
        self._identity = _identity_key(path)
        self.position = path.stat().st_size if start_at_end else 0
        self.line_no = line_no
        self._pending = b""
        self._handle = path.open("rb")
        self.reset_count = 0
        if start_at_end:
            self._handle.seek(self.position)

    def close(self) -> None:
        self._handle.close()

    def _reset(self) -> None:
        self._handle.close()
        self._handle = self.path.open("rb")
        self.position = 0
        self.line_no = 0
        self._pending = b""
        self._identity = _identity_key(self.path)
        self.reset_count += 1

    def changed_on_disk(self) -> bool:
        """Cheap check for unread bytes, truncation, or a replaced file."""
        try:
            stat = self.path.stat()
        except OSError:
            return True
        identity = (getattr(stat, "st_dev", 0), getattr(stat, "st_ino", 0))
        return stat.st_size != self.position or identity != self._identity

    def poll(self, *, final: bool = False) -> Iterator[TailRecord]:
        try:
            stat = self.path.stat()
        except OSError:
            return
        if stat.st_size < self.position or _identity_key(self.path) != self._identity:
            self._reset()
        self._handle.seek(self.position)
        chunk = self._handle.read()
        data = self._pending + chunk
        data_start = self.position - len(self._pending)
        self.position += len(chunk)
        if b"\n" not in data and not final:
            self._pending = data
            return
        parts = data.split(b"\n")
        if final:
            remainder = b""
            # A file that ends with a newline must not yield a trailing empty line.
            if parts and parts[-1] == b"":
                parts.pop()
        else:
            remainder = parts.pop()
        offset = data_start
        for part in parts:
            raw = part.rstrip(b"\r").decode("utf-8", errors="replace")
            self.line_no += 1
            yield TailRecord(offset=offset, line_no=self.line_no, raw=raw)
            offset += len(part) + 1
        self._pending = remainder


class LogTailer:
    """Selects the newest blitz log and yields parsed lines."""

    def __init__(
        self,
        data_dir: Path,
        *,
        log_path: Path | None = None,
        from_start: bool = False,
        backfill_lines: int = 0,
        clock_anchor: datetime | None = None,
        delivery: Delivery = Delivery.LIVE_TAIL,
        follow: bool = True,
    ):
        self.data_dir = data_dir
        self.log_path = log_path or self._latest_log()
        self.from_start = from_start
        self.backfill_lines = max(0, backfill_lines)
        self.clock = LogClock(clock_anchor or utc_now())
        self.reader: TailReader | None = None
        self.switches = 0
        self.last_file_mtime: str | None = None
        self.delivery = delivery
        self.follow = follow
        if self.log_path is not None:
            self._open(self.log_path, start_at_end=not from_start)

    @property
    def path(self) -> Path | None:
        return self.log_path

    def _latest_log(self) -> Path | None:
        logs = sorted(self.data_dir.glob("blitz-logs_*.txt"), key=lambda item: item.stat().st_mtime)
        return logs[-1] if logs else None

    def _open(self, path: Path, *, start_at_end: bool) -> None:
        if self.reader is not None:
            self.reader.close()
        size = path.stat().st_size
        if start_at_end and size:
            with path.open("rb") as handle:
                line_no = handle.read(size).count(b"\n")
        else:
            line_no = 0
        self.log_path = path
        self.reader = TailReader(path, start_at_end=start_at_end, line_no=line_no)
        self.last_file_mtime = iso_utc(datetime.fromtimestamp(path.stat().st_mtime, tz=self.clock.anchor.tzinfo))

    def read_backfill(self) -> list[ParsedLine]:
        """Read a bounded tail without affecting the live reader position."""
        if self.log_path is None or self.backfill_lines <= 0 or self.from_start:
            return []
        raw = self.log_path.read_bytes()
        lines = raw.split(b"\n")
        if lines and lines[-1] == b"":
            lines.pop()
        selected = lines[-self.backfill_lines :]
        start_offset = len(raw) - sum(len(line) + 1 for line in selected)
        line_no = max(0, len(lines) - len(selected))
        result: list[ParsedLine] = []
        offset = start_offset
        for part in selected:
            text = part.rstrip(b"\r").decode("utf-8", errors="replace")
            line_no += 1
            result.append(
                parse_source_line(
                    text,
                    path=self.log_path,
                    line_no=line_no,
                    byte_offset=offset,
                    clock=self.clock,
                    delivered_at=utc_now(),
                    delivery=Delivery.BACKFILL,
                )
            )
            offset += len(part) + 1
        return result

    def has_unread_data(self) -> bool:
        if self.reader is None or self.log_path is None:
            return True
        return self.reader.changed_on_disk()

    def switch_if_needed(self) -> bool:
        if not self.follow:
            return False
        latest = self._latest_log()
        if latest is None:
            return False
        if self.log_path is None:
            self._open(latest, start_at_end=False)
            return True
        try:
            current = self.log_path.stat()
            new = latest.stat()
        except OSError:
            return False
        if latest != self.log_path and new.st_mtime > current.st_mtime:
            self._open(latest, start_at_end=False)
            self.switches += 1
            return True
        return False

    def poll(self, *, final: bool = False) -> list[ParsedLine]:
        if self.reader is None or self.log_path is None:
            return []
        result: list[ParsedLine] = []
        for record in self.reader.poll(final=final):
            result.append(
                parse_source_line(
                    record.raw,
                    path=self.log_path,
                    line_no=record.line_no,
                    byte_offset=record.offset,
                    clock=self.clock,
                    delivery=self.delivery,
                )
            )
        return result

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()
            self.reader = None


def _identity_key(path: Path) -> tuple[int, int]:
    """Stable file identity.

    Modification time and size change on every write, so they must not be part
    of the identity. On Windows Python provides st_ino/st_dev for files.
    """
    stat = path.stat()
    return (getattr(stat, "st_dev", 0), getattr(stat, "st_ino", 0))
