#!/usr/bin/env python3
"""Convert a WoT Blitz .tbreplay into a compact browser-playable JSON timeline.

Uses only Python's standard library. The parser intentionally exports only fields
whose meanings are understood by the Blitz_telemetr reverse-engineering project.
Unknown packet types are counted, not guessed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import struct
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterator

MAGIC = 0x12345678
GAME_ENTITY = 0x111DFEFD
UNKNOWN_ENTITY = 0xFFFFFFFF


def read_quirky_length(data: bytes, offset: int) -> tuple[int, int]:
    if offset >= len(data):
        raise ValueError("Header string length is truncated")
    first = data[offset]
    offset += 1
    if first != 0xFF:
        return first, offset
    if offset + 3 > len(data):
        raise ValueError("Extended string length is truncated")
    length = data[offset] | (data[offset + 1] << 8)
    marker = data[offset + 2]
    if marker != 0:
        raise ValueError(f"Unexpected extended-length marker: {marker}")
    return length, offset + 3


def parse_header(data: bytes) -> dict[str, Any]:
    if len(data) < 16:
        raise ValueError("data.replay is too short")
    magic, unknown = struct.unpack_from("<IQ", data, 0)
    if magic != MAGIC:
        raise ValueError(f"Invalid replay magic: 0x{magic:08x}")
    offset = 12
    size, offset = read_quirky_length(data, offset)
    client_hash = data[offset:offset + size].decode("ascii", "replace")
    offset += size
    size, offset = read_quirky_length(data, offset)
    client_version = data[offset:offset + size].decode("ascii", "replace")
    offset += size
    if offset >= len(data):
        raise ValueError("Replay header has no extra byte")
    extra = data[offset]
    return {
        "magic": magic,
        "unknown_u64": unknown,
        "client_hash": client_hash,
        "client_version": client_version,
        "extra_byte": extra,
        "packet_start": offset + 1,
    }


def iter_packets(data: bytes, start: int) -> Iterator[tuple[int, int, float, bytes]]:
    offset = start
    index = 0
    while offset < len(data):
        if offset + 12 > len(data):
            raise ValueError(f"Trailing {len(data) - offset} bytes after final packet")
        length, packet_type, clock = struct.unpack_from("<IIf", data, offset)
        body_start = offset + 12
        body_end = body_start + length
        if body_end > len(data):
            raise ValueError(f"Packet {index} exceeds data.replay bounds")
        yield index, packet_type, float(clock), data[body_start:body_end]
        offset = body_end
        index += 1


def read_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    for _ in range(10):
        if offset >= len(data):
            raise ValueError("Truncated protobuf varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, offset
        shift += 7
    raise ValueError("Protobuf varint exceeds 10 bytes")


def proto_fields(data: bytes) -> list[tuple[int, int, Any]]:
    result: list[tuple[int, int, Any]] = []
    offset = 0
    while offset < len(data):
        tag, offset = read_varint(data, offset)
        number, wire = tag >> 3, tag & 7
        if number == 0:
            raise ValueError("Invalid protobuf field number 0")
        if wire == 0:
            value, offset = read_varint(data, offset)
        elif wire == 1:
            if offset + 8 > len(data):
                raise ValueError("Truncated protobuf fixed64")
            value = data[offset:offset + 8]
            offset += 8
        elif wire == 2:
            size, offset = read_varint(data, offset)
            if size > len(data) - offset:
                raise ValueError("Truncated protobuf length-delimited field")
            value = data[offset:offset + size]
            offset += size
        elif wire == 5:
            if offset + 4 > len(data):
                raise ValueError("Truncated protobuf fixed32")
            value = data[offset:offset + 4]
            offset += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type {wire}")
        result.append((number, wire, value))
    return result


def first(fields: list[tuple[int, int, Any]], number: int, wire: int | None = None):
    for no, wt, value in fields:
        if no == number and (wire is None or wt == wire):
            return value
    return None


def all_fields(fields: list[tuple[int, int, Any]], number: int, wire: int | None = None):
    return [v for no, wt, v in fields if no == number and (wire is None or wt == wire)]


# UpdateArena oneof contract from Blitz_telemetr/blitz_replay/protocol.py
# (client schema 26.12.1_ruby). Event type and oneof field are not always equal.
ARENA_EVENTS = {
    1: ("vehicle_list", 1),
    3: ("period", 3),
    4: ("statistics", 4),
    5: ("vehicle_statistics", 5),
    6: ("vehicle_killed", 6),
    7: ("avatar_ready", 7),
    12: ("strategic_point_status", 11),
    13: ("win_points", 12),
    15: ("reload_time", 14),
    16: ("observed_status", 15),
    17: ("reload_time_list", 16),
    18: ("game_mode_data", 17),
    23: ("battle_hints_info", 20),
    25: ("battle_chat_config", 22),
}
VERIFIED_CLIENT_VERSIONS = {"26.12.1_ruby"}


def _nested_entries(fields):
    result = []
    for blob in all_fields(fields, 1, 2):
        try:
            result.append(proto_fields(blob))
        except ValueError:
            continue
    return result


def _as_float32(raw):
    return struct.unpack("<f", raw)[0] if isinstance(raw, (bytes, bytearray)) and len(raw) == 4 else None


def _as_float64(raw):
    return struct.unpack("<d", raw)[0] if isinstance(raw, (bytes, bytearray)) and len(raw) == 8 else None


def _protobuf_to_json(fields):
    """Preserve unknown schema-backed arena payloads without guessing meanings."""
    out = {}
    for number, wire, value in fields:
        key = str(number)
        if wire == 0:
            value_out = int(value)
        elif wire == 1:
            value_out = _as_float64(value)
            if value_out is None:
                value_out = value.hex()
        elif wire == 5:
            value_out = _as_float32(value)
            if value_out is None:
                value_out = value.hex()
        else:
            try:
                nested = proto_fields(value)
                value_out = _protobuf_to_json(nested) if nested else {"bytes_hex": value.hex()}
            except ValueError:
                value_out = {"bytes_hex": value.hex()}
        if key in out:
            if not isinstance(out[key], list):
                out[key] = [out[key]]
            out[key].append(value_out)
        else:
            out[key] = value_out
    return out


def decode_arena(payload: bytes) -> dict[str, Any] | None:
    """Decode an UpdateArena event using the current client's oneof mapping."""
    if len(payload) < 2:
        return None
    event_type = payload[0]
    length = payload[1]
    header = 2
    if length == 0xFF:
        if len(payload) < 5:
            return None
        length = payload[2] | (payload[3] << 8) | (payload[4] << 16)
        header = 5
    if length > len(payload) - header:
        return None
    try:
        body_fields = proto_fields(payload[header:header + length])
    except ValueError:
        return None

    payload_field = None
    payload_fields = None
    for number, wire, value in body_fields:
        if wire == 2:
            payload_field = number
            try:
                payload_fields = proto_fields(value)
            except ValueError:
                payload_fields = None
            break
    if payload_fields is None:
        payload_fields = body_fields

    kind, expected_field = ARENA_EVENTS.get(event_type, (f"event_{event_type}", None))
    values: dict[str, Any]

    if event_type == 1:  # vehicle_list: roster of players/vehicles
        players = []
        for fields in _nested_entries(payload_fields):
            entity_id = first(fields, 1, 0)
            nickname = first(fields, 3, 2)
            team = first(fields, 4, 0)
            account = first(fields, 7, 0)
            if entity_id is None:
                continue
            players.append({
                "entity_id": int(entity_id),
                "nickname": nickname.decode("utf-8", "replace") if nickname else "",
                "team": int(team) if team is not None else None,
                "has_account_id": account is not None,
            })
        values = {"players": players}
    elif event_type == 3:  # Period
        time_left = _as_float64(first(payload_fields, 2, 1))
        values = {
            "period": first(payload_fields, 1, 0) or 0,
            "time_left": time_left,
            "length": first(payload_fields, 3, 0) or 0,
            "winner_team": first(payload_fields, 5, 0),
            "finish_reason": first(payload_fields, 6, 0),
        }
    elif event_type == 4:  # Statistics: vehicle IDs
        ids = []
        for fields in _nested_entries(payload_fields):
            value = first(fields, 1, 0)
            if value is not None:
                ids.append(int(value))
        values = {"vehicle_entities": ids}
    elif event_type == 5:  # VehicleStatistics: kill confirmations
        entries = []
        for fields in _nested_entries(payload_fields):
            player = first(fields, 1, 0)
            if player is not None:
                entries.append({"player": int(player), "count": int(first(fields, 2, 0) or 0)})
        values = {"confirmations": entries}
    elif event_type == 6:  # VehicleKilled
        values = {
            "victim": first(payload_fields, 1, 0),
            "killer": first(payload_fields, 2, 0),
            "assistant": first(payload_fields, 3, 0),
            "reason": first(payload_fields, 4, 0),
            "ammo_explosion": bool(first(payload_fields, 5, 0) or 0),
        }
    elif event_type == 7:  # AvatarReady
        values = {"player": first(payload_fields, 1, 0)}
    elif event_type == 12:  # StrategicPointStatus
        values = {
            "base": int(first(payload_fields, 1, 0) or 0),
            "progress": int(first(payload_fields, 4, 0) or 0),
            "capture_stopped": bool(first(payload_fields, 5, 0) or 0),
            "player_on_point": bool(first(payload_fields, 6, 0) or 0),
            "owner_team": first(payload_fields, 7, 0),
            "capturing_team": first(payload_fields, 8, 0),
        }
    elif event_type == 13:  # WinPoints
        values = {"points": first(payload_fields, 2, 0), "team": first(payload_fields, 3, 0)}
    elif event_type in (15, 17):  # ReloadTime / ReloadTimeList
        updates = []
        for fields in _nested_entries(payload_fields):
            updates.append({
                "vehicle": first(fields, 1, 0),
                "reload_state": first(fields, 2, 0) or 0,
                "time_left": _as_float32(first(fields, 3, 5)),
                "clip_size_left": first(fields, 4, 0) or 0,
            })
        values = {"updates": updates}
    else:
        values = {"raw_fields": _protobuf_to_json(payload_fields)}

    return {
        "event_type": event_type,
        "kind": kind,
        "payload_field": payload_field,
        "expected_payload_field": expected_field,
        "values": values,
    }


