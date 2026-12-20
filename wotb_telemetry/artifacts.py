"""Post-battle artifact metadata.

Finalized ``.tbreplay`` archives are never opened while a battle is running.
The separate ``live_replay`` module may incrementally read the growing
preliminary ``recording_*.tbreplay/data.replay`` stream with visibility gating;
this module only stats archive/result files and, after the battle is closed,
may record a hashes when the caller explicitly allows it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .models import BattleSession
from .util import iso_utc, sha256_file, utc_now

REPLAY_NAME_RE = re.compile(
    r"^(?P<date>\d{8})_(?P<time>\d{4}).*?_(?P<arena>\d{15,20})(?:_\d+)?\.tbreplay$"
)
RESULT_NAME_RE = re.compile(r"^(?P<arena>\d{15,20})_(?P<kind>full|short)\.dat$")
RESULT_INDEX_ENTRY_RE = re.compile(
    r"arenaEndTime:\s*(?P<end>\d+),\s*arenaUniqueId:\s*(?P<id>\d+)"
)
RESULT_INDEX_ENTRY_RE_REVERSED = re.compile(
    r"arenaUniqueId:\s*(?P<id>\d+),\s*arenaEndTime:\s*(?P<end>\d+)"
)


def _stat(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        "path": str(path),
        "name": path.name,
        "size": stat.st_size,
        "created_at": iso_utc(datetime.fromtimestamp(stat.st_ctime, tz=timezone.utc)),
        "modified_at": iso_utc(datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)),
        "ctime_ns": stat.st_ctime_ns,
        "mtime_ns": stat.st_mtime_ns,
        "provenance": "observed",
        "content_read": False,
    }


def replay_metadata(path: Path) -> dict[str, Any]:
    metadata = _stat(path)
    match = REPLAY_NAME_RE.match(path.name)
    metadata["kind"] = "replay"
    if match:
        metadata["arena_unique_id"] = int(match.group("arena"))
        metadata["filename_date"] = match.group("date")
        metadata["filename_local_time"] = match.group("time")
    else:
        metadata["arena_unique_id"] = None
        metadata["note"] = "filename did not match the expected replay pattern"
    return metadata


def result_metadata(path: Path) -> dict[str, Any]:
    metadata = _stat(path)
    match = RESULT_NAME_RE.match(path.name)
    metadata["kind"] = "battle_result"
    metadata["arena_unique_id"] = int(match.group("arena")) if match else None
    metadata["variant"] = match.group("kind") if match else None
    return metadata


def filename_local_start(path: Path, offset_seconds: int) -> tuple[datetime | None, str | None]:
    match = re.match(r"^(\d{8})_(\d{4})", path.name)
    if not match:
        return None, None
    try:
        naive = datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M")
    except ValueError:
        return None, None
    local = naive.replace(tzinfo=timezone(timedelta(seconds=offset_seconds)))
    return local.astimezone(timezone.utc), naive.strftime("%Y-%m-%dT%H:%M")


def scan_replays(replay_dir: Path | None) -> list[dict[str, Any]]:
    if replay_dir is None or not replay_dir.is_dir():
        return []
    rows = []
    for path in replay_dir.glob("*.tbreplay"):
        try:
            # Skip recording_*.tbreplay directories: only finalized archive
            # files are replay artifacts.
            if not path.is_file():
                continue
            rows.append(replay_metadata(path))
        except OSError:
            continue
    return rows


def scan_results(results_dir: Path | None) -> list[dict[str, Any]]:
    if results_dir is None or not results_dir.is_dir():
        return []
    rows = []
    for path in results_dir.glob("*/*_*.dat"):
        if not RESULT_NAME_RE.match(path.name):
            continue
        try:
            rows.append(result_metadata(path))
        except OSError:
            continue
    return rows


def find_results_index(results_dir: Path | None) -> Path | None:
    """Locate results_list.yaml in the results tree.

    The client has written the index both at the root of ``battle_results`` and
    inside the account directory (``<account>_<region>/results_list.yaml``).
    Choose the newest existing file so version-dependent layout changes do not
    silently disable results association. This is called again at finalization
    because the index is written after the battle.
    """
    if results_dir is None or not results_dir.is_dir():
        return None
    candidates = [
        item
        for item in (results_dir / "results_list.yaml", *results_dir.glob("*/results_list.yaml"))
        if item.is_file()
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: item.stat().st_mtime)


def parse_results_index(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    rows: dict[int, dict[str, Any]] = {}
    for regex in (RESULT_INDEX_ENTRY_RE, RESULT_INDEX_ENTRY_RE_REVERSED):
        for match in regex.finditer(text):
            arena_id = int(match.group("id"))
            rows[arena_id] = {
                "arena_unique_id": arena_id,
                "arena_end_time": int(match.group("end")),
                "arena_end_at": iso_utc(
                    datetime.fromtimestamp(int(match.group("end")), tz=timezone.utc)
                ),
                "provenance": "observed",
                "source": str(path),
                "content_read": "metadata_only",
            }
    return sorted(rows.values(), key=lambda item: item["arena_end_time"])


def associate(
    session: BattleSession,
    *,
    replays: Iterable[dict[str, Any]],
    results: Iterable[dict[str, Any]],
    results_index: Iterable[dict[str, Any]],
    offset_seconds: int,
    allow_hash: bool = False,
    live_content_read_during_battle: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    started = session.started_at or session.created_at
    closed = session.closed_at or session.unloaded_at or session.wait_at or session.replay_stopped_at
    best_replay: tuple[float, dict[str, Any]] | None = None
    for replay in replays:
        local_utc, local_text = filename_local_start(Path(replay["path"]), offset_seconds)
        if local_utc is None:
            continue
        delta = abs((local_utc - started).total_seconds())
        if delta > 900:
            continue
        created = datetime.fromisoformat(replay["created_at"].replace("Z", "+00:00"))
        if created < started - timedelta(seconds=120):
            continue
        if closed is not None and created > closed + timedelta(minutes=15):
            continue
        score = delta
        if best_replay is None or score < best_replay[0]:
            enriched = dict(replay)
            enriched["filename_local_start"] = local_text
            enriched["start_delta_seconds"] = round(delta, 1)
            enriched["association"] = "filename_local_start + creation_time window"
            best_replay = (score, enriched)

    artifacts: list[dict[str, Any]] = []
    arena_id: int | None = None
    if best_replay is not None:
        replay = best_replay[1]
        arena_id = replay.get("arena_unique_id")
        session.replay_path = replay["path"]
        session.replay_meta = replay
        session.arena_unique_id = arena_id
        if allow_hash:
            try:
                replay["sha256"] = sha256_file(Path(replay["path"]))
                replay["content_read"] = "post_battle_hash"
            except OSError as exc:
                replay["hash_error"] = str(exc)
        artifacts.append(replay)

    if arena_id is not None:
        for result in results:
            if result.get("arena_unique_id") != arena_id:
                continue
            enriched = dict(result)
            enriched["association"] = "arenaUniqueId"
            if allow_hash:
                try:
                    enriched["sha256"] = sha256_file(Path(enriched["path"]))
                    enriched["content_read"] = "post_battle_hash"
                except OSError as exc:
                    enriched["hash_error"] = str(exc)
            artifacts.append(enriched)
            session.battle_results[enriched["variant"] or "unknown"] = enriched
        for entry in results_index:
            if entry.get("arena_unique_id") != arena_id:
                continue
            enriched = dict(entry)
            enriched["kind"] = "results_index_entry"
            enriched["association"] = "arenaUniqueId"
            artifacts.append(enriched)
    else:
        # Without an arena id, associate a results entry only by end time.
        end = session.unloaded_at or session.wait_at or session.replay_stopped_at
        if end is not None:
            for entry in results_index:
                delta = abs(entry["arena_end_time"] - end.timestamp())
                if delta <= 900:
                    enriched = dict(entry)
                    enriched["kind"] = "results_index_entry"
                    enriched["association"] = "arenaEndTime within 900 s"
                    enriched["end_delta_seconds"] = round(delta, 1)
                    artifacts.append(enriched)
                    break

    arena = {
        "arena_unique_id": arena_id,
        "replay_path": session.replay_path,
        "replay_created_at": session.replay_meta.get("created_at") if session.replay_meta else None,
        "replay_modified_at": session.replay_meta.get("modified_at") if session.replay_meta else None,
        "results": {
            key: {
                "path": value.get("path"),
                "size": value.get("size"),
                "modified_at": value.get("modified_at"),
            }
            for key, value in session.battle_results.items()
        },
        "content_read_during_battle": bool(live_content_read_during_battle),
        "provenance": "observed",
        "notes": (
            [
                "preliminary live recording data.replay was read incrementally during the battle with visibility gating (own vehicle and allies always; enemies only inside confirmed Visibility=True intervals; non-roster entities excluded)",
                "finalized replay archive contents were not opened while the battle was open; only file metadata unless allow_hash is set after close",
            ]
            if live_content_read_during_battle
            else [
                "replay contents were never opened during the battle",
                "only file metadata is recorded unless allow_hash is set after close",
            ]
        ),
    }
    return artifacts, arena


def new_entries(
    current: Iterable[dict[str, Any]], known_paths: set[str]
) -> list[dict[str, Any]]:
    return [row for row in current if row["path"] not in known_paths]


def index_for_arena(
    entries: Iterable[dict[str, Any]], arena_id: int | None
) -> dict[str, Any] | None:
    if arena_id is None:
        return None
    for entry in entries:
        if entry.get("arena_unique_id") == arena_id:
            return entry
    return None


def summarize_artifacts(artifacts: list[dict[str, Any]]) -> dict[str, Any]:
    by_kind: dict[str, int] = {}
    for artifact in artifacts:
        by_kind[artifact.get("kind", "?")] = by_kind.get(artifact.get("kind", "?"), 0) + 1
    return {
        "count": len(artifacts),
        "by_kind": by_kind,
        "recorded_at": iso_utc(utc_now()),
    }
