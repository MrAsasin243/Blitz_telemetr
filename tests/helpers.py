from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from wotb_telemetry.models import BattleSession, Delivery, ParsedLine, SourceRef

FIXED_TIME = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)


def make_line(
    message: str,
    *,
    tag: str = "battle",
    line_no: int = 1,
    when: datetime | None = None,
    delivery: Delivery = Delivery.OFFLINE_SCAN,
    path: str = "synthetic.log",
) -> ParsedLine:
    moment = when or FIXED_TIME
    return ParsedLine(
        raw=f"{moment:%H:%M:%S.%f}"[:-3] + f"Z [I] [{tag}] {message}",
        source=SourceRef(
            kind="game_log", path=path, line_no=line_no, byte_offset=line_no * 100
        ),
        delivered_at=moment,
        delivery=delivery,
        occurred_at=moment,
        time_text=f"{moment:%H:%M:%S.%f}"[:-3],
        level="I",
        tag=tag,
        message=message,
    )


def session_factory(line: ParsedLine, mode: str | None) -> BattleSession:
    session = BattleSession(
        battle_id="battle_test",
        log_path=Path(line.source.path),
        log_mtime=line.delivered_at,
        created_at=line.occurred_at or line.delivered_at,
        received_at=line.delivered_at,
    )
    session.mode = mode
    return session
