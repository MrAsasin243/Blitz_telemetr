"""Экспорт разобранного боя в JSON/CSV/Markdown."""

from __future__ import annotations

import json
from pathlib import Path

from ..battle import ReplayBattle
from .combined import CombinedWriter, battle_summary, write_combined
from .jsonout import battle_to_dict
from .summary import summary_markdown
from .tables import write_tables
from .timeline import write_timeline

__all__ = ["export_battle", "CombinedWriter", "write_combined", "battle_to_dict", "summary_markdown"]


def export_battle(
    battle: ReplayBattle,
    out_dir: str | Path,
    *,
    movement: bool = True,
    turret: bool = False,
    visibility: bool = False,
    tracer_paths: bool = False,
) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    with (out_dir / "battle.json").open("w", encoding="utf-8") as handle:
        json.dump(battle_to_dict(battle), handle, ensure_ascii=False, indent=2)
    (out_dir / "summary.md").write_text(summary_markdown(battle), encoding="utf-8")
    write_tables(
        battle,
        out_dir,
        {
            "movement": movement, "turret": turret,
            "visibility": visibility, "tracer_paths": tracer_paths,
        },
    )
    write_timeline(battle, out_dir / "timeline.csv")

    summary = battle_summary(battle)
    summary["folder"] = str(out_dir)
    return summary
