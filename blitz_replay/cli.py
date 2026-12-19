"""Командная строка декодера реплеев WoT Blitz."""

from __future__ import annotations

import argparse
import csv
import gc
import sys
import traceback
from pathlib import Path

from .battle import ReplayBattle, parse_replay
from .export import export_battle

REPLAY_SUFFIX = ".tbreplay"

BATTLE_HEADER = [
    "file", "arena_id", "map", "version", "duration_s", "winner_team", "winner", "finish_reason",
    "results_available", "players", "shots", "hits", "damage_events", "kills",
    "damage_dealt_replay", "damage_dealt_results", "damage_received_replay", "damage_received_results",
    "self_damage", "reconciled_damage_events", "recorder", "recorder_damage_dealt",
    "recorder_damage_received", "recorder_kills",
]
PLAYER_HEADER = [
    "file", "arena_id", "map", "entity_id", "account_id", "nickname", "team", "team_label",
    "tank_id", "is_recorder", "damage_dealt", "damage_received", "self_damage", "kills", "deaths",
    "shots", "hits", "penetrations", "distance_m", "br_damage_dealt", "br_damage_received",
    "br_shots", "br_hits", "br_spotting_assist", "br_tracking_assist", "br_xp", "br_credits",
]


def _collect_files(paths: list[str], recursive: bool) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        path = Path(raw)
        if not path.exists():
            raise SystemExit(f"путь не найден: {path}")
        if path.is_dir():
            pattern = "**/*" if recursive else "*"
            for candidate in sorted(path.glob(pattern)):
                if candidate.is_file() and candidate.suffix.lower() == REPLAY_SUFFIX:
                    resolved = candidate.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        files.append(candidate)
        else:
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(path)
    return files


def _safe_folder_name(path: Path, used: set[str]) -> str:
    stem = path.stem
    candidate = stem
    counter = 2
    while candidate in used:
        candidate = f"{stem}_{counter}"
        counter += 1
    used.add(candidate)
    return candidate


