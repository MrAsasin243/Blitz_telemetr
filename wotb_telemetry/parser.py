from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from .models import Delivery, ParsedLine, SourceRef
from .util import LogClock, iso_utc, utc_now

LINE_RE = re.compile(
    r"^(?P<time>\d{2}:\d{2}:\d{2}\.\d{3})Z "
    r"\[(?P<level>[A-Z]+)\] "
    r"\[(?P<tag>[^\]]*)\] "
    r"(?P<message>.*)$"
)
LOCAL_TIME_RE = re.compile(
    r"Local time:\s*(?P<time>\d{2}:\d{2}:\d{2})\s*\((?P<zone>[^)]+)\)"
)


def parse_source_line(
    raw: str,
    *,
    path: Path,
    line_no: int,
    byte_offset: int,
    clock: LogClock,
    delivered_at: datetime | None = None,
    delivery: Delivery = Delivery.LIVE_TAIL,
) -> ParsedLine:
    raw = raw.rstrip("\r\n")
    delivered = delivered_at or utc_now()
    match = LINE_RE.match(raw)
    if not match:
        return ParsedLine(
            raw=raw,
            source=SourceRef(
                kind="game_log",
                path=str(path),
                line_no=line_no,
                byte_offset=byte_offset,
                file_mtime=iso_utc(datetime.fromtimestamp(path.stat().st_mtime, tz=clock.anchor.tzinfo)),
            ),
            delivered_at=delivered,
            delivery=delivery,
        )
    occurred = clock.resolve(match.group("time"))
    return ParsedLine(
        raw=raw,
        source=SourceRef(
            kind="game_log",
            path=str(path),
            line_no=line_no,
            byte_offset=byte_offset,
            file_mtime=iso_utc(datetime.fromtimestamp(path.stat().st_mtime, tz=clock.anchor.tzinfo)),
        ),
        delivered_at=delivered,
        delivery=delivery,
        occurred_at=occurred,
        time_text=match.group("time"),
        level=match.group("level"),
        tag=match.group("tag"),
        message=match.group("message"),
        date_inferred=True,
    )


def detect_local_offset(path: Path, max_lines: int = 400) -> dict[str, object] | None:
    """Read the client's own Local time line from the head of a log.

    The difference between local wall time and the UTC log timestamp gives the
    local offset without querying the operating system. It is used to match
    replay filenames, which are written in local time.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line_no in range(1, max_lines + 1):
                raw = handle.readline()
                if not raw:
                    break
                match = LINE_RE.match(raw.rstrip("\r\n"))
                if not match:
                    continue
                local = LOCAL_TIME_RE.search(match.group("message"))
                if not local:
                    continue
                utc_h, utc_m, utc_s = [
                    int(float(part)) for part in match.group("time").split(":")
                ]
                local_h, local_m, local_s = [
                    int(part) for part in local.group("time").split(":")
                ]
                delta = (local_h * 3600 + local_m * 60 + local_s) - (
                    utc_h * 3600 + utc_m * 60 + utc_s
                )
                if delta > 12 * 3600:
                    delta -= 24 * 3600
                elif delta < -12 * 3600:
                    delta += 24 * 3600
                delta = int(round(delta / 900.0) * 900)
                return {
                    "zone": local.group("zone"),
                    "offset_seconds": delta,
                    "source_line": line_no,
                    "provenance": "derived",
                    "evidence": raw.rstrip("\r\n"),
                }
    except OSError:
        return None
    return None
