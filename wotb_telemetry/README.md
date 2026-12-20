# wotb_telemetry

Read-only external telemetry collector for **World of Tanks Blitz** (Lesta,
Windows). It measures what live battle data is actually obtainable from the
clean client, records it with provenance and deliberately leaves unsupported
fields unavailable. While a battle is open it incrementally reads the client's
own preliminary replay recording (`replays\recording_<nick>.tbreplay\data.replay`)
and publishes only a visibility-gated live view of vehicles, movement and
visible actions. After the battle closes it decodes the retained finalized
`.tbreplay` into the recording player's own-vehicle movement for the dashboard
movement square.

Phase 1 findings, timing measurements, and the source/adapter contract are in
[`../DATA_SOURCES.md`](../DATA_SOURCES.md).

> The repository root `README.md` documents the existing post-battle `.tbreplay`
> parser. This file documents the new live collector.

---

## Status

- Tested against client `26.12.1.189` (`WOTB.RU.PRODUCTION`) on Windows.
- 50 historical battles across 11 logs scanned; all produced passing validation.
- Four real battles captured live from `CREATED` to `UNLOADED`: a training
  battle on 2026-12-15 (earlier 250 ms polling build) and three rating battles
  on 2026-12-16 with the current low-latency build — maps `skit` (latency and
  artifact validation), `cybermap` (post-battle movement validation) and
  `rudnikiv2` (dashboard capture) — with snapshots, live module events, artifact
  appearance and metadata association.
- Live diagnostic log fields: lifecycle, mode, map, self entity id, team slot,
  observer flag, replay recording markers, vehicle-leave observations, partial
  module state, self-leave marker, derived duration.
- Live preliminary recording fields (visibility-gated, provenance
  `live_replay_recording`, default on): own vehicle and roster allies are always
  exposed; enemies only inside confirmed `Visibility=True` intervals
  (positions, turret yaw, HP snapshots, shots, hits, damage, kills); non-roster
  and camera entities are excluded; hidden attackers/killers are redacted to
  `unknown`; enemy tracks split at visibility gaps. Raw recording bytes are
  never published or exported.
- The diagnostic log itself has no HP, positions, angles, shots/hits/damage,
  kills/deaths, roster/names, spotting or capture state. Those gameplay fields
  are available live only through the gated recording view above, never from
  the log, and the finalized `.tbreplay` archive is never opened during a
  battle. `--no-live-replay` disables the preliminary recording reader; live
  positions then stay `unavailable` until post-battle decode.
- Post-battle movement square: with `watch --ui`, after a battle closes as
  `UNLOADED` and artifacts are associated, a background worker runs the separate
  `blitz_replay` decoder as a subprocess and writes `movement.json` with the
  recorder vehicle's X/Z track and event markers. `--no-replay-decode` disables
  automatic decoding; `wotb_telemetry movement` builds the same file manually.
  Finalized replay contents are still never read while a battle is open.
- Live collector receive delay with the current build (Win32 directory-change
  notifications + 5 ms active-log stat check + 250 ms fallback poll) was
  measured in three real rating battles: 1.2-22.2 ms across 98 events, 1.7-8.4
  ms across 87 events and 1.8-7.9 ms across 42 events (medians 4.8 / 5.2 / 5.0
  ms). Synthetic collector receive delay is 1.0-7.0 ms. The game's own log-flush
  component is not isolated by this metric.
- Post-battle comparison of the training battle against the separate replay
  decoder matched arena id, map, mode, self entity id and team, with 0
  mismatches. Module parity remains unverified (the decoded replay JSON exposes
  no module data).
- A local read-only real-time web interface is built in: `watch --ui` serves a
  dashboard and JSON/SSE endpoints for live display, including the live
  all-vehicle movement/action panel (visibility-gated, no interpolation) and
  the post-battle movement square (X/Z grid, playback, event markers, filters).
- `Blitz XVM.exe` was statically inspected and rejected: it is an unsigned DLL
  injector/overlay with an embedded 32/64-bit inject payload and game-function
  hooks. It is not executed, integrated, or used as a source.

### Live verification

Training battle (2026-12-15, earlier 250 ms polling build): run
`20261215T100804_watch`, battle `20261215T100949.301Z_training` (map `canyon`):

| Metric | Observed |
|---|---:|
| Raw lines / events | 262 / 25 |
| Snapshots | 125 over 122.7 s |
| Snapshot interval | 1.007-1.154 s, median 1.025 s |
| Validation | pass |
| Receive delay, 25 events (earlier 250 ms polling build) | 79.5 ms min / 129.7 ms median / 366.4 ms max |
| Final replay creation after StopRecording | 0.127 s |
| Replay finalization after StopRecording | 9.386 s |
| Results short / full after StopRecording | 5.762 s / 9.339 s |
| Arena ID | 4622112938099020270 |

