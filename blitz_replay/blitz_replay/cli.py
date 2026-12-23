"""Командная строка декодера реплеев WoT Blitz."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import sys
import traceback
from collections import Counter
from pathlib import Path

from .battle import ReplayBattle, parse_replay
from .export import CombinedWriter, export_battle

REPLAY_SUFFIX = ".tbreplay"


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


def _print_battle_report(battle: ReplayBattle, index: int, total: int) -> None:
    validation = battle.validation
    recorder = next(
        (
            state
            for state in battle.vehicles.values()
            if state.account_id == battle.recorder_account
        ),
        None,
    )
    print()
    print(f"[{index}/{total}] {battle.path.name}")
    print(
        f"  карта={battle.meta.get('mapName', '?')} "
        f"версия={battle.header.client_version} "
        f"танков={len(battle.vehicles)} "
        f"длительность={battle.duration:.1f} c"
    )
    print(
        f"  победитель: команда {battle.winner_team} "
        f"({battle.team_label(battle.winner_team)}), "
        f"причина: {battle.finish_reason_name}"
    )
    if recorder:
        print(
            f"  запись: {recorder.nickname} "
            f"(танк {recorder.tank_id if recorder.tank_id is not None else '?'}, "
            f"урон {recorder.damage_dealt}, "
            f"выстрелов {recorder.shots}, "
            f"киллов {recorder.kills})"
        )
    print(
        f"  событий: движение={len(battle.events.movements)}, "
        f"выстрелы={len(battle.events.shots)}, "
        f"попадания={len(battle.events.hits)}, "
        f"урон={len(battle.damage_events)}, "
        f"киллы={len(battle.events.kills)}"
    )
    projectiles = Counter(item.outcome for item in battle.projectiles)
    captured = sum(1 for e in battle.base_events if e.action == "captured")
    print(
        f"  снаряды: в танк={projectiles['tank']}, "
        f"в землю/объект={projectiles['ground_or_object']}, "
        f"без точки разрыва={projectiles['no_end_point']}; "
        f"захватов баз={captured} (событий {len(battle.base_events)}); "
        f"разрушено объектов={len(battle.destructions)}"
    )
    dealt_mark = "OK" if validation.get("damage_dealt_match") else "!"
    received_mark = "OK" if validation.get("damage_received_match") else "!"
    if validation.get("results_available"):
        print(
            f"  проверка урона: нанесён "
            f"{validation.get('damage_dealt_replay')}/"
            f"{validation.get('damage_dealt_results')} [{dealt_mark}], "
            f"получен {validation.get('damage_received_replay')}/"
            f"{validation.get('damage_received_results')} [{received_mark}]"
        )
        mismatches = validation.get("damage_attribution_mismatches") or []
        if mismatches:
            print(
                "  расхождения атрибуции урона: "
                + ", ".join(mismatches)
            )
        reconciled = validation.get("reconciled_damage_events") or 0
        if reconciled:
            print(
                f"  восстановлено слитых кадров HP: {reconciled} "
                f"(помечены estimated)"
            )
        if validation.get("self_damage_total"):
            print(
                f"  самоурон (не входит в нанесённый): "
                f"{validation['self_damage_total']}"
            )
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
        description=(
            "Декодер реплеев WoT Blitz (.tbreplay) без внешних зависимостей. "
            "Извлекает движение, выстрелы, попадания, урон и уничтожения."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help=(
            "файлы .tbreplay и/или папки с ними (по умолчанию текущая папка)"
        ),
    )
    parser.add_argument(
        "-o",
        "--out",
        default="replay_out",
        help="папка для результатов (по умолчанию replay_out)",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="искать реплеи во вложенных папках",
    )
    parser.add_argument(
        "--no-movement",
        action="store_true",
        help="не писать movement.csv (самый большой файл)",
    )
    parser.add_argument(
        "--turret",
        action="store_true",
        help="писать turret.csv с поворотами башни",
    )
    parser.add_argument(
        "--visibility",
        action="store_true",
        help="писать visibility.csv с отметками видимости",
    )
    parser.add_argument(
        "--tracer-paths",
        action="store_true",
        help="писать tracer_paths.csv с точками траектории каждого снаряда",
    )
    parser.add_argument(
        "--no-combined",
        action="store_true",
        help="не писать общие all_battles.csv/all_players.csv",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="не печатать отчёт по каждому бою",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    files = _collect_files(args.paths, args.recursive)
    if not files:
        print("Реплеи .tbreplay не найдены.", file=sys.stderr)
        return 2

    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)

    used_folders: set[str] = set()
    failures = 0
    parsed = 0
    checked = matches_dealt = matches_received = 0

    # Бой не хранится после экспорта: в памяти одновременно только один.
    with ExitStack() as stack:
        combined = (
            None if args.no_combined
            else stack.enter_context(CombinedWriter(out_root))
        )
        for index, path in enumerate(files, start=1):
            try:
                battle = parse_replay(path)
            except Exception as exc:  # noqa: BLE001 - CLI должен продолжить пачку
                failures += 1
                print(
                    f"[{index}/{len(files)}] ОШИБКА {path.name}: {exc}",
                    file=sys.stderr,
                )
                if not args.quiet:
                    traceback.print_exc()
                continue

            folder_name = _safe_folder_name(path, used_folders)
            summary = export_battle(
                battle,
                out_root / folder_name,
                movement=not args.no_movement,
                turret=args.turret,
                visibility=args.visibility,
                tracer_paths=args.tracer_paths,
            )
            if combined:
                combined.add(battle)
            parsed += 1
            if battle.validation.get("results_available"):
                checked += 1
                matches_dealt += bool(battle.validation.get("damage_dealt_match"))
                matches_received += bool(battle.validation.get("damage_received_match"))
            if not args.quiet:
                _print_battle_report(battle, index, len(files))
                print(f"  папка: {summary['folder']}")
            del battle, summary

    if parsed and not args.no_combined and not args.quiet:
        print()
        print(f"Общие таблицы: {out_root / 'all_battles.csv'}, "
              f"{out_root / 'all_players.csv'}")

    if not args.quiet:
        print()
        print(
            f"Итого: разобрано {parsed} из {len(files)}, "
            f"ошибок {failures}; "
            f"с battle_results: {checked}; "
            f"урон нанесён совпал в {matches_dealt}/{checked}, "
            f"получен — в {matches_received}/{checked}."
        )

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