def _append_csv(path: Path, header: list[str], rows: list[list]) -> None:
    """Append rows immediately; never accumulate rows from previous replays."""
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.exists() or path.stat().st_size == 0
    # utf-8-sig writes a BOM whenever a new handle is opened; use plain UTF-8
    # for subsequent appends so a BOM is not inserted before every replay row.
    encoding = "utf-8-sig" if write_header else "utf-8"
    with path.open("a", encoding=encoding, newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        if write_header:
            writer.writerow(header)
        writer.writerows(rows)


def _append_combined(battle: ReplayBattle, out_root: Path) -> None:
    recorder = next(
        (state for state in battle.vehicles.values() if state.account_id == battle.recorder_account),
        None,
    )
    validation = battle.validation
    arena_id = battle.arena_unique_id or ""
    results_available = bool(validation.get("results_available"))
    battle_row = [
        battle.path.name, arena_id, battle.meta.get("mapName", ""), battle.header.client_version,
        f"{battle.duration:.1f}", battle.winner_team if battle.winner_team is not None else "",
        battle.team_label(battle.winner_team), battle.finish_reason_name, int(results_available),
        len(battle.vehicles), len(battle.events.shots), len(battle.events.hits), len(battle.damage_events),
        len(battle.events.kills), validation.get("damage_dealt_replay", ""),
        validation.get("damage_dealt_results", "") if results_available else "",
        validation.get("damage_received_replay", ""),
        validation.get("damage_received_results", "") if results_available else "",
        validation.get("self_damage_total", ""), validation.get("reconciled_damage_events", 0),
        recorder.nickname if recorder else "", recorder.damage_dealt if recorder else "",
        recorder.damage_received if recorder else "", recorder.kills if recorder else "",
    ]
    _append_csv(out_root / "all_battles.csv", BATTLE_HEADER, [battle_row])

    player_rows: list[list] = []
    for state in battle.vehicle_list():
        result = state.result
        player_rows.append([
            battle.path.name, arena_id, battle.meta.get("mapName", ""), state.entity_id,
            state.account_id or "", state.nickname, state.team if state.team is not None else "",
            battle.team_label(state.team), state.tank_id or "",
            int(state.account_id == battle.recorder_account), state.damage_dealt, state.damage_received,
            state.self_damage, state.kills, state.deaths, state.shots, state.hits, state.penetrations,
            f"{state.distance:.1f}", result.field(8) if result else "",
            result.damage_received if result else "", result.field(4) if result else "",
            result.field(5) if result else "", result.field(9) if result else "",
            result.field(10) if result else "", result.field(23) if result else "",
            result.field(2) if result else "",
        ])
    _append_csv(out_root / "all_players.csv", PLAYER_HEADER, player_rows)


def _print_battle_report(battle: ReplayBattle, index: int, total: int) -> None:
    validation = battle.validation
    recorder = next((state for state in battle.vehicles.values()
                     if state.account_id == battle.recorder_account), None)
    print()
    print(f"[{index}/{total}] {battle.path.name}")
    print(f"  карта={battle.meta.get('mapName', '?')} версия={battle.header.client_version} "
          f"игроков={len(battle.vehicles)} длительность={battle.duration:.1f} c")
    print(f"  победитель: команда {battle.winner_team} ({battle.team_label(battle.winner_team)}), "
          f"причина: {battle.finish_reason_name}")
    if recorder:
        print(f"  запись: {recorder.nickname} (танк {recorder.tank_id if recorder.tank_id is not None else '?'}, "
              f"урон {recorder.damage_dealt}, выстрелов {recorder.shots}, киллов {recorder.kills})")
    print(f"  событий: движение={len(battle.events.movements)}, выстрелы={len(battle.events.shots)}, "
          f"попадания={len(battle.events.hits)}, урон={len(battle.damage_events)}, "
          f"киллы={len(battle.events.kills)}")
    if validation.get("results_available"):
        dealt = "OK" if validation.get("damage_dealt_match") else "!"
        received = "OK" if validation.get("damage_received_match") else "!"
        print(f"  проверка урона: нанесён {validation.get('damage_dealt_replay')}/"
              f"{validation.get('damage_dealt_results')} [{dealt}], получен "
              f"{validation.get('damage_received_replay')}/{validation.get('damage_received_results')} [{received}]")
    else:
        print("  проверка урона: battle_results.dat отсутствует")
    if battle.warnings:
        print(f"  предупреждений: {len(battle.warnings)}")
        for warning in battle.warnings[:5]:
            print(f"    - {warning}")
        if len(battle.warnings) > 5:
            print(f"    ... ещё {len(battle.warnings) - 5}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="blitz_replay",
        description="Декодер реплеев WoT Blitz (.tbreplay). Обрабатывает файлы последовательно.",
    )
    parser.add_argument("paths", nargs="*", default=["."], help="файлы .tbreplay и/или папки")
    parser.add_argument("-o", "--out", default="replay_out", help="папка результатов")
    parser.add_argument("-r", "--recursive", action="store_true", help="искать реплеи во вложенных папках")
    parser.add_argument("--no-movement", action="store_true", help="не писать movement.csv")
    parser.add_argument("--turret", action="store_true", help="писать turret.csv")
    parser.add_argument("--visibility", action="store_true", help="писать visibility.csv")
    parser.add_argument("--no-combined", action="store_true", help="не писать общие CSV")
    parser.add_argument("--quiet", action="store_true", help="не печатать отчёт по каждому бою")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    files = _collect_files(args.paths, args.recursive)
    if not files:
        print("Реплеи .tbreplay не найдены.", file=sys.stderr)
        return 2

    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    # New run starts fresh combined files, but individual replay folders are left intact/overwritten.
    if not args.no_combined:
        for name in ("all_battles.csv", "all_players.csv"):
            target = out_root / name
            if target.exists():
                target.unlink()

    used_folders: set[str] = set()
    parsed = failures = combined_count = 0
    checked_count = dealt_matches = received_matches = 0

    for index, path in enumerate(files, start=1):
        battle = None
        try:
            battle = parse_replay(path)
            folder_name = _safe_folder_name(path, used_folders)
            summary = export_battle(
                battle, out_root / folder_name, movement=not args.no_movement,
                turret=args.turret, visibility=args.visibility,
            )
            if not args.no_combined:
                _append_combined(battle, out_root)
                combined_count += 1
            parsed += 1
            if battle.validation.get("results_available"):
                checked_count += 1
                dealt_matches += int(bool(battle.validation.get("damage_dealt_match")))
                received_matches += int(bool(battle.validation.get("damage_received_match")))
            if not args.quiet:
                _print_battle_report(battle, index, len(files))
                print(f"  папка: {summary['folder']}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"[{index}/{len(files)}] ОШИБКА {path.name}: {exc}", file=sys.stderr)
            if not args.quiet:
                traceback.print_exc()
        finally:
            # Critical: do not keep ReplayBattle objects (especially movement/event lists) alive.
            battle = None
            if index % 10 == 0:
                gc.collect()

    if not args.quiet:
        if combined_count:
            print(f"\nОбщие таблицы: {out_root / 'all_battles.csv'}, {out_root / 'all_players.csv'}")
        print(f"\nИтого: разобрано {parsed} из {len(files)}, ошибок {failures}; "
              f"с battle_results: {checked_count}; урон нанесён совпал в {dealt_matches}/{checked_count}, "
              f"получен — в {received_matches}/{checked_count}.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