The watcher started on `blitz-logs_20261215013449.txt`, the client rotated to
`blitz-logs_20261215150822.txt`, and the battle was captured entirely from the
new log. The zero-byte `recording_<player>.tbreplay` placeholder was recorded as
metadata only in that run; the preliminary recording reader did not exist yet
at that time. No finalized replay content was read during the battle. That run directory
was produced before the run-manifest refresh and rotation diagnostic fixes, so
its `run.json` and `battle_registered` diagnostic still name the old log and
`status: "running"`; the battle artifacts and validation are complete. No
`run_summary.json` exists because the process ended without a completed graceful
shutdown. The stale manifest is preserved; see
`telemetry_data/runs/20261215T100804_watch/RUN_NOTE.md`. Current code refreshes
the manifest on heartbeat/rotation/finalization/shutdown and closes the tailer.

Rating battle (2026-12-16, current low-latency build): run
`20261216T172647_watch`, battle `20261216T172824.484Z_rating` (map `skit`):

| Metric | Observed |
|---|---:|
| Raw lines / events | 444 / 98 |
| Snapshots | 219 over 227.7 s |
| Snapshot interval | 1.001-1.246 s, median 1.029 s |
| Validation | pass |
| Live receive delay, 98 events (current build) | 1.2 ms min / 4.8 ms median / 8.0 ms p95 / 22.2 ms max |
| Module events | 8 (7 damaged, 1 destroyed), all attribution `unknown` |
| Final replay creation / finalization after StopRecording | 0.205 s / 0.206 s |
| Results short / full creation vs StopRecording | -1.770 s / -1.734 s (pre-created or replaced; timing caveat below) |
| Results index `arenaEndTime` after StopRecording | 0.035 s |
| Arena ID | 3470262065759963705 |

The rating capture started before the battle, followed the log rotation, and
recorded 8 live module events (`ammo_bay`, `loader_2`, `driver`, `left_track`,
`right_track`). All artifacts were associated after the grace window: replay,
zero-byte replay placeholder, short and full results, and index entry. The
results files were created before StopRecording, which is the documented
pre-creation/replacement behavior rather than a live trigger. `run_summary.json`
exists for this run and the manifest follows the active log.

Two more rating battles were captured on 2026-12-16 with the same low-latency
build:

| Run / battle | Map | Raw lines / events / snapshots | Receive delay (min / median / p95 / max) | Validation | Artifacts |
|---|---|---:|---|---|---|
| `20261216T174824_watch` / `20261216T174957.139Z_rating` | `cybermap` | 478 / 87 / 290 | 1.7 / 5.2 / 8.1 / 8.4 ms | pass | replay (1,385,530 B), placeholder, short/full results, index entry; arena `4621768885448920902` |
| `20261216T181058_watch` / `20261216T181211.228Z_rating` | `rudnikiv2` | 407 / 42 / 143 | 1.8 / 5.0 / 7.5 / 7.9 ms | pass | replay (702,663 B) and placeholder only; arena `4621773824661312632` |

The `174957` battle lasted 298.344 s (replay recording 298.343 s), recorded 6
live module events (5 damaged, 1 destroyed across `right_track`, `left_track`,
`fuel_tank`, `commander`) and 29 `onLeaveWorld` events; the replay was created
0.257 s after StopRecording. The `181211` battle lasted 148.075 s (replay
recording 148.215 s), recorded no module events, and its replay was created
0.152 s after StopRecording; no results files appeared for that battle. Neither
run had automatic replay decoding enabled (both captures predate the movement
worker), so `movement.json` for `174957` was built afterwards for the closed
battle with `wotb_telemetry movement --replay` (decoded through the separate
`blitz_replay` subprocess into
`telemetry_data/post_battle/20261216T174957.139Z_rating/replay_decoded/`).

Movement payload for `20261216T174957.139Z_rating` from that post-battle decode:

- track: 2,952 own-vehicle frames, `0.52..298.198` s on the replay recording
  clock, bounds X `-223.523..271.549`, Z `-225.804..94.576`, planar path
  1,322.2 m; frames are copied from `movement.csv` without interpolation;
- time alignment: `live_log_replay_recording_started` at
  `2026-12-16T17:49:57.140Z` (derived), last frame minus StopRecording `-0.145`
  s. The replay's `battleStartTime` origin is 17:50:15.000Z; using it instead
  would shift live markers by about 18 s (loading time);
- markers: 124 total — `battle` 40 (self-involving replay shots/damage/kills),
  `self` 3, `log` 23, `other` 58; by source `live_log` 84 and
  `post_battle_replay` 40. 84 of 87 live log events mapped to the nearest own
  track frame; the 3 unmapped events lie more than 1.0 s outside the track
  window. Live marker |delta| median is 0.003 s and max 0.521 s (edge events at
  recording start); replay marker deltas are 0 s;
- decode time: 0.94-1.07 s across three local runs with Python 3.14
  (`--no-combined --quiet`), including 0.954 s for the final CLI generation;
