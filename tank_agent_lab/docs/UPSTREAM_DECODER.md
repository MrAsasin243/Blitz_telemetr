# Synchronization with Blitz_telemetr

Tank Agent Lab 0.4.1 replay importer was checked against:

- Repository: `MrAsasin243/Blitz_telemetr`
- Path: `blitz_replay/blitz_replay`
- Upstream commit: `2c2d430a3fc3ca783a59bb50f4eb42ceca1cf662`
- Commit date: 2026-12-23
- Verified client version used by the supplied recordings: `26.12.1_ruby`

This file records the subset of the upstream decoder schema used by `tools/import_replay.py`. It is not a copy of the complete decoder.

## Arena event mapping

The first byte of an arena event is its event type. Its Protobuf payload is stored in a oneof field in `UpdateArena.proto`. Those numbers are not always equal.

| Event type | Kind | UpdateArena oneof field | Imported data |
|---:|---|---:|---|
| 1 | `vehicle_list` | 1 | roster, entity ID, nickname, team |
| 3 | `period` | 3 | period, time left, period length, winner, finish reason |
| 4 | `statistics` | 4 | vehicle entity IDs |
| 5 | `vehicle_statistics` | 5 | kill confirmations |
| 6 | `vehicle_killed` | 6 | victim, killer, assistant, reason, ammo-rack flag |
| 7 | `avatar_ready` | 7 | ready vehicle |
| 12 | `strategic_point_status` | 11 | base, progress, capturing team, owner, capture flags |
| 13 | `win_points` | 12 | team, points |
| 15 | `reload_time` | 14 | vehicle, reload state, seconds left, clip size left |
| 16 | `observed_status` | 15 | preserved generic Protobuf fields |
| 17 | `reload_time_list` | 16 | vehicle, reload state, seconds left, clip size left |
| 18 | `game_mode_data` | 17 | preserved generic Protobuf fields |
| 23 | `battle_hints_info` | 20 | preserved generic Protobuf fields |
| 25 | `battle_chat_config` | 22 | preserved generic Protobuf fields |

Known oneof payload-field mismatches are recorded in `diagnostics.warnings`. Unknown arena payloads are preserved as generic fields rather than assigned invented meanings.

## Entity method guard

`Avatar.methods[6]` is the battle-end event and has a 3-byte body. `Vehicle.methods[6]` is a different method with an 18-byte body. The importer recognizes battle end only for an exact 3-byte body; it must not treat a vehicle event with the same method ID as the match result.

## Battle result fields

The importer reads the known pickle-2 envelope with a restricted parser and never evaluates pickle opcodes. Result values use the checked field names:

| Field | Name | Exported key |
|---:|---|---|
| 2 | credits | `credits` |
| 3 | xp | `xp` |
| 4 | shots | `shots` |
| 5 | directHits | `direct_hits` |
| 6 | explosionHits | `explosion_hits` |
| 7 | piercings | `piercings` |
| 8 | damageDealt | `damage_dealt` |
| 9 | damageAssistedRadio | `spotting_assist` |
| 10 | damageAssistedTrack | `tracking_assist` |
| 11 | damageReceived | `damage_received` |
| 18 | kills | `kills` |
| 23 | mileage, metres | `mileage_m` |
| 24 | lifeTime, seconds | `life_time_s` |

The previous mapping that treated field 23 as XP was incorrect. Tank Agent Lab 0.4.1 stores field 3 as XP and field 23 as mileage.

## Client-version policy

Only `26.12.1_ruby` is marked verified in this importer snapshot. A different version can still be imported for inspection, but the result carries a warning and `decoder.client_version_verified = false`. Passing the upstream `blitz_schema check` is necessary when adding another verified version; it is not sufficient by itself to prove that every semantic interpretation is correct.

## Deliberate scope limits

The importer currently focuses on data needed by playback and simulator calibration: movement, tank entity creation, health, visibility, turret yaw, firing, projectile endpoints, hits, kills, arena state, reload state and selected match results. It does not claim to implement the entire upstream replay decoder. Unknown packet types remain diagnostic counters; unknown arena messages are preserved as generic Protobuf values. Account IDs are not exported.