# Safe, deliberately narrow parser for the known pickle-2 envelope in
# battle_results.dat. Never invoke pickle.loads() on an untrusted replay.
def parse_results_pickle(data: bytes | None) -> tuple[int, bytes] | None:
    if not data:
        return None
    if len(data) < 8 or data[0:2] != b"\x80\x02":
        raise ValueError("Unsupported battle_results.dat pickle header")
    offset = 2
    opcode = data[offset]
    offset += 1
    if opcode == 0x8A:  # LONG1
        if offset >= len(data):
            raise ValueError("Truncated battle_results.dat LONG1")
        size = data[offset]
        offset += 1
        if not 1 <= size <= 9 or offset + size > len(data):
            raise ValueError("Invalid battle_results.dat LONG1 length")
        arena_id = int.from_bytes(data[offset:offset + size], "little")
        offset += size
    elif opcode in (0x49, 0x4C):  # INT / LONG, newline-terminated
        end = data.find(b"\n", offset)
        if end < 0 or end - offset > 21:
            raise ValueError("Truncated battle_results.dat integer")
        arena_id = int(data[offset:end].decode("ascii").rstrip("L"), 10)
        offset = end + 1
    else:
        raise ValueError(f"Unexpected pickle opcode 0x{opcode:02x}")
    if offset >= len(data) or data[offset] != 0x54:  # BINSTRING
        raise ValueError("Expected BINSTRING in battle_results.dat")
    offset += 1
    if offset + 4 > len(data):
        raise ValueError("Truncated battle_results.dat BINSTRING length")
    size = struct.unpack_from("<i", data, offset)[0]
    offset += 4
    if size < 0 or size > len(data) - offset:
        raise ValueError("Invalid battle_results.dat BINSTRING length")
    return arena_id, data[offset:offset + size]