- the dashboard square was verified in the in-app browser against this payload:
  all 2,952 frames drawn, default filters show 43 of 124 markers, enabling all
  filters shows 124, playback advances frames at x4 speed and pauses, the slider
  updates frame/time/coordinate readout, hovering/clicking a canvas marker or
  clicking a list row selects it and jumps to its nearest frame, and no console
  errors occurred.

Current defaults use Win32 directory notifications for new/rotated files, a 5 ms
stat check on the active log, and the same 250 ms fallback poll. In a synthetic
benchmark where the log handle stayed open (40 events at 50 ms intervals),
collector receive latency was 1.0 ms min / 3.5 ms median / 6.3 ms p95 / 7.0 ms
max, with `events.jsonl` persisted in the same batch (3.6 ms median).
Directory-notifications-only measured 115.6 ms median because Windows
deferred/coalesced notifications for open-handle writes; 250 ms polling alone
measured 146.7 ms median. The benchmark is saved at
`telemetry_data/benchmarks/watch_latency.json` and can be repeated with
`py -3.14 tools\bench_watch_latency.py`. The three real rating battles then
measured 1.2-8.4 ms receive delay with the current build, consistent with the
synthetic pipeline. This receive delay includes the client's own log flush plus
collector wake/parse work; the client flush component is still not isolated.

Training battle post-battle comparison with the replay decoder's `battle.json`:

- arena id, map, mode, self entity id and team: 5 matches, 0 mismatches;
- replay start 10:09:56.000 aligns with live `LOADED` (not `CREATED`, which is
  6.699 s earlier);
- replay end 10:11:52.653 is within 0.147 s of StopRecording;
- live log span 122.735 s vs replay battle duration 116.653 s; the difference is
  loading time, not a mismatch;
- module events: 0 live, replay decoder exposes no module data, so unverified;
- shots/hits/damage/HP/winner are replay-only and marked `live_unavailable`.

The comparison is at
`telemetry_data/post_battle/20261215T100949.301Z_training/comparison.json`.

---

## Requirements

- Windows 10/11
- Python 3.12+ (`py -3.14` is used in all examples)
- A clean WoT Blitz install and its `TanksBlitz` Documents directory
- No third-party Python packages; the standard library is sufficient

The collector never modifies the client. It reads the client's diagnostic log
and artifact metadata, and writes only to its own output directory.

---

## Quick start

Run from the repository root:

```powershell
cd "E:\реплеи блиц"

# Show install, current log, artifacts, local offset and field availability
py -3.14 -m wotb_telemetry discover

# Replay all historical logs through the live pipeline
py -3.14 -m wotb_telemetry scan --all

# Tail the live log and record battles
py -3.14 -m wotb_telemetry watch

# Tail the live log, record battles, and open the live dashboard
py -3.14 -m wotb_telemetry watch --ui
```

For a specific log:

```powershell
py -3.14 -m wotb_telemetry scan --log "C:\Users\MrAsasin243\Documents\TanksBlitz\blitz-logs_20261215013449.txt"
```

For an already-open battle when starting the watcher late, the default live mode
reads the last 5000 lines and adopts a battle only if it has a `CREATED` after
the last `UNLOADED`. Use `--from-start` to process the whole existing log instead.

---

## Commands

```text
wotb-telemetry discover   show sources, version, field matrix and artifact counts
wotb-telemetry watch      tail the live log, record battles and snapshots
wotb-telemetry scan       offline replay of historical logs
wotb-telemetry inspect    print a battle summary.json
wotb-telemetry compare    compare a closed battle with decoded replay JSON
wotb-telemetry movement   decode a closed battle's replay and write movement.json
```

Common options: `--install`, `--data`, `--log`, `--output`.

Watch options:

```text
--from-start                 process the existing log from the beginning
--backfill-lines N           bounded tail used to adopt an open battle (default 5000)
--poll SECONDS               fallback poll interval (default 0.25)
--fast-poll SECONDS          active-log stat interval (default 0.005; 0 disables)
--no-file-watch              disable directory events + fast stat check; use --poll only
--ui                         serve the local live web dashboard and open the browser
--ui-port PORT               dashboard port on 127.0.0.1 (default 8765; 0 picks a free port)
--no-browser                 with --ui, print the URL without opening a browser
--duration SECONDS           stop after N seconds (useful for smoke tests)
--artifact-grace SECONDS     wait after close before final association (default 12)
--hash-artifacts             hash replay/results only after the battle is closed
--include-existing-artifacts include files that existed before the watcher started
--idle-exit SECONDS          stop after N idle seconds
--offset-seconds N           override the replay filename time offset
--no-replay-decode           with --ui, do not auto-run the post-battle decoder
--no-live-replay             do not read recording_*.tbreplay/data.replay live
--live-poll SECONDS          stat/poll interval for the live recording (default 0.5)
--live-publish SECONDS       minimum seconds between live payload updates (default 1.0)
--live-export SECONDS        minimum seconds between gated live exports (default 10.0)
```

