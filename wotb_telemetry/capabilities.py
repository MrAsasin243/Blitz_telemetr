"""Static capability matrix for the clean 26.12.1 client.

This matrix is deliberately conservative. A field is only marked ``observed``
when real battle log lines were seen and parsed. Anything that exists only in
replays, battle results, the UI, process memory or the network protocol is not
live telemetry and is marked accordingly.
"""

from __future__ import annotations

SCHEMA_VERSION = 1

FIELDS: list[dict[str, str]] = [
    {
        "field": "battle_lifecycle",
        "status": "observed",
        "source": "game log: SetBattleState",
        "provenance": "observed",
        "update": "event",
        "latency": "receive delay 79-366 ms in one live battle; game flush not isolated",
        "gaps": "none observed in 50 historical battles",
        "notes": "CREATED, LOADING, LOADED, LEAVE, WAIT, UNLOAD, UNLOADED",
    },
    {
        "field": "game_mode",
        "status": "observed",
        "source": "game log: Game mode:",
        "provenance": "observed",
        "update": "event, once per battle",
        "latency": "written around CREATED; log flush delay unverified",
        "gaps": "none observed",
        "notes": "regular, battle-royale and training seen",
    },
    {
        "field": "map",
        "status": "observed",
        "source": "game log: Battle started on map:",
        "provenance": "observed",
        "update": "event, once per battle",
        "latency": "written around CREATED; log flush delay unverified",
        "gaps": "none observed",
        "notes": "internal map id such as glacier_br or savanna",
    },
    {
        "field": "self_vehicle_entity_id",
        "status": "observed",
        "source": "game log: vehicleId: 0 -> N",
        "provenance": "observed",
        "update": "event, once per battle",
        "latency": "written around CREATED; log flush delay unverified",
        "gaps": "none observed",
        "notes": "matches replay entity_id but is not an account or vehicle name",
    },
    {
        "field": "team_slot",
        "status": "observed",
        "source": "game log: teamId: 0 -> N",
        "provenance": "observed",
        "update": "event, once per battle",
        "latency": "written around CREATED; log flush delay unverified",
        "gaps": "none observed",
        "notes": "internal slot; values other than 1/2 were seen in battle-royale",
    },
    {
        "field": "observer_flag",
        "status": "observed",
        "source": "game log: observerMode: 0 -> N",
        "provenance": "observed",
        "update": "event, once per battle",
        "latency": "written around CREATED; log flush delay unverified",
        "gaps": "none observed",
        "notes": "raw flag only; its semantics are not documented by the client",
    },
    {
        "field": "replay_recording_window",
        "status": "observed",
        "source": "game log: ReplayRecorder::StartRecording / StopRecording",
        "provenance": "observed",
        "update": "two events per battle",
        "latency": "written at start/end; log flush delay unverified",
        "gaps": "missing in 2 of 50 historical battles",
        "notes": "markers only; they do not expose replay content",
    },
    {
        "field": "battle_duration",
        "status": "derived",
        "source": "map-start (or CREATED) to earliest of WAIT / StopRecording / UNLOADED",
        "provenance": "derived",
        "update": "computed at battle close",
        "latency": "battle close",
        "gaps": "not available while the battle is open",
        "notes": "log-span duration includes loading; replay battleDuration starts near LOADED and is shorter",
    },
    {
        "field": "vehicle_left_world",
        "status": "observed",
        "source": "game log: VehicleGameLogic::onLeaveWorld id: N isPlayer: 0/1",
        "provenance": "observed",
        "update": "event",
        "latency": "next log flush",
        "gaps": "repeats for the same entity; no roster before first leave",
        "notes": "a leave is not proof of death, kill or destruction",
    },
    {
        "field": "module_damage",
        "status": "partial",
        "source": "game log: [Damaged] / [Destroyed] modules:",
        "provenance": "observed",
        "update": "event",
        "latency": "next log flush",
        "gaps": "no vehicle id, attacker, hit time or damage amount in the line",
        "notes": "module and level only; ownership and attribution stay unknown",
    },
    {
        "field": "self_vehicle_leave",
        "status": "observed",
        "source": "game log: VehiclesInBattle: player's vehicle leave world",
        "provenance": "observed",
        "update": "event, once per battle",
        "latency": "next log flush",
        "gaps": "none observed in 50 battles",
        "notes": "cause (destroyed, escaped, battle end) is not stated",
    },
    {
        "field": "hit_points",
        "status": "unavailable",
        "source": "live game log",
        "provenance": "unavailable",
        "update": "-",
        "latency": "-",
        "gaps": "not present in the log",
        "notes": "available only in the post-battle replay parser, not live",
    },
    {
        "field": "vehicle_positions",
        "status": "unavailable",
        "source": "live game log",
        "provenance": "unavailable",
        "update": "-",
        "latency": "-",
        "gaps": "not present in the log",
        "notes": (
            "live vehicle positions are unavailable; reading partial replay data "
            "live would expose enemy state the player cannot see and is prohibited. "
            "A post-battle own-vehicle track is listed separately under "
            "post_battle_own_vehicle_movement"
        ),
    },
    {
        "field": "post_battle_own_vehicle_movement",
        "status": "post_battle",
        "source": (
            "retained *.tbreplay decoded by the separate blitz_replay subprocess "
            "after UNLOADED + artifact grace (movement.csv, battle.json)"
        ),
        "provenance": "post_battle_replay_decoded",
        "update": "once per battle, after close (worker when the dashboard is attached, or CLI 'movement')",
        "latency": (
            "not live; local decode about 0.9-1.1 s for a 1.39 MB / 280 s rating "
            "replay in validation runs"
        ),
        "gaps": (
            "requires a retained replay, status 'unloaded' and replay_decode=True "
            "for automatic decode; missing recording markers omit live log markers "
            "from the track instead of guessing; hits without damage are not "
            "separate markers"
        ),
        "notes": (
            "own-vehicle X/Z track (no interpolation) plus markers from "
            "self-involving replay events and live log events mapped to the nearest "
            "own track frame; displayed in the dashboard movement square. Live "
            "coordinates remain unavailable."
        ),
    },
    {
        "field": "hull_turret_angles",
        "status": "unavailable",
        "source": "live game log",
        "provenance": "unavailable",
        "update": "-",
        "latency": "-",
        "gaps": "not present in the log",
        "notes": "post-battle replay only",
    },
    {
        "field": "shots_hits_penetration_damage",
        "status": "unavailable",
        "source": "live game log",
        "provenance": "unavailable",
        "update": "-",
        "latency": "-",
        "gaps": "not present in the log",
        "notes": "post-battle replay only; shell-type warnings are client errors, not shots",
    },
    {
        "field": "kills_deaths",
        "status": "unavailable",
        "source": "live game log",
        "provenance": "unavailable",
        "update": "-",
        "latency": "-",
        "gaps": "onLeaveWorld has no cause and is not a death signal",
        "notes": "post-battle replay or battle results only",
    },
    {
        "field": "player_names_and_roster",
        "status": "unavailable",
        "source": "live game log",
        "provenance": "unavailable",
        "update": "-",
        "latency": "-",
        "gaps": "not present in the log",
        "notes": "post-battle replay and battle results only",
    },
    {
        "field": "spotting_vision",
        "status": "unavailable",
        "source": "live game log",
        "provenance": "unavailable",
        "update": "-",
        "latency": "-",
        "gaps": "not present in the log",
        "notes": "post-battle replay only, if present there",
    },
    {
        "field": "capture_points_flags",
        "status": "unavailable",
        "source": "live game log",
        "provenance": "unavailable",
        "update": "-",
        "latency": "-",
        "gaps": "not present in the log",
        "notes": "post-battle replay only, if present there",
    },
    {
        "field": "battle_results",
        "status": "post_battle",
        "source": "battle_results/<account>/<arenaUniqueId>_full.dat and _short.dat",
        "provenance": "observed after battle",
        "update": "once, seconds after battle ends",
        "latency": "historical median about 9 s after StopRecording; one live battle: short +5.8 s, full +9.3 s",
        "gaps": "can be absent; timestamps can precede StopRecording because files may be pre-created/replaced",
        "notes": "post-battle control source; not live telemetry",
    },
    {
        "field": "replay_file_metadata",
        "status": "post_battle",
        "source": "replays/*.tbreplay",
        "provenance": "observed after battle",
        "update": "created at StopRecording, finalized shortly after",
        "latency": "historical creation within 2 s for 35/38; one live battle: creation +0.13 s, finalization +9.4 s",
        "gaps": "file may already exist during the battle; contents are not read live",
        "notes": "metadata and post-battle parsing only",
    },
]

OBSERVED_LIVE_FIELDS = [
    field["field"] for field in FIELDS if field["status"] in {"observed", "partial", "derived"}
]

UNAVAILABLE_FIELDS = [
    field["field"] for field in FIELDS if field["status"] == "unavailable"
]


def field_lookup() -> dict[str, dict[str, str]]:
    return {field["field"]: field for field in FIELDS}
