"""Чтение ZIP-контейнера .tbreplay."""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from pathlib import Path


class ReplayArchiveError(ValueError):
    """Архив реплея повреждён или не содержит нужных файлов."""


@dataclass
class ReplayArchive:
    path: Path
    meta: dict
    data_replay: bytes
    battle_results_dat: bytes | None

    @property
    def version(self) -> str:
        return str(self.meta.get("version", ""))

    @property
    def player_name(self) -> str:
        return str(self.meta.get("playerName", ""))

    @property
    def map_name(self) -> str:
        return str(self.meta.get("mapName", ""))

    @property
    def arena_unique_id(self) -> int | None:
        raw = self.meta.get("arenaUniqueId")
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None


def open_archive(path: str | Path) -> ReplayArchive:
    path = Path(path)
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if "data.replay" not in names:
                raise ReplayArchiveError(f"{path.name}: нет data.replay")
            data_replay = archive.read("data.replay")
            battle_results = (
                archive.read("battle_results.dat")
                if "battle_results.dat" in names
                else None
            )
            meta: dict = {}
            if "meta.json" in names:
                raw_meta = archive.read("meta.json")
                try:
                    meta = json.loads(raw_meta.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ReplayArchiveError(
                        f"{path.name}: некорректный meta.json"
                    ) from exc
    except zipfile.BadZipFile as exc:
        raise ReplayArchiveError(f"{path.name}: это не ZIP-архив") from exc

    return ReplayArchive(path, meta, data_replay, battle_results)
