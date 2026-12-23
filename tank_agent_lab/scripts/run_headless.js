import { readFile, mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createBattle, stepBattle, exportTelemetry, getStateStats, SIM_HZ } from '../src/sim.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const args = process.argv.slice(2);
function arg(name, fallback) {
  const index = args.indexOf(name);
  return index >= 0 && args[index + 1] ? args[index + 1] : fallback;
}
function flag(name) { return args.includes(name); }
const episodes = Math.max(1, Math.min(1000, Number(arg('--episodes', '1')) || 1));
const firstSeed = Number(arg('--seed', '42')) || 42;
const maxSeconds = Math.max(5, Math.min(3600, Number(arg('--max-seconds', '300')) || 300));
const chunkFrames = Math.max(1, Math.min(1000, Number(arg('--chunk-frames', '250')) || 250));
const outputDir = path.resolve(ROOT, arg('--output', 'runs/headless'));
const saveTelemetry = flag('--save-telemetry');
const mapPath = path.resolve(ROOT, arg('--map', 'config/map.json'));
const vehiclePath = path.resolve(ROOT, arg('--vehicles', 'config/vehicles.json'));
const map = JSON.parse(await readFile(mapPath, 'utf8'));
const vehicleConfig = JSON.parse(await readFile(vehiclePath, 'utf8'));

if (saveTelemetry) await mkdir(outputDir, { recursive: true });
console.log(`Tank Agent Lab headless runner | ${episodes} episode(s) | ${SIM_HZ} Hz | max ${maxSeconds}s`);
console.log(`Map: ${map.id || map.name || mapPath} | vehicles: ${vehiclePath}`);
const summaries = [];

for (let episode = 0; episode < episodes; episode++) {
  const seed = firstSeed + episode;
  const state = createBattle({ seed, map, vehicleConfig });
  const started = performance.now();
  const maxTicks = Math.round(maxSeconds * SIM_HZ);
  while (!state.ended && state.tick < maxTicks) {
    stepBattle(state, {}, Math.min(chunkFrames, maxTicks - state.tick));
  }
  const elapsedMs = performance.now() - started;
  const stats = getStateStats(state);
  const teamMetrics = [0, 1].map(team => {
    const vehicles = state.vehicles.filter(vehicle => vehicle.team === team);
    const shots = vehicles.reduce((sum, vehicle) => sum + vehicle.shots, 0);
    const hits = vehicles.reduce((sum, vehicle) => sum + vehicle.hits, 0);
    return {
      team,
      alive: vehicles.filter(vehicle => vehicle.alive).length,
      damage_dealt: vehicles.reduce((sum, vehicle) => sum + vehicle.damage_dealt, 0),
      damage_received: vehicles.reduce((sum, vehicle) => sum + vehicle.damage_received, 0),
      shots,
      hits,
      accuracy: shots ? Number((hits / shots).toFixed(3)) : 0,
      kills: vehicles.reduce((sum, vehicle) => sum + vehicle.kills, 0),
      deaths: vehicles.reduce((sum, vehicle) => sum + vehicle.deaths, 0),
    };
  });
  const collisionEvents = state.events.filter(event => event.type === 'collision');
  const collisionsByKind = {};
  for (const event of collisionEvents) collisionsByKind[event.kind || 'unknown'] = (collisionsByKind[event.kind || 'unknown'] || 0) + 1;
  const shots = teamMetrics.reduce((sum, team) => sum + team.shots, 0);
  const hits = teamMetrics.reduce((sum, team) => sum + team.hits, 0);
  const summary = {
    episode: episode + 1,
    seed,
    map_id: map.id || map.name || null,
    simulated_seconds: Number(state.time.toFixed(2)),
    wall_seconds: Number((elapsedMs / 1000).toFixed(2)),
    realtime_factor: elapsedMs > 0 ? Number((state.time / (elapsedMs / 1000)).toFixed(2)) : null,
    ended: state.ended,
    winner_team: state.winner,
    finish_reason: state.finish_reason,
    alive: stats.alive,
    scores: stats.score,
    team_metrics: teamMetrics,
    captured_bases: state.bases.filter(base => base.owner !== null).map(base => ({ id: base.id, owner: base.owner })),
    events: stats.events,
    shots,
    hits,
    accuracy: shots ? Number((hits / shots).toFixed(3)) : 0,
    kills: state.vehicles.reduce((sum, vehicle) => sum + vehicle.kills, 0),
    collisions: collisionEvents.length,
    collisions_by_kind: collisionsByKind,
    navigation: stats.navigation,
  };
  summaries.push(summary);
  if (saveTelemetry) {
    const filename = `episode-${String(episode + 1).padStart(4, '0')}-seed-${seed}.jsonl`;
    await writeFile(path.join(outputDir, filename), exportTelemetry(state), 'utf8');
    summary.telemetry_file = filename;
  }
  console.log(JSON.stringify(summary));
}

const report = { schema: 'tank-agent-lab.headless-report.v1', created_at: new Date().toISOString(), episodes: summaries };
if (saveTelemetry) {
  await writeFile(path.join(outputDir, 'summary.json'), JSON.stringify(report, null, 2), 'utf8');
  console.log(`Saved report and JSONL telemetry to ${outputDir}`);
}
