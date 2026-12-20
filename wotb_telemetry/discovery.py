"""Resolve the installed client, its data directory and the current log."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .artifacts import find_results_index
from .config import Settings, find_data_dir, find_install, latest_log
from .sources.install import read_install_info


def resolve_sources(settings: Settings) -> dict[str, Any]:
    warnings: list[str] = []
    if settings.install_dir is not None:
        install_dir = settings.install_dir.expanduser()
        install_probes = [
            {
                "path": str(install_dir),
                "exists": install_dir.is_dir(),
                "game_info": (install_dir / "game_info.xml").is_file(),
                "executable": (install_dir / "tanksblitz.exe").is_file(),
                "source": "settings",
            }
        ]
    else:
        install_dir, install_probes = find_install()
    if install_dir is None:
        warnings.append("clean client install was not found")

    if settings.data_dir is not None:
        data_dir = settings.data_dir.expanduser()
        data_probes = [{"path": str(data_dir), "exists": data_dir.is_dir(), "source": "settings"}]
    else:
        data_dir, data_probes = find_data_dir()
    if data_dir is None:
        warnings.append("TanksBlitz data directory was not found")

    log_path = settings.log_path.expanduser() if settings.log_path else None
    if log_path is None and data_dir is not None:
        log_path = latest_log(data_dir)
    if log_path is None:
        warnings.append("no blitz log was found")

    replays_dir = data_dir / "replays" if data_dir else None
    results_dir = data_dir / "battle_results" if data_dir else None
    results_index = find_results_index(results_dir)

    if install_dir is not None and install_dir.name.lower() == "tanks_blitz":
        authoritative = Path.home() / "Tanks_Blitz"
        try:
            if install_dir.resolve() != authoritative.resolve():
                warnings.append(
                    "install path is not the authoritative clean client used in Phase 1; "
                    "modified-client evidence is not accepted as a source"
                )
        except OSError:
            pass

    install_info = read_install_info(install_dir)
    return {
        "install_dir": install_dir,
        "install_info": install_info,
        "install_probes": install_probes,
        "data_dir": data_dir,
        "data_probes": data_probes,
        "log_path": log_path,
        "replays_dir": replays_dir,
        "results_dir": results_dir,
        "results_index": results_index,
        "warnings": warnings,
    }
