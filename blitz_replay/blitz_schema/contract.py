"""Контракт: что декодер blitz_replay предполагает о протоколе клиента.

Каждое правило — факт, на который опирается код, и место, где он используется.
`check` сверяет правила со схемой конкретной версии клиента. Если правило
нарушено, декодер для этой версии нельзя считать корректным, пока не поправлен
указанный в «где используется» код.

Это единственное место, которое надо обновлять, когда декодер начинает опираться
на новый факт о формате.
"""

from __future__ import annotations

from dataclasses import dataclass

from blitz_replay import protocol as p


@dataclass(frozen=True)
class FieldRule:
    file: str
    message: str
    name: str
    number: int
    used_by: str

    @property
    def key(self) -> tuple:
        return ("proto", self.file, self.message, self.number)

    def describe(self) -> str:
        return f"{self.message}.{self.name} = {self.number}"


@dataclass(frozen=True)
class SizeRule:
    cls: str
    kind: str  # methods | properties
    ident: int
    size: int | None  # None = переменная длина (в таблице отрицательное число)
    used_by: str
    meaning: str

    @property
    def key(self) -> tuple:
        return ("layout", self.cls, self.kind, self.ident)

    def describe(self) -> str:
        what = "переменная длина" if self.size is None else f"{self.size} байт"
        return f"{self.cls}.{self.kind}[{self.ident}] = {what} ({self.meaning})"


ARENA = "UpdateArena.proto"
RESULTS = "BattleResultsClient.proto"


def _arena_dispatch_rules() -> list[FieldRule]:
    return [
        FieldRule(ARENA, "UpdateArena", name, number, "protocol.ARENA_EVENTS")
        for name, number in p.ARENA_EVENTS.values()
    ]


def _fields(file: str, message: str, used_by: str, **names: int) -> list[FieldRule]:
    return [FieldRule(file, message, n, num, used_by) for n, num in names.items()]


FIELD_RULES: list[FieldRule] = [
    *_arena_dispatch_rules(),
    *_fields(ARENA, "VehicleInfo", "arena._parse_roster",
             vehicle_id=1, name=3, team=4, account_db_id=7),
    *_fields(ARENA, "StrategicPointStatus", "arena._base_capture",
             base_id=1, capture_points=4, capture_stopped=5, player_on_point=6,
             owning_team=7, invading_team=8),
    *_fields(ARENA, "WinPoints", "arena._score", points=2, team_index=3),
    *_fields(ARENA, "VehicleKilled", "arena._kill",
             victim_id=1, killer_id=2, assist_id=3),
    *_fields(ARENA, "VehicleStatisticsInfo", "arena._kill_confirmations",
             vehicle_id=1, kills=2),
    *_fields(ARENA, "ReloadTimeUpdate", "arena._reload",
             vehicle_id=1, reload_state=2, time_left=3, clip_size_left=4),
    *_fields(ARENA, "Period", "arena._period",
             period=1, period_time_left=2, period_length=3, winner_team=5,
             finish_reason=6),
    *_fields(RESULTS, "BattleResultsClient", "results.parse_battle_results",
             winnerTeam=3, finishReason=4, players=201, vehicles=301),
    *_fields(RESULTS, "PlayerInfo", "results.parse_battle_results", name=1, team=3),
    *_fields(RESULTS, "VehiclePublicResults", "results.ResultField",
             health=1, credits=2, xp=3, shots=4, directHits=5, damageDealt=8,
             damageAssistedRadio=9, damageAssistedTrack=10, damageReceived=11,
             mileage=23, accountDBID=101, team=102, serializedVehType=103),
]

SIZE_RULES: list[SizeRule] = [
    SizeRule("Vehicle", "methods", 2, 7, "events._on_health", "HP: i16 + атакующий u32 + флаги u8"),
    SizeRule("Vehicle", "methods", 9, None, "events._on_hit", "попадание (в реплее 21 байт)"),
    SizeRule("Vehicle", "properties", 0, 1, "events._on_visibility", "видимость"),
    SizeRule("Vehicle", "properties", 2, 2, "events._on_turret", "поворот башни"),
    SizeRule("Vehicle", "properties", 3, 2, "events._on_health_snapshot", "снимок HP"),
    SizeRule("Avatar", "methods", 6, 3, "events._on_battle_end", "конец боя"),
    SizeRule("Avatar", "methods", 25, 16, "events._on_point", "конец трассы снаряда"),
    SizeRule("Avatar", "methods", 33, 34, "events._on_impact", "импакт снаряда"),
    SizeRule("Avatar", "methods", 35, 45, "events._on_shot", "выстрел"),
    SizeRule("Avatar", "methods", 55, None, "events._on_arena", "арена-событие (protobuf)"),
    *[
        SizeRule("AreaDestructibles", "properties", i, None, "events._on_nested_property",
                 "список разрушенных объектов сектора")
        for i in range(4)
    ],
]

CONTRACT_KEYS = {r.key for r in FIELD_RULES} | {r.key for r in SIZE_RULES}


@dataclass(frozen=True)
class Result:
    ok: bool
    rule: str
    used_by: str
    detail: str = ""


def check_fields(protos: dict) -> list[Result]:
    results = []
    for rule in FIELD_RULES:
        file = protos.get(rule.file)
        if file is None:
            results.append(Result(False, rule.describe(), rule.used_by, f"нет файла {rule.file}"))
            continue
        message = file["messages"].get(rule.message)
        if message is None:
            results.append(Result(False, rule.describe(), rule.used_by, "сообщение исчезло или переименовано"))
            continue
        field = message.get(str(rule.number))
        if field is None:
            where = [n for n, f in message.items() if f["name"] == rule.name]
            hint = f"поле теперь имеет номер {where[0]}" if where else "поле с таким номером отсутствует"
            results.append(Result(False, rule.describe(), rule.used_by, hint))
        elif field["name"] != rule.name:
            results.append(Result(
                False, rule.describe(), rule.used_by,
                f"под номером {rule.number} теперь поле «{field['name']}»",
            ))
        else:
            results.append(Result(True, rule.describe(), rule.used_by))
    return results


def check_layout(layout: dict) -> list[Result]:
    results = []
    for rule in SIZE_RULES:
        table = (layout.get(rule.cls) or {}).get(rule.kind)
        if table is None:
            results.append(Result(False, rule.describe(), rule.used_by, "класса или таблицы нет"))
            continue
        actual = table.get(str(rule.ident))
        if actual is None:
            results.append(Result(False, rule.describe(), rule.used_by, "такого id больше нет"))
            continue
        ok = (actual < 0) if rule.size is None else actual == rule.size
        detail = "" if ok else (
            f"в этой версии: {'переменная длина' if actual < 0 else str(actual) + ' байт'}"
        )
        results.append(Result(ok, rule.describe(), rule.used_by, detail))
    return results