Examples:

```powershell
# 10-minute live capture
py -3.14 -m wotb_telemetry watch --duration 600

# Smoke test against a synthetic log in another directory
py -3.14 -m wotb_telemetry watch --log .\scratch\blitz-logs_test.txt --output .\scratch\out --duration 5

# Post-battle comparison; battle.json comes from the separate replay decoder
py -3.14 -m wotb_telemetry compare "telemetry_data\runs\<run>\battles\<battle_id>" `
  --replay-json "telemetry_data\post_battle\<battle_id>\replay_decoded\<replay>\battle.json"

# Post-battle movement square data for an already closed battle
py -3.14 -m wotb_telemetry movement "telemetry_data\runs\<run>\battles\<battle_id>" `
  --replay "C:\Users\MrAsasin243\Documents\TanksBlitz\replays\<replay>.tbreplay"

# Reuse a replay decoded earlier with blitz_replay (battle.json + movement.csv)
py -3.14 -m wotb_telemetry movement "telemetry_data\runs\<run>\battles\<battle_id>" `
  --decoded-dir "telemetry_data\post_battle\<battle_id>\replay_decoded\<replay>"
```

Compare options:

```text
--replay-json PATH   decoded replay battle.json (required)
--output PATH        comparison JSON path (default: beside summary.json)
--tolerance SECONDS  timestamp alignment tolerance (default 1.0)
```

Movement options:

```text
--replay PATH        retained .tbreplay; decoded by blitz_replay after the battle
--decoded-dir PATH   reuse an existing decoded directory (battle.json + movement.csv)
--decoded-root PATH  output root for --replay decoding (default: <battle_dir>/replay_decoded)
--python PATH        interpreter for the decoder subprocess (default: current)
--timeout SECONDS    decoder timeout (default 180)
```

Pass either `--replay` or `--decoded-dir`; `--decoded-root` applies when
`--replay` is decoded (the watcher worker uses
`<output>/post_battle/<battle_id>/replay_decoded`). The command writes
`movement.json` beside `summary.json` and exits with code 2 on a missing battle
directory, missing replay/decoded output or unreadable movement.

---

## Live interface (real-time dashboard)

Start the watcher with the local interface:

```powershell
py -3.14 -m wotb_telemetry watch --ui
```

The watcher prints `live dashboard: http://127.0.0.1:<port>/` and opens that
address in the default browser. If port 8765 is busy, it tries the next ports;
`--ui-port 8766` selects a port explicitly and `--ui-port 0` asks the OS for any
free port. Occupied ports are detected with a connect probe before binding, so a
port held by another local app through a wildcard listener on Windows is skipped
instead of being silently shared. `--no-browser` only prints the URL. Console
events continue as before.

The page updates in real time over Server-Sent Events and shows:

- active or last battle: battle id, phase, mode, map, elapsed time (derived),
  self entity id, team slot, observer mode, replay recording flag and self-leave
  flag, each with its provenance;
- observed module states (attribution remains `unknown`);
- raw line, event and snapshot counters, process presence, and receive-delay
  statistics (last, median, p95, max);
- live event stream, newest first (up to 500 rows), with time in the browser's
  local timezone (zone offset shown in the header; UTC and receive time are in
  the cell tooltip and expanded JSON), event type, payload summary, phase and
  ingest delay; click a row to expand its full JSON;
- header clock in local time with the UTC offset and a "last event" freshness
  indicator, so sparse periods in the game log are distinguishable from a stalled
  feed;
- live all-vehicle panel (while a battle is open or its live capture is still
  current): the square canvas draws observed, visibility-gated movement tracks
  from `recording_<nick>.tbreplay/data.replay` (no interpolation; enemy tracks
  are split into segments across visibility gaps), with a vehicle list
  ("Машины боя": own vehicle, allies and only exposed enemies; hidden enemies
  show "вне видимости" and no coordinates), per-vehicle visible position,
  turret yaw, HP snapshot, distance/frame counts, and a feed of recent visible
  actions (shots, hits, damage, kills, battle end) whose count is marked as
  gated. Hidden vehicles are never drawn, hidden actions are suppressed, and
  hidden attackers/killers are shown as `unknown`. The panel states provenance
  `live_replay_recording`, packet/byte counters, stale age and the current
  status (`waiting`, `live`, `stale`, `unavailable_live`, `error`); a
  header-only recording or waiting state shows status only without a payload;
- post-battle movement square ("Трек машины игрока в квадрате X/Z"): a square
  canvas with a neutral X/Z grid, the full own-vehicle track from the decoded
  replay (no interpolation between frames), start/end markers, event markers,
  playback (x4) and a frame-accurate slider, coordinate/time/frame readout,
  status/provenance text and a marker list. Marker filters: `battle`
  (self-involving replay shots/damage/kills) and `self` (live log self identity
  and leave) are on by default; `log` (lifecycle/modules) and `other` (other
  vehicles, warnings, map clearing) are off by default. Hover or click a canvas
  marker, or click a marker-list row, to show its details and jump to the
  nearest track frame. After close, the movement worker status (`pending`,
  `queued`, `decoding`, `ready`, `unavailable`, `error`) is shown and the
  square switches to the post-battle payload.

