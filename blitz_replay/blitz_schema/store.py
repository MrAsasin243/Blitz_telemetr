"""Хранилище схем: schemas/<версия клиента>/."""

from __future__ import annotations

import json
from pathlib import Path

DEFAULT_ROOT = Path("schemas")


def resolve(ref: str, root: Path = DEFAULT_ROOT) -> Path:
    """`ref` — путь к папке схемы или имя версии внутри `root`."""
    candidate = Path(ref)
    if candidate.is_dir():
        return candidate
    candidate = root / ref
    if candidate.is_dir():
        return candidate
    raise FileNotFoundError(
        f"схема «{ref}» не найдена (искали как путь и в папке {root}/). "
        "Сначала: python -m blitz_schema extract <tanksblitz.exe>"
    )


def load_json(folder: Path, name: str) -> dict:
    return json.loads((folder / name).read_text(encoding="utf-8"))


def save_json(folder: Path, name: str, data) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(
        json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )


def list_versions(root: Path = DEFAULT_ROOT) -> list[str]:
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if (p / "manifest.json").exists())