def decode_battle_results(data: bytes | None) -> dict[str, Any] | None:
    parsed = parse_results_pickle(data)
    if parsed is None:
        return None
    arena_id, protobuf = parsed
    fields = proto_fields(protobuf)
    players = {}
    for envelope in all_fields(fields, 201, 2):
        try:
            wrapper = proto_fields(envelope)
            account = first(wrapper, 1, 0)
            nested = first(wrapper, 2, 2)
            if account is None or nested is None:
                continue
            player_fields = proto_fields(nested)
            name = first(player_fields, 1, 2)
            team = first(player_fields, 3, 0)
            players[int(account)] = {
                "nickname": name.decode("utf-8", "replace") if name else "",
                "team": team,
            }
        except (ValueError, TypeError):
            continue

    vehicles = []
    for envelope in all_fields(fields, 301, 2):
        try:
            wrapper = proto_fields(envelope)
            entity = first(wrapper, 1, 0)
            nested = first(wrapper, 2, 2)
            if entity is None or nested is None:
                continue
            raw = proto_fields(nested)
            result = {}
            for number, _wire, value in raw:
                if _wire == 0:
                    result.setdefault(number, []).append(int(value))
            one = lambda n: (result.get(n) or [None])[0]
            account, team, tank_id = one(101), one(102), one(103)
            player = players.get(account, {})
            health = one(1)
            received = one(11) or 0
            current_hp = health if health is not None and health <= 10_000_000 else None
            initial_hp = received if current_hp is None and received > 0 else (
                current_hp + received if current_hp is not None else None
            )
            vehicles.append({
                "entity_id": int(entity),
                "nickname": player.get("nickname", ""),
                "team": team if team is not None else player.get("team"),
                "tank_id": tank_id,
                "current_hp": current_hp,
                "initial_hp": initial_hp,
                "damage_received": int(received),
                "stats": {
                    "credits": one(2),
                    "xp": one(3),
                    "shots": one(4),
                    "direct_hits": one(5),
                    "explosion_hits": one(6),
                    "piercings": one(7),
                    "damage_dealt": one(8),
                    "spotting_assist": one(9),
                    "tracking_assist": one(10),
                    "mileage_m": one(23),
                    "life_time_s": one(24),
                    "kills": one(18),
                },
            })
        except (ValueError, TypeError):
            continue

    winner = first(fields, 3, 0)
    reason = first(fields, 4, 0)
    return {
        "arena_unique_id": arena_id,
        "winner_team": winner,
        "finish_reason": reason,
        "vehicles": vehicles,
    }