Movement data path has two explicit, separately provenanced stages:

1. Live stage (during the battle, default on; `--no-live-replay` disables).
   The watcher locates the newest `replays\recording_*.tbreplay\data.replay`
   directory created/modified after the battle started, tails only complete
   packets, and publishes a visibility-gated payload (`kind="live_replay"`,
   provenance `live_replay_recording`). Own vehicle and roster allies are
   always exposed; enemies only inside confirmed `Visibility=True` intervals;
   non-roster and camera entities are excluded; hidden attackers/killers are
   redacted and hidden events/frames suppressed; raw bytes are never published.
   Publishing is throttled (`--live-publish`, default 1.0 s) and gated artifacts
   are exported to `<battle_dir>/live_replay/` (`--live-export`, default 10.0 s).
   The page fetches `/api/movement?battle_id=<id>` when a live status arrives
   without an inlined payload.
2. Post-battle stage (`--ui` with default `replay_decode=True`). After a battle
   closes as `UNLOADED` and artifacts are associated, the watcher runs the
   separate `blitz_replay` decoder as a subprocess on the finalized `.tbreplay`
   (never during the battle), writes
   `post_battle/<battle_id>/replay_decoded/` and the battle's `movement.json`,
   and publishes a `movement` status/payload; this replaces the live payload in
   the dashboard. `--no-replay-decode` disables the automatic worker and leaves
   the status `unavailable` with a reason. Marker positions from live log events
   and from replay events are mapped to the nearest own track frame (live events
   within ±1.0 s, replay events within ±0.25 s; otherwise skipped) and carry
   derived provenance.

Data path: normalized events are pushed in-process immediately after the source
line is parsed and its events are flushed to `events.jsonl`; state is pushed
after log batches (at most 5 times per second when there are no new lines) and on
close/finalization; snapshots are pushed when written (default every 1 s). The
page also runs a 2-second catch-up poll (`/api/events?after=<lastSeq>`) on
visible tabs, resynchronizes on `visibilitychange` and SSE reopen, and fetches
missed events when an SSE sequence gap is seen; rows are deduplicated by `seq`
and kept sorted, so delayed frames or a backgrounded tab do not lose or reorder
events. The server is read-only, binds to localhost, serves only GET routes and
writes nothing to the client. No CORS header is sent, so arbitrary web pages
cannot read the telemetry; add future graph code to `dashboard.html` or serve it
from the same server.

Endpoints for future live graphs and other consumers:

| Endpoint | Meaning |
|---|---|
| `GET /` | self-contained dashboard page |
| `GET /api/health` | liveness, run id and current event sequence |
| `GET /api/state` | run, active/last battle, counters, latency, process/log/tail state, latest snapshot, movement status |
| `GET /api/events?after=SEQ&limit=N` | newest `N` events with `seq > SEQ` (history capped at 2000, `limit` up to 2000) |
| `GET /api/snapshots?limit=N` | newest `N` periodic snapshots (history capped at 600) |
| `GET /api/movement?battle_id=ID` | movement payload for a battle published in this process (up to 4 kept, oldest evicted): live gated payload `kind="live_replay"` during the battle, post-battle own-vehicle payload after close; status (`idle`, `waiting`, `live`, `stale`, `unavailable_live`, `pending`, ..., `ready`, `error`) when no payload is held |
| `GET /api/stream?after=SEQ` | SSE stream with `state`, `event` (framed with `id: <seq>`), `snapshot` and `movement` events; keepalive comments every 10 s |

`movement` SSE frames carry `{"status": {...}, "payload": {...}|null}`; the
payload is the latest live gated payload (`kind="live_replay"`) or the same
JSON written to `movement.json` after close. The live payload is only published
when the status is `live` or `stale` and at least one complete packet exists;
waiting/header-only/error statuses never carry a payload, and a post-battle
status for a battle causes any later live publish for that battle to be ignored.

A future graph added to the dashboard page can subscribe directly:

```js
const stream = new EventSource("/api/stream");
stream.addEventListener("snapshot", (message) => {
  const snapshot = JSON.parse(message.data); // sampled state, default 1/s
  // e.g. snapshot.taken_at, snapshot.fields.elapsed_seconds, snapshot.latency
});
stream.addEventListener("event", (message) => {
  const event = JSON.parse(message.data); // normalized event, seq-ordered
  // e.g. event.seq, event.event_type, event.ingest_delay_ms, event.provenance
});
stream.addEventListener("movement", (message) => {
  const { status, payload } = JSON.parse(message.data); // post-battle movement
  // payload is null for status-only updates; otherwise the movement.json shape
});
```

