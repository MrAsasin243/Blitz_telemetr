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
