import { createServer } from 'node:http';
import { readFile, writeFile, readdir, mkdir, unlink } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { randomUUID } from 'node:crypto';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { WebSocketServer } from 'ws';
import { createBattle, stepBattle, snapshotFor, observationFor, mapGeometryForAgents, exportTelemetry, SIM_HZ } from '../src/sim.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const execFileAsync = promisify(execFile);
const REPLAY_DIR = path.join(ROOT, 'public', 'replays');
const REPLAY_UPLOAD_DIR = path.join(ROOT, 'data', 'replay_uploads');
const PORT = Number(process.env.AGENT_PORT || 8765);
const HOST = process.env.AGENT_HOST || '127.0.0.1';
const readJson = async (relative) => JSON.parse(await readFile(path.join(ROOT, relative), 'utf8'));
let mapConfig = await readJson('config/map.json');
let vehicleConfig = await readJson('config/vehicles.json');
let battle = createBattle({ map: mapConfig, vehicleConfig });
let mode = 'realtime';
let speed = 1;
let accumulator = 0;
let manualAction = {};
const renderClients = new Set();
const agentClients = new Set();
const clients = new Set();

function sendJson(res, status, payload) {
  res.writeHead(status, { 'content-type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify(payload));
}

async function readRawBody(req, maxBytes = 100 * 1024 * 1024) {
  const chunks = [];
  let total = 0;
  for await (const chunk of req) {
    total += chunk.length;
    if (total > maxBytes) throw new Error(`Файл превышает лимит ${Math.round(maxBytes / 1024 / 1024)} МБ.`);
    chunks.push(chunk);
  }
  return Buffer.concat(chunks, total);
}

function safeReplayId(value) {
  return /^[a-zA-Z0-9_-]{1,100}$/.test(value) ? value : null;
}

async function listReplays() {
  await mkdir(REPLAY_DIR, { recursive: true });
  const files = (await readdir(REPLAY_DIR)).filter(name => name.endsWith('.json'));
  const rows = [];
  for (const filename of files) {
    try {
      const replay = JSON.parse(await readFile(path.join(REPLAY_DIR, filename), 'utf8'));
      rows.push({
        id: replay.id || filename.slice(0, -5),
        map_name: replay.meta?.map_name || 'unknown',
        player_vehicle_name: replay.meta?.player_vehicle_name || '—',
        player_name: replay.meta?.player_name || '—',
        duration: replay.meta?.duration || 0,
        vehicle_count: replay.vehicles?.length || 0,
        tracked_vehicles: replay.diagnostics?.tracked_vehicles || 0,
        movement_frames: replay.diagnostics?.movement_frames || 0,
        event_count: replay.events?.length || 0,
        client_version: replay.meta?.client_version || 'unknown',
      });
    } catch (error) {
      process.stderr.write(`Replay index skipped ${filename}: ${error.message}\n`);
    }
  }
  rows.sort((a, b) => String(b.id).localeCompare(String(a.id)));
  return rows;
}

function send(ws, payload) {
  if (ws.readyState === 1) ws.send(JSON.stringify(payload));
}
function broadcast(payload, group = renderClients) {
  for (const ws of group) send(ws, payload);
}
function snapshot() { return snapshotFor(battle); }
function resetBattle(seed = Date.now()) {
  battle = createBattle({ seed, map: mapConfig, vehicleConfig });
  manualAction = {};
  broadcast(snapshot());
}
function applyAgentMessage(ws, message) {
  if (!message || typeof message !== 'object') return;
  if (message.type === 'reset') {
    mode = 'lockstep';
    const seed = Number.isFinite(Number(message.seed)) ? Number(message.seed) : Date.now();
    resetBattle(seed);
    const entityId = message.controlled_entity || 'A1';
    try {
      const observation = observationFor(battle, entityId, message.observation_options || {});
      send(ws, { type: 'reset_result', observation, info: { match_id: battle.match_id, seed: battle.seed, team: battle.vehicles.find(v => v.id === entityId)?.team ?? 0, tick: battle.tick, map_geometry: mapGeometryForAgents(battle) } });
    } catch (error) { send(ws, { type: 'error', error: error.message }); }
  } else if (message.type === 'step') {
    if (mode !== 'lockstep') {
      send(ws, { type: 'error', error: 'Сначала вызовите reset(); среда должна быть в режиме lockstep.' });
      return;
    }
    const actions = message.actions && typeof message.actions === 'object' ? message.actions : {};
    const frames = Math.min(1000, Math.max(1, Number(message.frames) || 1));
    const result = stepBattle(battle, actions, frames);
    const requestedIds = Object.keys(actions);
    const entityId = message.controlled_entity || requestedIds[0] || 'A1';
    const observation = observationFor(battle, entityId, message.observation_options || {});
    send(ws, { type: 'step_result', observation, reward: result.reward, reward_by_entity: result.reward_by_entity, terminated: result.terminated, truncated: result.truncated, info: result.info });
    broadcast(snapshot());
  } else if (message.type === 'observe') {
    const entityId = message.entity_id || 'A1';
    try { send(ws, { type: 'observation', observation: observationFor(battle, entityId, message.observation_options || {}) }); }
    catch (error) { send(ws, { type: 'error', error: error.message }); }
  } else if (message.type === 'get_telemetry') {
    // Do not let an agent request full hidden-state telemetry while the battle is
    // active. A complete log becomes available only after the episode ends.
    if (!battle.ended) { send(ws, { type: 'error', error: 'telemetry_available_after_episode' }); return; }
    send(ws, { type: 'telemetry', format: 'jsonl', content: exportTelemetry(battle) });
  } else if (message.type === 'realtime') {
    mode = 'realtime';
    battle.paused = false;
    send(ws, { type: 'mode', mode });
    broadcast(snapshot());
  } else if (message.type === 'ping') {
    send(ws, { type: 'pong', time: Date.now(), mode });
  }
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`);
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  if (req.method === 'OPTIONS') { res.writeHead(204); res.end(); return; }
  if (url.pathname === '/api/replays' && req.method === 'GET') {
    try { sendJson(res, 200, { replays: await listReplays() }); }
    catch (error) { sendJson(res, 500, { error: error.message }); }
    return;
  }
  if (url.pathname === '/api/replays/import' && req.method === 'POST') {
    const sourceName = path.basename(url.searchParams.get('filename') || 'uploaded.tbreplay').slice(0, 180);
    if (!/\.(tbreplay|zip)$/i.test(sourceName)) { sendJson(res, 400, { error: 'Поддерживаются только файлы .tbreplay или ZIP.' }); return; }
    let inputPath = null, pendingPath = null;
    try {
      const body = await readRawBody(req);
      if (body.length < 32) throw new Error('Файл слишком короткий.');
      await mkdir(REPLAY_UPLOAD_DIR, { recursive: true });
      await mkdir(REPLAY_DIR, { recursive: true });
      const token = randomUUID();
      inputPath = path.join(REPLAY_UPLOAD_DIR, `${token}.tbreplay`);
      pendingPath = path.join(REPLAY_DIR, `.${token}.pending.json`);
      await writeFile(inputPath, body);
      const python = process.env.TANKLAB_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
      const importer = path.join(ROOT, 'tools', 'import_replay.py');
      const result = await execFileAsync(python, [importer, inputPath, pendingPath, '--source-name', sourceName], {
        cwd: ROOT, timeout: 300000, maxBuffer: 4 * 1024 * 1024,
      });
      const replay = JSON.parse(await readFile(pendingPath, 'utf8'));
      replay.id = `${replay.id}_${token.slice(0, 8)}`;
      const targetPath = path.join(REPLAY_DIR, `${replay.id}.json`);
      await writeFile(targetPath, JSON.stringify(replay));
      await unlink(pendingPath);
      pendingPath = null;
      sendJson(res, 201, {
        id: replay.id,
        summary: {
          map_name: replay.meta?.map_name,
          duration: replay.meta?.duration,
          vehicle_count: replay.vehicles?.length || 0,
          tracked_vehicles: replay.diagnostics?.tracked_vehicles || 0,
          movement_frames: replay.diagnostics?.movement_frames || 0,
          event_count: replay.events?.length || 0,
        },
        importer_output: (result.stdout || '').trim(),
      });
    } catch (error) {
      sendJson(res, 400, { error: error.stderr?.toString()?.trim() || error.message || 'Ошибка импорта реплея.' });
    } finally {
      if (inputPath) await unlink(inputPath).catch(() => {});
      if (pendingPath) await unlink(pendingPath).catch(() => {});
    }
    return;
  }
  const replayMatch = url.pathname.match(/^\/api\/replays\/([^/]+)$/);
  if (replayMatch && req.method === 'GET') {
    const id = safeReplayId(decodeURIComponent(replayMatch[1]));
    if (!id) { sendJson(res, 400, { error: 'Некорректный id реплея.' }); return; }
    try {
      const data = await readFile(path.join(REPLAY_DIR, `${id}.json`));
      res.writeHead(200, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
      res.end(data);
    } catch { sendJson(res, 404, { error: 'Реплей не найден.' }); }
    return;
  }
  if (url.pathname === '/health') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ status: 'ok', mode, sim_hz: SIM_HZ, clients: clients.size, tick: battle.tick }));
    return;
  }
  if (url.pathname === '/api/config') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ map: mapConfig, vehicles: vehicleConfig }));
    return;
  }
  if (url.pathname === '/api/map-geometry') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(mapGeometryForAgents(battle)));
    return;
  }
  res.writeHead(404, { 'content-type': 'application/json' });
  res.end(JSON.stringify({ error: 'not_found' }));
});

const wss = new WebSocketServer({ noServer: true, maxPayload: 2 * 1024 * 1024 });
server.on('upgrade', (req, socket, head) => {
  const pathname = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`).pathname;
  if (pathname !== '/render' && pathname !== '/agent') { socket.destroy(); return; }
  wss.handleUpgrade(req, socket, head, ws => {
    ws.role = pathname.slice(1);
    wss.emit('connection', ws, req);
  });
});