Event frames carry `id: <seq>`; a reconnecting `EventSource` sends
`Last-Event-ID` and the server replays missed events from its bounded backlog. A
stalled subscriber whose queue fills is disconnected and resynchronizes on
reconnect. For a quick raw look from a terminal:
`curl.exe -N http://127.0.0.1:8765/api/stream`. The interface exists only
while the watcher process runs; stopping the watcher stops the server and page
updates. Log-derived battle panels display only fields present in the log (lifecycle,
mode, map, identity, modules); log-only fields remain `unknown`/`unavailable`
there. The movement panel additionally consumes the visibility-gated live
recording payload (`live_replay_recording`) during the battle and switches to
the post-battle decoded replay payload (`post_battle_replay_decoded`) after
finalization. Raw recording bytes and hidden-enemy state are never sent to the
browser; only gated payloads are published.

---

## Output layout

Battle id format:

```text
<UTC timestamp with milliseconds>_<mode slug>
20261215T203558.701Z_battle-royale
```

Offline scan:

```text
telemetry_data/
  scans/
    <log-stem>_<scan-timestamp>/
      run.json
      scan_report.json
      templates.json
      diagnostics.jsonl
      battles.jsonl
      battles/
        <battle_id>/
          metadata.json
          events.jsonl
          events.csv
          modules.csv
          vehicles.csv
          snapshots.jsonl
          diagnostics.jsonl
          raw.log
          raw_meta.jsonl
          summary.json
          validation.json
          artifacts.json
          arena.json
```

Live watch:

```text
telemetry_data/
  runs/
    <timestamp>_watch/
      run.json
      diagnostics.jsonl
      battles.jsonl
      templates.json
      snapshots_idle.jsonl
      battles/
        <battle_id>/
          ... (same per-battle artifacts as scan)
          live_replay/              # visibility-gated preliminary live view
            battle.json             # ReplayBattle-shaped, blitz_replay.export layout
            live_state.json         # latest gated dashboard payload (kind=live_replay)
            summary.md
            players.csv shots.csv hits.csv damage.csv kills.csv timeline.csv
            movement.csv turret.csv visibility.csv
          movement.json             # post-battle movement square payload (optional)
  post_battle/
    <battle_id>/
      replay_decoded/
        <replay-stem>/             # blitz_replay subprocess output (post-battle)
          battle.json
          movement.csv
          ... (shots.csv, hits.csv, damage.csv, kills.csv, players.csv, timeline.csv)
```

`live_replay/` is written only while a battle is open (or at finalization),
by default every 10 s when new packets arrived and at finalization; header-only
recordings produce no files. Its files are a visibility-gated view in the same
shape as decoded `blitz_replay` output: `battle.json`, `summary.md`, and
`players.csv`, `shots.csv`, `hits.csv`, `damage.csv`, `kills.csv`,
`timeline.csv`, `movement.csv`, `turret.csv`, `visibility.csv`, plus
`live_state.json` with the dashboard payload (`kind: "live_replay"`,
`provenance: "live_replay_recording"`, `visibility_policy`, `gating` counters
and suppression summary). `battle.json` and `live_state.json` carry
`content_read_during_battle: true` because the preliminary recording was read
during the battle; `--no-live-replay` skips this reader entirely.

`movement.json` is written by the watcher movement worker after a real-battle
close (`UNLOADED`, default `replay_decode=True`) or by `wotb_telemetry
movement`; the CLI decodes into `<battle_dir>/replay_decoded/` unless
`--decoded-root` or `--decoded-dir` is given. It contains `track` (`points` as
`[t, x, y, z]` in metres, no interpolation), `event_markers`, `time_alignment`,
`marker_summary`, `replay_meta`, `player`, `source` and `decode` metadata.
`source.decoded_dir` points at the decoded replay used, and
`source.content_read_during_battle` is `false` because the finalized
`.tbreplay` archive was not opened during the battle.

`raw.log` preserves the exact source lines. `raw_meta.jsonl` records line
number, byte offset, delivery mode, and the date-inference flag. `events.jsonl`
is normalized telemetry. `summary.json` contains the timeline, durations, event
counts, gaps, latency stats, and session fields. `validation.json` checks source
consistency and provenance, not gameplay.

---

## What the collector records

| Field | Status | Source |
|---|---|---|
| Battle lifecycle | observed | `SetBattleState` |
| Mode | observed | `Game mode:` |
| Map | observed | `Battle started on map:` |
| Self entity id | observed | `vehicleId: 0 -> N` |
| Team slot | observed | `teamId: 0 -> N` |
| Observer flag | observed | `observerMode: 0 -> N` |
| Replay recording window | observed | `ReplayRecorder::StartRecording` / `StopRecording` |
| Vehicle leave | observed | `VehicleGameLogic::onLeaveWorld` |
| Module state | partial | `[Damaged]` / `[Destroyed] modules:` |
| Self leave | observed | `VehiclesInBattle: player's vehicle leave world` |
| Duration | derived | map-start (or CREATED) to earliest end marker |
| Live vehicles, movement, turret yaw, visible actions, roster/visibility | live_replay | preliminary `recording_<nick>.tbreplay/data.replay` read incrementally, visibility-gated (`live_replay_recording`) |
| Own-vehicle movement | post_battle | finalized `*.tbreplay` decoded after close by `blitz_replay` (`movement.csv`, `battle.json`) |

