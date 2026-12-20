from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class Settings:
    install_dir: Path | None = None
    data_dir: Path | None = None
    output_dir: Path = field(default_factory=lambda: Path.cwd() / "telemetry_data")
    log_path: Path | None = None
    poll_seconds: float = 0.25
    file_watch: bool = True
    fast_poll_seconds: float = 0.005
    ui: bool = False
    ui_port: int = 8765
    ui_open_browser: bool = True
    snapshot_seconds: float = 1.0
    artifact_seconds: float = 2.0
    process_seconds: float = 10.0
    heartbeat_seconds: float = 10.0
    backfill_lines: int = 5000
    max_seconds: float | None = None
    include_existing_artifacts: bool = False
    artifact_grace_seconds: float = 12.0
    hash_artifacts: bool = False
    from_start: bool = False
    idle_exit_seconds: float | None = None
    local_offset_seconds: int | None = None
    replay_decode: bool = True
    live_replay: bool = True
    live_poll_seconds: float = 0.5
    live_publish_seconds: float = 1.0
    live_export_seconds: float = 10.0

    def resolved_output(self) -> Path:
        return self.output_dir.expanduser().resolve()


def _candidate_dirs() -> list[Path]:
    home = Path.home()
    values: list[Path] = []
    env = os.environ.get("WOTB_INSTALL_DIR") or os.environ.get("TANKS_BLITZ_DIR")
    if env:
        values.append(Path(env))
    values.extend(
        [
            home / "Tanks_Blitz",
            home / "Documents" / "Tanks_Blitz",
            Path(r"C:\Games\Tanks_Blitz"),
            Path(r"D:\Games\Tanks_Blitz"),
            Path(r"C:\Program Files\Tanks_Blitz"),
            Path(r"C:\Program Files (x86)\Tanks_Blitz"),
        ]
    )
    # Do not include E:\Tanks_Blitz automatically: it is a known modified
    # research install and is not an accepted source.
    seen: set[str] = set()
    unique: list[Path] = []
    for item in values:
        key = str(item).lower()
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def find_install() -> tuple[Path | None, list[dict[str, object]]]:
    probes: list[dict[str, object]] = []
    for candidate in _candidate_dirs():
        game_info = candidate / "game_info.xml"
        exe = candidate / "tanksblitz.exe"
        exists = candidate.is_dir()
        probes.append(
            {
                "path": str(candidate),
                "exists": exists,
                "game_info": game_info.is_file(),
                "executable": exe.is_file(),
            }
        )
        if game_info.is_file() and exe.is_file():
            return candidate, probes
    return None, probes


def find_data_dir() -> tuple[Path | None, list[dict[str, object]]]:
    home = Path.home()
    candidates = [
        home / "Documents" / "TanksBlitz",
        home / "OneDrive" / "Documents" / "TanksBlitz",
        home / "OneDrive" / "TanksBlitz",
    ]
    probes: list[dict[str, object]] = []
    for candidate in candidates:
        is_dir = candidate.is_dir()
        log_count = len(list(candidate.glob("blitz-logs_*.txt"))) if is_dir else 0
        probes.append({"path": str(candidate), "exists": is_dir, "log_count": log_count})
        if is_dir and (log_count or (candidate / "replays").is_dir()):
            return candidate, probes
    return None, probes


def latest_log(data_dir: Path) -> Path | None:
    logs = sorted(data_dir.glob("blitz-logs_*.txt"), key=lambda item: item.stat().st_mtime)
    return logs[-1] if logs else None