wss.on('connection', (ws) => {
  clients.add(ws);
  (ws.role === 'agent' ? agentClients : renderClients).add(ws);
  send(ws, snapshot());
  if (ws.role === 'agent') send(ws, { type: 'server_info', mode, sim_hz: SIM_HZ, api_version: 1 });
  ws.on('message', raw => {
    let message;
    try { message = JSON.parse(raw.toString()); }
    catch { send(ws, { type: 'error', error: 'invalid_json' }); return; }
    if (ws.role === 'agent') { applyAgentMessage(ws, message); return; }
    if (message.type === 'pause') { battle.paused = Boolean(message.paused); mode = 'realtime'; broadcast(snapshot()); }
    else if (message.type === 'reset') { mode = 'realtime'; resetBattle(message.seed); battle.paused = false; speed = 1; accumulator = 0; }
    else if (message.type === 'speed') { speed = Math.max(0.25, Math.min(4, Number(message.value) || 1)); }
    else if (message.type === 'control') {
      if (message.entity_id && message.action) manualAction[message.entity_id] = message.action;
    }
    else if (message.type === 'manual_release' && message.entity_id) delete manualAction[message.entity_id];
    else if (message.type === 'map_config' && message.config) {
      try {
        mapConfig = message.config;
        resetBattle(Date.now());
        send(ws, { type: 'map_config_loaded', name: mapConfig.name || mapConfig.id || 'Custom map' });
      } catch (error) { send(ws, { type: 'error', error: `map_config: ${error.message}` }); }
    }
    else if (message.type === 'vehicle_config' && message.config) {
      try {
        vehicleConfig = message.config;
        resetBattle(Date.now());
        send(ws, { type: 'vehicle_config_loaded', count: vehicleConfig.catalog?.length || 0 });
      } catch (error) { send(ws, { type: 'error', error: `vehicle_config: ${error.message}` }); }
    }
    else if (message.type === 'get_telemetry') send(ws, { type: 'telemetry', format: 'jsonl', content: exportTelemetry(battle) });
  });
  ws.on('close', () => { clients.delete(ws); renderClients.delete(ws); agentClients.delete(ws); });
  ws.on('error', () => { clients.delete(ws); renderClients.delete(ws); agentClients.delete(ws); });
});

setInterval(() => {
  if (mode !== 'realtime' || battle.paused || battle.ended) return;
  accumulator += speed;
  const frames = Math.floor(accumulator);
  if (frames < 1) return;
  accumulator -= frames;
  stepBattle(battle, manualAction, frames);
  broadcast(snapshot());
}, 1000 / SIM_HZ);

server.listen(PORT, HOST, () => {
  process.stdout.write(`Tank Agent Lab server: http://${HOST}:${PORT}/health\nAgent WebSocket: ws://${HOST}:${PORT}/agent\n`);
});

process.on('SIGINT', () => { for (const ws of clients) ws.close(); server.close(() => process.exit(0)); });