Every event carries `provenance`, `delivery`, a source line reference, and a
phase. Missing values stay `unknown`; unsupported values stay `unavailable`.

Important semantics:

- `onLeaveWorld` repeats for the same entity and is **not** a death or kill
  signal.
- Module lines do not identify an owner or attacker; attribution remains
  `unknown`.
- `ClearVehicleMap size: N` is a map size, not a live participant count.
- `Can't find proper shell type:` is a client warning, not a shot.
- The `vehicleId` is a battle-local entity id, not an account or player name.
- Finalized replay archive contents are never opened during a battle. While a
  battle is open the watcher incrementally reads only the client's preliminary
  `recording_<nick>.tbreplay/data.replay`. That raw stream contains frames and
  events of entities the player cannot see, so raw bytes are never published or
  exported: own vehicle and roster allies are always exposed, enemies only
  inside confirmed `Visibility=True` intervals, non-roster/camera entities are
  excluded, hidden attackers/killers are redacted to `unknown`, hidden events
  are suppressed, enemy tracks are split at visibility gaps and nothing is
  interpolated. The post-battle movement square remains post-battle only and
  uses the finalized replay after close.
- Replay clock origin for movement markers is `ReplayRecorder::StartRecording`
  (not `battleStartTime`); without recording markers live log events are omitted
  from the track instead of guessed. Replay markers cover self-involving shots,
  damage dealt/received/self, kills, assisted kills and vehicle destroyed; hits
  without damage are not separate markers.

---

## Architecture

| Module | Role |
|---|---|
| `sources/game_log.py` | incremental binary tail, rotation, backfill, parsed lines |
| `sources/install.py` | client version from `game_info.xml` |
| `sources/replays.py` | finalized replay metadata only |
| `sources/results.py` | post-battle results metadata and index |
| `live_replay.py` | incremental preliminary recording parser, visibility gating, live payload, gated artifacts, recording discovery |
| `filewatch.py` | Win32 directory-change notifications via `ctypes` |
| `parser.py` | line grammar and local-offset detection |
| `sessionizer.py` | lifecycle state machine and event normalization |
| `sampler.py` | periodic battle/idle snapshots |
| `buffer.py` | bounded event buffer; live lines flushed immediately after events |
| `recorder.py` | battle directories, JSONL/CSV, summary, validation |
| `validation.py` | provenance/order/identity checks |
| `watcher.py` | live orchestration, low-latency wake loop, gated live recording capture, post-battle movement worker, shutdown |
| `movement.py` | post-battle replay decode subprocess, own track/alignment/markers, `movement.json` |
| `dashboard.py`, `dashboard.html` | local read-only HTTP + SSE server and real-time dashboard page with live gated movement/action panel and post-battle movement square |
| `scanner.py` | offline run through the same pipeline |
| `comparison.py` | post-battle live-vs-replay comparison from decoded JSON |
| `capabilities.py` | machine-readable field matrix |
| `diagnostics.py` | template catalog and tail statistics |
| `monitor.py` | read-only process/window presence |
| `cli.py` | command line interface |

The live path is event-driven for the events the log provides. State snapshots
are periodic because there is no stream of continuous state. The wake loop waits
on Win32 directory notifications and checks the active log's size every 5 ms, so
appends and rotations are picked up without waiting for the 250 ms fallback poll.
Each live line's events are flushed to disk immediately; the bounded buffer only
batches events produced by that line. The preliminary recording is polled on
file-stat changes (default every 0.5 s, coalesced), parsed incrementally from the
last complete packet offset, published to the dashboard at most every 1 s and
exported at most every 10 s (only when new bytes arrived), with a final poll and
export at battle finalization. A battle is finalized after the artifact grace
window (with a final gated poll/export after close and before association). With
the dashboard attached
and `replay_decode=True`, the watcher then starts one daemon worker thread per
closed `UNLOADED` battle that runs the separate `blitz_replay` decoder as a
subprocess on the finalized archive, builds the movement payload, writes
`movement.json`, and publishes status/payload; the worker never writes the
recorder directly and the watcher joins it (bounded) on shutdown. `arena.json`
records `live_replay` metadata and `content_read_during_battle`; the battle's
`summary.json` notes whether gated live artifacts were saved, and
`run_summary.json` includes the `live_replay.battles` capture history.

---

## Tests

No test dependencies are required:

