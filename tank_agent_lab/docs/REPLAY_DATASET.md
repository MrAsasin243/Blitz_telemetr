# Imported replay dataset audit — schema v2

Набор включает 11 пользовательских файлов `.tbreplay` клиента `26.12.1_ruby`. Все записи повторно обработаны импортёром, синхронизированным с `Blitz_telemetr/blitz_replay` (upstream commit `2c2d430a3fc3ca783a59bb50f4eb42ceca1cf662`, 2026-12-23).

## Aggregate

| Metric | Value |
|---|---:|
| Replay files | 11 |
| Unique map names | 10 |
| Roster entries summed across files | 98 |
| Vehicle movement tracks summed across files | 91 |
| Movement frames | 118,512 |
| Normalized timeline events | 73,110 |
| Raw shot method-35 packets | 636 |
| Tank-attributed shot events in playback timeline | 611 |
| Raw hit method-9 records | 569 |
| Tank-attributed hit records in playback timeline | 531 |
| Kill events | 54 |
| Base-state updates | 248 |
| Reload-time updates | 1,027 |
| Battle-period updates | 38 |
| Parsed `battle_results.dat` vehicle records | 82 |
| Replays containing `battle_results.dat` | 8 |
| Parser warnings | 0 |

Sums count records across replay files. They are not counts of unique players or vehicles across the dataset. `base-state updates` count every decoded state update, not only completed captures. `reload-time updates` combine `reload_time` and `reload_time_list` records.

## Per-file coverage

| File prefix | Map | Duration, s | Roster | Tracks | Frames | Events | Timeline shots | Hits | Kills | Base updates | Reload updates | Results rows |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `20261220_0018` | savanna | 268.0 | 14 | 14 | 27,481 | 14,934 | 98 | 94 | 9 | 106 | 153 | 14 |
| `20261220_0211` | malinovka | 185.7 | 14 | 14 | 13,285 | 9,603 | 68 | 57 | 7 | 0 | 113 | 0 |
| `20261220_0312` | rift | 182.4 | 14 | 14 | 15,646 | 11,240 | 118 | 91 | 6 | 135 | 195 | 14 |
| `20261220_0316` | skit | 194.4 | 14 | 14 | 19,193 | 13,460 | 83 | 75 | 9 | 0 | 194 | 14 |
| `20261221_0925` | desert_train | 432.8 | 1 | 1 | 4,385 | 144 | 1 | 0 | 0 | 0 | 4 | 1 |
| `20261221_0936` | glacier_br | 136.0 | 12 | 5 | 1,983 | 730 | 1 | 1 | 3 | 0 | 3 | 12 |
| `20261221_0939` | karieri | 162.8 | 1 | 1 | 1,649 | 518 | 0 | 0 | 0 | 0 | 1 | 1 |
| `20261221_0943` | glacier_br | 389.5 | 12 | 12 | 10,938 | 7,319 | 71 | 71 | 11 | 0 | 97 | 12 |
| `20261221_0950` | milbase | 286.6 | 1 | 1 | 2,901 | 645 | 2 | 0 | 0 | 7 | 5 | 0 |
| `20261221_1352` | karelia | 281.2 | 14 | 14 | 20,442 | 14,425 | 169 | 142 | 9 | 0 | 261 | 14 |
| `20261221_1823` | pliego | 53.2 | 1 | 1 | 609 | 92 | 0 | 0 | 0 | 0 | 1 | 0 |

## Coverage groups

- 5 replays have complete movement tracks for all 14 roster participants.
- 1 replay has a 12-participant roster but only 5 movement tracks.
- 1 replay has a 12-participant roster and 12 movement tracks.
- 4 replays contain only one participant/track in the available data.

The single-participant files remain useful for individual motion analysis. They must not be treated as complete 7v7 battles.

## Import scope and caveats

The importer decodes fields with established meanings in the updated reverse-engineered decoder: movement, tank creation, HP, turret yaw, visibility, shots, projectile endpoints, hit records, kills, base state, win points, reload-time updates, period updates and related arena events. The `UpdateArena` oneof field is checked against the event-type mapping; this matters because some event-type IDs do not equal their oneof field numbers.

`battle_results.dat` is parsed by a restricted reader for the expected pickle protocol-2 envelope. The importer does not execute pickle payloads. Result fields use the current schema names: XP is field 3 and mileage is field 23. Account identifiers are intentionally omitted.

Unknown packet types and unknown entity methods are counted rather than guessed. The import records the upstream decoder commit and flags whether the replay client version is in the verified-version list. The 11 supplied files all use `26.12.1_ruby`; they generated no parser warnings.

The shot/hit diagnostics count raw decoded methods: 636 method-35 shot packets and 569 method-9 hit records. The playback timeline contains 611 shot and 531 hit events associated with recognized tank entities; 25 shot packets and 38 hit records are excluded because at least one referenced entity is not in the identified tank set. The player counters show the filtered timeline records, while diagnostics also expose the raw method-35 count.

The browser player interpolates positions only between consecutive recorded movement samples to make playback smooth. It does not create missing vehicle tracks, infer unrecorded actions, or rerun the match through the simulation engine.
