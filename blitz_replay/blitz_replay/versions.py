"""Версии клиента, для которых декодер проверен.

Список хранится в verified_versions.json рядом с модулем. Заполняется командой
`python -m blitz_schema check <версия> --approve`, когда контракт декодера
выполнен для схемы этой версии клиента.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

_FILE = Path(__file__).with_name("verified_versions.json")


def load() -> dict[str, dict]:
    try:
        return json.loads(_FILE.read_text(encoding="utf-8")).get("verified", {})
    except (OSError, ValueError):
        return {}


def is_verified(client_version: str) -> bool:
    return client_version in load()


def approve(client_version: str, note: str = "") -> None:
    data = load()
    data[client_version] = {"date": date.today().isoformat(), "note": note}
    _FILE.write_text(
        json.dumps({"verified": data}, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def warning_for(client_version: str) -> str | None:
    if is_verified(client_version):
        return None
    known = ", ".join(sorted(load())) or "нет"
    return (
        f"версия клиента {client_version} не проверялась (проверены: {known}). "
        "Данные могут быть неполными или неверными: проверьте diagnostics.undecoded "
        "и parse_errors; для проверки запустите python -m blitz_schema extract/check"
    )
