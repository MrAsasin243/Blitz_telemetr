"""summary.md — краткий отчёт по бою."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone

from ..battle import ReplayBattle, VehicleState

ACTION_TEXT = {
    "capture_start": "захват начат",
    "capture_progress": "захват продолжается",
    "progress_lost": "очки захвата сбиты",
    "capture_reset": "захват сброшен",
    "captured": "база захвачена",
}
OUTCOME_TEXT = {
    "tank": "Снарядов, попавших в танк",
    "ground_or_object": "Снарядов, разорвавшихся в землю или объект",
    "no_end_point": "Снарядов без записанной точки разрыва",
}


def md_escape(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def team_name(battle: ReplayBattle, team: int | None) -> str:
    return "?" if team is None else f"{battle.team_label(team)} ({team})"


def tank_label(battle: ReplayBattle, s: VehicleState) -> str:
    if s.tank_id is None:
        return "?"
    name = battle.meta.get("playerVehicleName")
    if s.account_id == battle.recorder_account and name:
        return f"{s.tank_id} ({name})"
    return str(s.tank_id)


def _vs_result(replay: int, result: int | None) -> str:
    return str(replay) if result is None or result == replay else f"{replay} (рез. {result})"


def _header(battle: ReplayBattle) -> list[str]:
    meta = battle.meta
    lines = [
        f"# Бой на карте {meta.get('mapName', '?')}", "",
        f"- Файл: `{battle.path.name}`",
        f"- Версия клиента: `{battle.header.client_version}`",
        f"- ID арены: `{battle.arena_unique_id}`",
    ]
    if meta.get("battleStartTime"):
        try:
            started = datetime.fromtimestamp(
                int(meta["battleStartTime"]), tz=timezone.utc
            ).strftime("%Y-%m-%d %H:%M:%S UTC")
            lines.append(f"- Начало боя: {started}")
        except (TypeError, ValueError, OSError):
            pass
    lines += [
        f"- Длительность: {battle.duration:.1f} c",
        f"- Победитель: {team_name(battle, battle.winner_team)}, "
        f"причина: {battle.finish_reason_name}",
    ]
    rec = battle.recorder
    if rec:
        lines.append(
            f"- Запись: {rec.nickname} "
            f"({team_name(battle, rec.team)}, танк {tank_label(battle, rec)})"
        )
    return lines + [""]


def _players(battle: ReplayBattle) -> list[str]:
    lines = [
        "## Игроки", "",
        "| Команда | Игрок | Танк | Урон | Получено | Убийства | Смерти | "
        "Выстрелы | Попадания | Пробития | Дистанция, м |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    ordered = sorted(
        battle.vehicle_list(),
        key=lambda s: (s.team or 0, -s.damage_dealt, s.nickname.lower()),
    )
    for s in ordered:
        you = " (вы)" if s.account_id == battle.recorder_account else ""
        lines.append(
            f"| {md_escape(team_name(battle, s.team))} "
            f"| {md_escape(s.nickname or f'#{s.entity_id}')}{you} "
            f"| {md_escape(tank_label(battle, s))} "
            f"| {_vs_result(s.damage_dealt, s.result_damage_dealt)} "
            f"| {_vs_result(s.damage_received, s.result_damage_received)} "
            f"| {s.kills} | {s.deaths} | {s.shots} | {s.hits} | {s.penetrations} "
            f"| {s.distance:.0f} |"
        )
    return lines + [""]


def _kills(battle: ReplayBattle) -> list[str]:
    lines = ["## Уничтожения", ""]
    for k in battle.events.kills:
        helper = f", помощь: {battle.name_of(k.assistant)}" if k.assistant else ""
        lines.append(
            f"- {k.time:8.3f} — **{battle.name_of(k.killer)}** "
            f"уничтожил **{battle.name_of(k.victim)}**{helper}"
        )
    if not battle.events.kills:
        lines.append("- Килл-события не найдены")
    return lines + [""]


def _objectives(battle: ReplayBattle) -> list[str]:
    lines = ["## Захват баз", ""]
    if not battle.base_events:
        return lines + ["- События захвата не найдены", ""]
    interesting = [e for e in battle.base_events if e.action != "capture_progress"]
    for e in interesting:
        team = battle.team_label(e.owner_team if e.action == "captured" else e.capturing_team)
        extra = f" (осталось {e.progress}%)" if e.action == "progress_lost" else ""
        lines.append(f"- {e.time:8.3f} — база {e.name}, {team}: {ACTION_TEXT[e.action]}{extra}")
    ticks = battle.events.score_ticks
    if ticks:
        last: dict[int | None, int | None] = {}
        for t in ticks:
            last[t.team] = t.points
        lines.append("- Последний счёт по командам: " + ", ".join(
            f"{battle.team_label(team)} — {pts}" for team, pts in sorted(last.items(), key=str)
        ))
    return lines + [""]


def _projectiles(battle: ReplayBattle) -> list[str]:
    counts = Counter(p.outcome for p in battle.projectiles)
    lines = ["## Снаряды и трассеры", ""]
    for outcome, text in OUTCOME_TEXT.items():
        lines.append(f"- {text}: {counts.get(outcome, 0)}")
    flights = [p.flight_time for p in battle.projectiles if p.flight_time is not None]
    if flights:
        lines.append(f"- Среднее время полёта (по баллистике): {sum(flights) / len(flights):.2f} c")
    lines += [
        "- Детали: `tracers.csv` (все снаряды), `bursts.csv` (разрывы не по танку)", "",
    ]
    return lines


def _destruction(battle: ReplayBattle) -> list[str]:
    lines = ["## Разрушения на карте", ""]
    total = len(battle.destructions)
    by_shell = sum(1 for d in battle.destructions if d.projectile is not None)
    chunks = len({d.event.entity for d in battle.destructions})
    lines.append(
        f"- Разрушено объектов: {total} в {chunks} секторах 100×100 м "
        f"(рядом с разрывом снаряда: {by_shell})"
    )
    lines += ["- Точное положение объекта в реплее не хранится: `destruction.csv`", ""]
    return lines


def _events_overview(battle: ReplayBattle) -> list[str]:
    ev = battle.events
    lines = [
        "## Сводка событий", "",
        f"- Пакетов: {battle.packet_count}",
        f"- Кадров движения: {len(ev.movements)}",
        f"- Выстрелов: {len(ev.shots)}",
        f"- Записей попаданий: {len(ev.hits)}",
        f"- Событий урона: {len(battle.damage_events)}",
        f"- Киллов: {len(ev.kills)}",
    ]
    if ev.score_ticks:
        last = ev.score_ticks[-1]
        lines.append(f"- Последний счёт: {last.points} у команды {last.team}")
    if ev.undecoded:
        lines.append(
            "- Не декодировано (топ-8 по числу, полный список в battle.json → "
            "diagnostics.undecoded): "
            + ", ".join(f"{k}×{v}" for k, v in ev.undecoded.most_common(8))
        )
    return lines + [""]


def _validation(battle: ReplayBattle) -> list[str]:
    v = battle.validation
    lines = ["## Проверка по battle_results.dat", ""]
    shots = (
        f"- Выстрелы: {v.get('shots_replay')} (пакетов: {v.get('shot_packets')}, "
        f"дублей: {v.get('duplicate_shots')})"
    )
    hits = f"- Попадания: {v.get('hits_replay')}, пробития: {v.get('penetrations_replay')}"
    if not v.get("results_available"):
        lines += [
            "- `battle_results.dat` в архиве отсутствует, поэтому сверить "
            "урон и статистику не с чем.",
            f"- Киллы по арена-событиям: {v.get('kills')}", shots, hits,
        ]
    else:
        def verdict(flag):
            return "совпадает" if flag else "РАСХОЖДЕНИЕ"

        lines += [
            f"- Урон нанесён: реплей {v.get('damage_dealt_replay')} / "
            f"результаты {v.get('damage_dealt_results')} "
            f"({verdict(v.get('damage_dealt_match'))})",
            f"- Урон получен: реплей {v.get('damage_received_replay')} / "
            f"результаты {v.get('damage_received_results')} "
            f"({verdict(v.get('damage_received_match'))})",
        ]
        if v.get("self_damage_total"):
            lines.append(
                f"- Самоурон: {v['self_damage_total']} "
                "(входит в полученный, не входит в нанесённый)"
            )
        if v.get("damage_attribution_mismatches"):
            lines.append(
                "- Расхождения атрибуции урона по игрокам: "
                + ", ".join(v["damage_attribution_mismatches"])
            )
        if v.get("reconciled_damage_events"):
            lines.append(
                f"- Слитых кадров HP, восстановленных по результатам: "
                f"{v['reconciled_damage_events']} (в damage.csv помечены estimated)"
            )
        lines += [
            f"- Киллы: {v.get('kills')} (подтверждений: {v.get('kills_confirmed')})",
            shots, hits,
        ]
    if v.get("winner_match") is not None:
        lines.append(
            f"- Победитель в пакетах и результатах: {verdict_winner(v['winner_match'])}"
        )
    if battle.warnings:
        lines += ["", "Предупреждения:"] + [f"- {w}" for w in battle.warnings]
    return lines + [""]


def verdict_winner(flag: bool) -> str:
    return "совпадает" if flag else "РАСХОЖДЕНИЕ"


def summary_markdown(battle: ReplayBattle) -> str:
    sections = (
        _header, _players, _kills, _objectives, _projectiles, _destruction,
        _events_overview, _validation,
    )
    lines: list[str] = []
    for section in sections:
        lines.extend(section(battle))
    return "\n".join(lines)
