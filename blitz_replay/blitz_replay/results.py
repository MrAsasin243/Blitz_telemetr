"""Разбор battle_results.dat (protobuf внутри pickle)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any

from .pickle_safe import PickleFormatError, parse_battle_results_dat
from .proto import (
    ProtoError,
    ProtoField,
    WIRE_LENGTH,
    WIRE_VARINT,
    all_fields,
    first_field,
    read_fields,
    varint_dict,
)

# Поля 1 и 11 проверены на реальных реплеях 26.x:
#   field 1  — текущее HP (отсутствует у уничтоженных);
#   field 11 — полученный урон.
# Тогда стартовое HP = field 1 + field 11, а для уничтоженных — field 11.
_MAX_REASONABLE_HP = 10_000_000


class ResultField(IntEnum):
    """Номера полей сообщения VehiclePublicResults из BattleResultsClient.proto.

    Имена и номера взяты из схемы, вшитой в клиент (tools/blitz_schema).
    Проверка актуальности для новой версии клиента: `python -m tools.blitz_schema check`.
    """

    HEALTH = 1
    CREDITS = 2
    XP = 3
    SHOTS = 4
    DIRECT_HITS = 5
    EXPLOSION_HITS = 6
    PIERCINGS = 7
    DAMAGE_DEALT = 8
    DAMAGE_ASSISTED_RADIO = 9
    DAMAGE_ASSISTED_TRACK = 10
    DAMAGE_RECEIVED = 11
    KILLS = 18
    MILEAGE = 23  # метры; ранее ошибочно читалось как опыт
    LIFE_TIME = 24


class BattleResultsError(ValueError):
    """battle_results.dat не удалось разобрать."""


@dataclass
class PlayerResult:
    account_id: int
    nickname: str
    team: int | None


@dataclass
class VehicleResult:
    entity_id: int
    account_id: int | None
    nickname: str
    team: int | None
    tank_id: int | None
    current_hp: int | None
    damage_received: int
    initial_hp: int | None
    raw_fields: dict[int, list[int]] = field(default_factory=dict)

    @property
    def destroyed(self) -> bool:
        return self.current_hp == 0 or (
            self.current_hp is None and self.damage_received > 0
        )

    def field(self, number: int | ResultField, default: int | None = None) -> int | None:
        values = self.raw_fields.get(number)
        return values[0] if values else default


@dataclass
class BattleResults:
    arena_unique_id: int
    players: list[PlayerResult]
    vehicles: list[VehicleResult]
    winner_team: int | None
    finish_reason: int | None
    raw_top_fields: list[ProtoField] = field(default_factory=list)


def _read_current_hp(value: int | None) -> int | None:
    if value is None:
        return None
    if value > _MAX_REASONABLE_HP:
        return None
    return value


def parse_battle_results(data: bytes | None) -> BattleResults | None:
    if not data:
        return None
    try:
        arena_unique_id, protobuf = parse_battle_results_dat(data)
    except PickleFormatError as exc:
        raise BattleResultsError(str(exc)) from exc

    try:
        top_fields = read_fields(protobuf)
    except ProtoError as exc:
        raise BattleResultsError(f"protobuf в battle_results.dat: {exc}") from exc

    players: dict[int, PlayerResult] = {}
    for envelope in all_fields(top_fields, 201, WIRE_LENGTH):
        try:
            env_fields = read_fields(envelope.data)
        except ProtoError:
            continue
        account_id = first_field(env_fields, 1, WIRE_VARINT)
        nested = first_field(env_fields, 2, WIRE_LENGTH)
        if account_id is None or account_id.varint is None or nested is None:
            continue
        try:
            player_fields = read_fields(nested.data)
        except ProtoError:
            continue
        nickname_field = first_field(player_fields, 1, WIRE_LENGTH)
        team_field = first_field(player_fields, 3, WIRE_VARINT)
        nickname = nickname_field.as_str() if nickname_field else ""
        team = team_field.varint if team_field else None
        players[account_id.varint] = PlayerResult(account_id.varint, nickname, team)

    vehicles: list[VehicleResult] = []
    for envelope in all_fields(top_fields, 301, WIRE_LENGTH):
        try:
            env_fields = read_fields(envelope.data)
        except ProtoError:
            continue
        entity_field = first_field(env_fields, 1, WIRE_VARINT)
        nested = first_field(env_fields, 2, WIRE_LENGTH)
        if entity_field is None or entity_field.varint is None or nested is None:
            continue
        try:
            vehicle_fields = read_fields(nested.data)
        except ProtoError:
            continue
        raw = varint_dict(vehicle_fields)
        account_id = (raw.get(101) or [None])[0]
        team = (raw.get(102) or [None])[0]
        tank_id = (raw.get(103) or [None])[0]
        current_hp = _read_current_hp((raw.get(1) or [None])[0])
        damage_received = (raw.get(11) or [0])[0]
        if current_hp is None:
            initial_hp = damage_received if damage_received > 0 else None
        else:
            initial_hp = current_hp + damage_received

        player = players.get(account_id) if account_id is not None else None
        vehicles.append(
            VehicleResult(
                entity_id=entity_field.varint,
                account_id=account_id,
                nickname=player.nickname if player else "",
                team=team,
                tank_id=tank_id,
                current_hp=current_hp,
                damage_received=damage_received,
                initial_hp=initial_hp,
                raw_fields=raw,
            )
        )

    winner_field = first_field(top_fields, 3, WIRE_VARINT)
    reason_field = first_field(top_fields, 4, WIRE_VARINT)
    return BattleResults(
        arena_unique_id=arena_unique_id,
        players=list(players.values()),
        vehicles=vehicles,
        winner_team=winner_field.varint if winner_field else None,
        finish_reason=reason_field.varint if reason_field else None,
        raw_top_fields=top_fields,
    )
