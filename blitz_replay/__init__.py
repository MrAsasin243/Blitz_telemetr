"""Разбор реплеев WoT Blitz (.tbreplay) без внешних зависимостей."""

from .archive import ReplayArchive, open_archive
from .battle import ReplayBattle, parse_replay
from .results import BattleResults, PlayerResult, VehicleResult, parse_battle_results

__all__ = [
    "ReplayArchive",
    "open_archive",
    "ReplayBattle",
    "parse_replay",
    "BattleResults",
    "PlayerResult",
    "VehicleResult",
    "parse_battle_results",
]

__version__ = "1.0.0"