def add_event(events: list[dict[str, Any]], t: float, seq: int, kind: str, **values):
    item = {"t": round(t, 4), "seq": seq, "type": kind}
    item.update(values)
    events.append(item)


def compact_float(value: float, places: int = 3) -> float:
    if not math.isfinite(value):
        return 0.0
    return round(float(value), places)


def convert_replay(input_path: Path, source_name: str | None = None) -> dict[str, Any]:
    with zipfile.ZipFile(input_path, "r") as archive:
        names = set(archive.namelist())
        if "data.replay" not in names:
            raise ValueError("Archive does not contain data.replay")
        data = archive.read("data.replay")
        meta = json.loads(archive.read("meta.json").decode("utf-8")) if "meta.json" in names else {}
        results_data = archive.read("battle_results.dat") if "battle_results.dat" in names else None
        has_results = bool(results_data)

    header = parse_header(data)
    packet_counts: Counter[int] = Counter()
    method_counts: Counter[int] = Counter()
    property_counts: Counter[int] = Counter()
    event_counts: Counter[str] = Counter()
    arena_type_counts: Counter[int] = Counter()
    tracks: dict[str, list[list[Any]]] = defaultdict(list)
    vehicles: dict[int, dict[str, Any]] = {}
    events: list[dict[str, Any]] = []
    creations: dict[int, dict[str, Any]] = {}
    roster_ids: set[int] = set()
    first_clock = None
    last_clock = 0.0
    packet_count = 0
    parse_warnings: list[str] = []
    client_version = str(meta.get("version") or header["client_version"])
    results = None
    if client_version not in VERIFIED_CLIENT_VERSIONS:
        parse_warnings.append(
            f"Клиент {client_version or 'UNKNOWN'} не отмечен проверенным в актуальном "
            "blitz_replay/verified_versions.json; трактовка отдельных полей требует проверки."
        )
    if has_results:
        try:
            results = decode_battle_results(results_data)
        except (ValueError, struct.error) as exc:
            parse_warnings.append(f"battle_results.dat не разобран: {exc}")

    def vehicle(entity_id: int) -> dict[str, Any]:
        if entity_id not in vehicles:
            vehicles[entity_id] = {
                "entity_id": entity_id,
                "nickname": f"#{entity_id}",
                "team": None,
                "is_recorder": False,
                "spawn": None,
                "max_hp": None,
                "final_hp": None,
                "tank_id": None,
                "battle_results": None,
            }
        return vehicles[entity_id]

    for packet_index, packet_type, clock, payload in iter_packets(data, header["packet_start"]):
        packet_count += 1
        packet_counts[packet_type] += 1
        first_clock = clock if first_clock is None else min(first_clock, clock)
        last_clock = max(last_clock, clock)

        if packet_type == 5 and len(payload) >= 26:
            try:
                entity_id, entity_type, x, y, z = struct.unpack_from("<IH8x3f", payload, 0)
            except struct.error:
                continue
            if entity_type == 2:
                v = vehicle(entity_id)
                spawn = [compact_float(x), compact_float(y), compact_float(z)]
                if v["spawn"] is None:
                    v["spawn"] = spawn
                creations[entity_id] = {"entity_type": entity_type, "spawn": spawn}
            continue

        if packet_type == 10 and len(payload) == 49:
            entity_id, x, y, z, ex, ey, ez, yaw, pitch, roll, volatile = struct.unpack("<I8x9fB", payload)
            if entity_id == GAME_ENTITY:
                continue
            v = vehicle(entity_id)
            row = [
                round(clock, 4), compact_float(x), compact_float(y), compact_float(z),
                compact_float(yaw, 5), compact_float(pitch, 5), compact_float(roll, 5),
                int(bool(volatile)),
            ]
            track = tracks[str(entity_id)]
            # Keep all frames; duplicate timestamps are useful for deterministic packet-order playback.
            track.append(row)
            if v["spawn"] is None:
                v["spawn"] = [row[1], row[2], row[3]]
            continue

        if packet_type == 7 and len(payload) >= 12:
            entity_id, prop, size = struct.unpack_from("<III", payload, 0)
            value = payload[12:12 + size]
            if size > len(payload) - 12:
                parse_warnings.append(f"packet {packet_index}: property length overrun")
                continue
            v = vehicle(entity_id)
            property_counts[prop] += 1
            if prop == 0 and size == 1:
                visible = bool(value[0])
                add_event(events, clock, packet_index, "visibility", entity_id=entity_id, visible=visible)
                event_counts["visibility"] += 1
            elif prop == 2 and size == 2:
                raw = struct.unpack("<h", value)[0]
                yaw = raw * math.pi / 32768.0
                add_event(events, clock, packet_index, "turret", entity_id=entity_id, yaw=compact_float(yaw, 5))
                event_counts["turret"] += 1
            elif prop == 3 and size == 2:
                hp = struct.unpack("<h", value)[0]
                if hp >= 0:
                    v["max_hp"] = max(v["max_hp"] or 0, hp)
                    v["final_hp"] = hp
                    add_event(events, clock, packet_index, "hp", entity_id=entity_id, hp=hp, source="snapshot")
                    event_counts["hp"] += 1
            continue

        if packet_type != 8 or len(payload) < 12:
            continue
        entity_id, method_id, declared = struct.unpack_from("<IIi", payload, 0)
        body = payload[12:]
        method_counts[method_id] += 1
        if declared != len(body):
            parse_warnings.append(f"packet {packet_index}: method {method_id} length mismatch")

        if method_id == 2 and len(body) == 7:
            hp, attacker, flags = struct.unpack("<hIB", body)
            hp = max(0, hp)
            v = vehicle(entity_id)
            v["final_hp"] = hp
            add_event(events, clock, packet_index, "hp", entity_id=entity_id, hp=hp,
                      attacker=None if attacker == UNKNOWN_ENTITY else attacker, flags=flags, source="update")
            event_counts["hp"] += 1
        elif method_id == 6 and len(body) == 3:
            winner, reason = body[0], body[1]
            add_event(events, clock, packet_index, "battle_end", winner_team=winner, reason=reason)
            event_counts["battle_end"] += 1
        elif method_id == 9 and len(body) == 21:
            shooter, target, _params, _extra, potential, applied = struct.unpack("<II3s7sHB", body)
            add_event(events, clock, packet_index, "hit", shooter=shooter, target=target,
                      potential_damage=int(potential), applied=bool(applied))
            event_counts["hit"] += 1
        elif method_id == 25 and len(body) == 16:
            projectile, x, y, z = struct.unpack("<I3f", body)
            add_event(events, clock, packet_index, "projectile_end", projectile_id=projectile,
                      position=[compact_float(x), compact_float(y), compact_float(z)])
            event_counts["projectile_end"] += 1
        elif method_id == 35 and len(body) == 45:
            shooter, projectile, flags, ox, oy, oz, vx, vy, vz, gravity, speed, _tail = struct.unpack("<IIB8f4s", body)
            add_event(events, clock, packet_index, "shot", shooter=shooter, projectile_id=projectile,
                      flags=flags, origin=[compact_float(ox), compact_float(oy), compact_float(oz)],
                      velocity=[compact_float(vx), compact_float(vy), compact_float(vz)],
                      gravity=compact_float(gravity, 4), speed=compact_float(speed, 3))
            event_counts["shot"] += 1
        elif method_id == 55 and body:
            decoded = decode_arena(body)
            if decoded is None:
                parse_warnings.append(f"packet {packet_index}: malformed arena event")
                continue
            event_type = decoded["event_type"]
            arena_type_counts[event_type] += 1
            kind = decoded["kind"]
            values = decoded["values"]
            expected_field = decoded["expected_payload_field"]
            actual_field = decoded["payload_field"]
            if expected_field is not None and actual_field not in (None, expected_field):
                parse_warnings.append(
                    f"packet {packet_index}: arena event {event_type} ({kind}) "
                    f"uses oneof field {actual_field}; expected {expected_field}"
                )
            if event_type == 1:  # vehicle_list / roster
                for player in values.get("players", []):
                    entity_id = int(player["entity_id"])
                    roster_ids.add(entity_id)
                    v = vehicle(entity_id)
                    v["nickname"] = player["nickname"] or v["nickname"]
                    v["team"] = player["team"]
                    v["has_account_id"] = player["has_account_id"]
                event_counts["roster"] += len(values.get("players", []))
            elif event_type == 4:  # statistics list: keep IDs for diagnostics
                values["vehicle_entities"] = [int(x) for x in values.get("vehicle_entities", [])]
                add_event(events, clock, packet_index, "statistics", **values)
                event_counts["statistics"] += 1
            elif event_type == 5:  # vehicle_statistics / kill confirmations
                for entry in values.get("confirmations", []):
                    add_event(events, clock, packet_index, "kill_confirmation", **entry)
                    event_counts["kill_confirmation"] += 1
            elif event_type == 6:  # vehicle_killed
                add_event(events, clock, packet_index, "kill", **values)
                event_counts["kill"] += 1
            elif event_type == 7:  # avatar_ready
                add_event(events, clock, packet_index, "avatar_ready", **values)
                event_counts["avatar_ready"] += 1
            elif event_type == 12:  # strategic_point_status
                add_event(events, clock, packet_index, "base", **values)
                event_counts["base"] += 1
            elif event_type == 13:  # win_points
                add_event(events, clock, packet_index, "score", **values)
                event_counts["score"] += 1
            elif event_type in (15, 17):  # reload_time / reload_time_list
                for update in values.get("updates", []):
                    add_event(events, clock, packet_index, "reload",
                              entity_id=update.get("vehicle"), source=kind, **update)
                    event_counts["reload"] += 1
            elif event_type == 3:
                add_event(events, clock, packet_index, "period", **values)
                event_counts["period"] += 1
            else:
                # Preserve schema-known but not yet semantically decoded arena data.
                add_event(events, clock, packet_index, "arena", arena_type=event_type,
                          arena_kind=kind, payload_field=actual_field, **values)
                event_counts[f"arena_{kind}"] += 1

    # Merge battle_results.dat values. It is parsed with a restricted pickle reader,
    # never pickle.loads(), and contains independently useful final statistics.
    result_by_id = {}
    result_vehicle_ids: set[int] = set()
    if results:
        for row in results.get("vehicles", []):
            entity_id = int(row["entity_id"])
            result_vehicle_ids.add(entity_id)
            result_by_id[entity_id] = row
            v = vehicle(entity_id)
            v["tank_id"] = row.get("tank_id")
            v["battle_results"] = row
            if row.get("team") is not None and v.get("team") is None:
                v["team"] = row["team"]
            if row.get("nickname") and (not v.get("nickname") or v["nickname"].startswith("#")):
                v["nickname"] = row["nickname"]
            if row.get("initial_hp") is not None:
                v["max_hp"] = row["initial_hp"]
            if row.get("current_hp") is not None:
                v["final_hp"] = row["current_hp"]
            elif row.get("initial_hp") is not None and row.get("damage_received", 0) > 0:
                v["final_hp"] = 0

    # The actual tank entity IDs come from type-2 entity creation, the arena roster,
    # and result records. Helper/camera entities are excluded below.
    tank_ids = set(creations) | roster_ids | result_vehicle_ids
    tank_ids.discard(GAME_ENTITY)
    tanks_only = {eid: vehicles[eid] for eid in tank_ids if eid in vehicles}
    filtered_tracks = {str(eid): tracks.get(str(eid), []) for eid in tank_ids if tracks.get(str(eid))}

    # Drop state events belonging to helpers and non-vehicle entities. Keep global arena events.
    filtered_events = []
    projectile_ids = {e.get("projectile_id") for e in events if e["type"] == "shot"}
    for e in events:
        kind = e["type"]
        if kind in ("hp", "turret", "visibility") and e.get("entity_id") not in tank_ids:
            continue
        if kind == "hit" and (e.get("shooter") not in tank_ids or e.get("target") not in tank_ids):
            continue
        if kind == "kill" and (e.get("victim") not in tank_ids):
            continue
        if kind == "shot" and e.get("shooter") not in tank_ids:
            continue
        if kind == "projectile_end" and e.get("projectile_id") not in projectile_ids:
            continue
        filtered_events.append(e)
    events = filtered_events

    # Account IDs in replay metadata are not needed for playback and are not exported.
    for entity_id, v in tanks_only.items():
        v["created_as_tank"] = entity_id in creations
        if v["final_hp"] is not None and v["max_hp"] is None:
            v["max_hp"] = v["final_hp"]
        v.pop("has_account_id", None)
        v["is_recorder"] = bool(meta.get("playerName") and v["nickname"] == meta.get("playerName"))

    # Sort discrete events by clock and packet order (packet sequence is the tie-breaker).
    events.sort(key=lambda e: (e["t"], e["seq"]))
    ordered_vehicles = sorted(tanks_only.values(), key=lambda v: (
        v["team"] if isinstance(v["team"], int) else 999,
        (v["nickname"] or "").lower(), v["entity_id"]))

    duration = float(meta.get("battleDuration") or last_clock or 0.0)
    movement_frames = sum(len(rows) for rows in filtered_tracks.values())
    team_counts = Counter(str(v["team"]) for v in ordered_vehicles if v["team"] is not None)
    source = source_name or input_path.name
    digest = hashlib.sha1((source + str(meta.get("arenaUniqueId", ""))).encode("utf-8")).hexdigest()[:10]
    return {
        "schema": "tank-agent-lab.replay.v2",
        "decoder": {
            "source": "MrAsasin243/Blitz_telemetr/blitz_replay",
            "upstream_commit": "2c2d430a3fc3ca783a59bb50f4eb42ceca1cf662",
            "arena_schema": "UpdateArena.proto / ARENA_EVENTS",
            "client_version_verified": client_version in VERIFIED_CLIENT_VERSIONS,
        },
        "id": re.sub(r"[^a-zA-Z0-9_-]+", "_", Path(source).stem)[:64] + "_" + digest,
        "source_filename": source,
        "meta": {
            "client_version": client_version,
            "map_name": meta.get("mapName", "unknown"),
            "map_id": meta.get("mapId"),
            "arena_unique_id": meta.get("arenaUniqueId"),
            "battle_start_time": meta.get("battleStartTime"),
            "duration": round(duration, 3),
            "player_name": meta.get("playerName"),
            "player_vehicle_name": meta.get("playerVehicleName"),
            "arena_bonus_type": meta.get("arenaBonusType"),
            "results_available": has_results,
            "results_decoded": results is not None,
        },
        "vehicles": ordered_vehicles,
        "results": results,
        "tracks": filtered_tracks,
        "events": events,
        "diagnostics": {
            "packet_count": packet_count,
            "packet_types": {str(k): v for k, v in sorted(packet_counts.items())},
            "method_counts": {str(k): v for k, v in sorted(method_counts.items())},
            "property_counts": {str(k): v for k, v in sorted(property_counts.items())},
            "decoded_event_counts": dict(event_counts),
            "arena_event_types": {str(k): v for k, v in sorted(arena_type_counts.items())},
            "battle_results_available": results is not None,
            "movement_entities": len(filtered_tracks),
            "movement_frames": movement_frames,
            "tracked_vehicles": sum(1 for rows in filtered_tracks.values() if rows),
            "roster_vehicles": sum(1 for v in ordered_vehicles if v["team"] is not None),
            "team_counts": dict(team_counts),
            "clock_end": round(last_clock, 3),
            "warnings": parse_warnings,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--source-name", default=None)
    args = parser.parse_args()
    try:
        result = convert_replay(args.input, args.source_name)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        temp = args.output.with_suffix(args.output.suffix + ".tmp")
        temp.write_text(json.dumps(result, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        temp.replace(args.output)
        summary = {
            "id": result["id"],
            "map": result["meta"]["map_name"],
            "duration": result["meta"]["duration"],
            "vehicles": len(result["vehicles"]),
            "tracked_vehicles": result["diagnostics"]["tracked_vehicles"],
            "movement_frames": result["diagnostics"]["movement_frames"],
            "events": len(result["events"]),
            "output_bytes": args.output.stat().st_size,
        }
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(f"Replay import failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