```powershell
py -3.14 -m unittest discover -s tests -t . -v
```

The suite covers line parsing, date rollover, local offset, incremental tailing,
lifecycle transitions, repeated leave semantics, module attribution, validation,
results-index discovery, artifact association, buffering, run-manifest refresh,
post-battle comparison, watcher mid-battle backfill adoption, Win32
directory-change wakeups, immediate append and rotation pickup, polling
fallback, tailer cleanup on shutdown, and an end-to-end synthetic log scan.
The dashboard tests cover event ordering, bounded subscriber overflow, HTTP/SSE
endpoints, `Last-Event-ID` resumption, busy wildcard-port skipping,
watcher-to-dashboard live publishing of events, state and snapshots, movement
status/payload eviction, live/post-battle payload races and late-live
suppression, SSE `movement` frames, `/api/movement`, and the
local-time/polling/movement UI hooks. The live replay tests cover incremental
growth/tail/reset/identity handling, packet deduplication, arena and entity
visibility gating, secret-field redaction, non-roster/camera exclusion, payload
shape/rounding/actions, gated artifact export and recording discovery. The
movement tests cover the replay decoder subprocess runner (success/failure/
missing/empty/timeout), track reading without interpolation, recording-start
time alignment and its StopRecording-minus-last-frame fallback, omission of live
markers without a time origin, live/replay marker categories and tolerances,
payload/marker ID stability, the `movement` CLI (replay and decoded-dir paths,
error exit code 2), and the watcher worker (success, failure, missing replay,
`--no-replay-decode` gating). Watcher live integration tests run a synthetic
recording through discovery (`waiting`), header-only status, incremental bursts,
hidden/visible/hidden enemy gating, live export, finalization metadata and notes,
post-battle takeover, and `--no-live-replay`. There are 107 tests, all passing.

A separate synthetic latency benchmark is in `tools/bench_watch_latency.py`; it
writes only to a temporary directory and compares the default wake path,
directory-events-only, and 250 ms polling.

Syntax check:

```powershell
py -3.14 -m compileall -q wotb_telemetry tests
```

---

## Live capture checklist

1. Start `py -3.14 -m wotb_telemetry watch --ui` before entering the battle
   queue; confirm the browser page shows `LIVE`, the expected log path, local
   time with the UTC offset in the header and that "последнее событие" updates
   when events arrive.
2. Confirm `discover` finds the clean install and the current log.
3. After the battle, check `validation.json` and `summary.json`.
4. Confirm artifact metadata appears after close and `arena.json` has an
   `arena_unique_id` when a replay was retained.
5. Check live receive delay, snapshot count/cadence, tail wakeup counters and
   any source-silence gaps. The three current-build rating battles measured
   1.2-8.4 ms receive delay; this is not the same as the client's own flush
   latency.
6. With `--ui` and live replay enabled (default), confirm the live panel shows
   `live_replay_recording`, the recording path, packet/byte counters, self and
   ally markers, and enemies only while visible. Hidden frames must never
   appear; `--no-live-replay` must leave live coordinates `unavailable_live`.
   Check `live_replay/` artifacts and `arena.json` `live_replay` metadata.
7. Compare the closed battle against the finalized post-battle replay with the
   separate replay parser and `wotb_telemetry compare`; finalized archive
   contents are never opened while the battle is open.
8. With `--ui` and replay decoding enabled (default), wait for artifact
   association and the movement worker: the square should show status `ready`
   (`готово (после боя)`), the replay filename, point/frame counts, provenance
   `post_battle_replay_decoded`, and filters/markers, replacing the live view.
   If the replay was not auto-decoded, run `wotb_telemetry movement` on the
   closed battle directory.

---

## Legal boundary

This tool is read-only and local. It does not modify game files, inject code,
bypass anti-cheat, read process memory, intercept network traffic, automate
gameplay, or open finalized `.tbreplay` archives while a battle is open.
Third-party overlays/mods are excluded and are not used as a source.
`Blitz XVM.exe` in the repository root was inspected statically only and
rejected: it is an unsigned DLL injector/overlay (`CreateRemoteThread` import,
embedded 32/64-bit inject DLLs, game-function hook strings). It is not launched,
integrated, or used.

During an open battle the collector reads the client's own preliminary
`recording_<nick>.tbreplay/data.replay` stream incrementally. That stream is
written by the game itself and contains frames/events of entities the player
cannot see; the collector's visibility gate exposes own vehicle and roster allies
always, enemies only inside confirmed `Visibility=True` intervals, excludes
non-roster/camera entities, redacts hidden attackers/killers and suppresses
hidden events. Raw bytes and hidden-enemy state are never published, written to
artifacts or sent to the browser. This is a deliberate, documented boundary
choice made at the user's request; it does not use injection, memory reads,
network interception or screen reading. Finalized replay/results material is
used only after the battle has closed, for validation/control and the neutral
movement square; finalized archive contents are never read during a battle.
