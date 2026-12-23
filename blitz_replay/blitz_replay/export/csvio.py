"""Запись CSV и форматирование значений."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Iterable

CSV_ENCODING = "utf-8-sig"


def write_csv(path: Path, header: list[str], rows: Iterable[list[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=CSV_ENCODING, newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def num(value: float | None, digits: int = 3) -> str:
    return "" if value is None else f"{value:.{digits}f}"


def blank(value: Any) -> Any:
    """None -> пустая ячейка."""
    return "" if value is None else value


def result_columns(result) -> list:
    """Колонки br_* из battle_results.dat; пустые, если результатов нет.

    Порядок совпадает с BR_HEADER в export/tables.py и export/combined.py.
    """
    from ..results import ResultField as F

    if result is None:
        return [""] * len(BR_HEADER)
    return [
        result.field(F.DAMAGE_DEALT), result.damage_received,
        result.field(F.SHOTS), result.field(F.DIRECT_HITS),
        result.field(F.DAMAGE_ASSISTED_RADIO), result.field(F.DAMAGE_ASSISTED_TRACK),
        result.field(F.XP), result.field(F.CREDITS), result.field(F.MILEAGE),
    ]


BR_HEADER = [
    "br_damage_dealt", "br_damage_received", "br_shots", "br_hits",
    "br_spotting_assist", "br_tracking_assist", "br_xp", "br_credits",
    "br_mileage",
]
