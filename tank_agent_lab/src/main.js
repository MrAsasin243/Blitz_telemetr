import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import './style.css';

const $ = (id) => document.getElementById(id);
const viewport = $('viewport');
const scene = new THREE.Scene();
scene.background = new THREE.Color('#111a15');
scene.fog = new THREE.Fog('#111a15', 680, 1500);
const camera = new THREE.PerspectiveCamera(54, 1, 0.1, 3000);
camera.position.set(300, 360, 330);
const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.12;
renderer.domElement.id = 'threeCanvas';
renderer.domElement.setAttribute('aria-label', '3D arena viewer');
viewport.prepend(renderer.domElement);

const controls = new OrbitControls(camera, renderer.domElement);
controls.target.set(0, 0, 0);
controls.enableDamping = true;
controls.dampingFactor = 0.075;
controls.maxPolarAngle = Math.PI * 0.49;
controls.minDistance = 13;
controls.maxDistance = 1200;
controls.screenSpacePanning = true;

scene.add(new THREE.HemisphereLight('#c3d0c0', '#202b24', 1.35));
const keyLight = new THREE.DirectionalLight('#f0eadb', 2.1);
keyLight.position.set(-45, 80, 35);
keyLight.castShadow = false;
scene.add(keyLight);
const fillLight = new THREE.DirectionalLight('#8da9a0', 0.55);
fillLight.position.set(55, 35, -55); scene.add(fillLight);

const floor = new THREE.Mesh(new THREE.PlaneGeometry(160, 160), new THREE.MeshStandardMaterial({ color: '#28332b', roughness: 0.98, metalness: 0.02 }));
floor.rotation.x = -Math.PI / 2; floor.position.y = -0.07; floor.receiveShadow = true; scene.add(floor);
const grid = new THREE.GridHelper(120, 60, '#47594b', '#354238');
grid.position.y = 0.015;
grid.material.transparent = true; grid.material.opacity = 0.28;
scene.add(grid);

const tankRoot = new THREE.Group(); scene.add(tankRoot);
const mapRoot = new THREE.Group(); scene.add(mapRoot);
const overlayRoot = new THREE.Group(); scene.add(overlayRoot);
const projectileRoot = new THREE.Group(); scene.add(projectileRoot);
const tankObjects = new Map();
const projectileObjects = new Map();
let selectedId = null;
let latestSnapshot = null;
let socket = null;
let mapObjectUrl = null;
let playzoneObjectUrl = null;
let currentMapFile = null;
let terrainMesh = null;
let terrainHeightSampler = null;
let playzoneLine = null;
let followSelected = false;
let manualMode = false;
let paused = false;
let mapConfig = null;
let vehicleConfig = null;
let lastEventSeq = 0;
let lastMatchId = null;
let keyState = new Set();
let latestMapTransform = null;
let lastOverlaySignature = "";
const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();
const worldPosition = new THREE.Vector3();

const TEAM_COLORS = [0x6f9ca4, 0xb77f70];
const TEAM_EMISSIVE = [0x172b31, 0x321f1b];
const TRACK_COLOR = 0x343d37;
const sharedMaterials = {
  track: new THREE.MeshStandardMaterial({ color: TRACK_COLOR, roughness: 0.95 }),
  metal: new THREE.MeshStandardMaterial({ color: '#58665b', roughness: 0.62, metalness: 0.25 }),
  barrel: new THREE.MeshStandardMaterial({ color: '#65736a', roughness: 0.55, metalness: 0.3 }),
  selection: new THREE.MeshBasicMaterial({ color: '#b5cda9', transparent: true, opacity: 0.8, side: THREE.DoubleSide })
};

function makeTankMesh(vehicle) {
  const group = new THREE.Group();
  group.userData.entityId = vehicle.id;
  const v = vehicle.visual || { length: 5, width: 3, height: 1.5, turret: 1.2, barrel: 2.4 };
  const teamMaterial = new THREE.MeshStandardMaterial({
    color: TEAM_COLORS[vehicle.team], roughness: 0.78, metalness: 0.12,
    emissive: TEAM_EMISSIVE[vehicle.team], emissiveIntensity: 0.12
  });
  const hull = new THREE.Mesh(new THREE.BoxGeometry(v.width * 0.72, v.height * 0.48, v.length * 0.72), teamMaterial);
  hull.position.y = v.height * 0.48;
  hull.castShadow = true; hull.receiveShadow = true; group.add(hull);

  for (const side of [-1, 1]) {
    const track = new THREE.Mesh(new THREE.BoxGeometry(v.width * 0.2, v.height * 0.48, v.length * 0.92), sharedMaterials.track);
    track.position.set(side * v.width * 0.4, v.height * 0.28, 0); track.castShadow = true; group.add(track);
    for (let i = 0; i < 4; i++) {
      const wheel = new THREE.Mesh(new THREE.CylinderGeometry(v.height * 0.16, v.height * 0.16, v.width * 0.12, 9), sharedMaterials.metal);
      wheel.rotation.z = Math.PI / 2;
      wheel.position.set(side * v.width * 0.41, v.height * 0.24, -v.length * 0.32 + i * v.length * 0.21);
      group.add(wheel);
    }
  }
  const turret = new THREE.Group();
  turret.position.y = v.height * 0.76;
  const turretBase = new THREE.Mesh(new THREE.CylinderGeometry(v.turret * 0.58, v.turret * 0.67, v.height * 0.24, 10), sharedMaterials.track);
  turretBase.position.y = v.height * 0.08; turret.add(turretBase);
  const turretBody = new THREE.Mesh(new THREE.BoxGeometry(v.width * 0.46, v.height * 0.42, v.turret * 1.25), teamMaterial);
  turretBody.position.y = v.height * 0.29; turretBody.castShadow = true; turret.add(turretBody);
  const barrel = new THREE.Mesh(new THREE.CylinderGeometry(0.11, 0.14, v.barrel, 8), sharedMaterials.barrel);
  barrel.rotation.x = Math.PI / 2;
  barrel.position.set(0, v.height * 0.31, v.turret * 0.62 + v.barrel * 0.5 - 0.15);
  barrel.castShadow = true; turret.add(barrel);
  group.add(turret);
  group.userData.turret = turret;

  const ring = new THREE.Mesh(new THREE.RingGeometry(2.4, 2.55, 48), sharedMaterials.selection);
  ring.rotation.x = -Math.PI / 2; ring.position.y = 0.04; ring.visible = false; group.add(ring);
  group.userData.selectionRing = ring;
  return group;
}

function groundHeightAt(x, z) {
  const grid = terrainHeightSampler;
  if (!grid) return 0;
  const cell = (values, value) => {
    if (value <= values[0]) return [0, 0];
    const last = values.length - 1;
    if (value >= values[last]) return [last - 1, 1];
    let lo = 0, hi = last;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (values[mid] <= value) lo = mid; else hi = mid;
    }
    return [lo, (value - values[lo]) / (values[lo + 1] - values[lo])];
  };
  if (grid.xs.length < 2 || grid.zs.length < 2) return 0;
  const [ix, tx] = cell(grid.xs, x);
  const [iz, tz] = cell(grid.zs, z);
  const at = (a, b) => grid.heights[a * grid.zs.length + b];
  const h00 = at(ix, iz), h10 = at(ix + 1, iz), h01 = at(ix, iz + 1), h11 = at(ix + 1, iz + 1);
  const h0 = h00 + (h10 - h00) * tx;
  const h1 = h01 + (h11 - h01) * tx;
  return h0 + (h1 - h0) * tz;
}

function buildTerrainHeightSampler(mesh) {
  if (!mesh?.geometry?.attributes?.position) return null;
  mesh.updateWorldMatrix(true, false);
  const position = mesh.geometry.attributes.position;
  const matrix = mesh.matrixWorld.elements;
  const count = position.count;
  const xsSet = new Set(), zsSet = new Set();
  const coordsX = new Float32Array(count), coordsY = new Float32Array(count), coordsZ = new Float32Array(count);
  const quant = value => Math.round(value * 100) / 100;
  for (let i = 0; i < count; i++) {
    const px = position.getX(i), py = position.getY(i), pz = position.getZ(i);
    const x = matrix[0] * px + matrix[4] * py + matrix[8] * pz + matrix[12];
    const y = matrix[1] * px + matrix[5] * py + matrix[9] * pz + matrix[13];
    const z = matrix[2] * px + matrix[6] * py + matrix[10] * pz + matrix[14];
    coordsX[i] = x; coordsY[i] = y; coordsZ[i] = z;
    xsSet.add(quant(x)); zsSet.add(quant(z));
  }
  const xs = Array.from(xsSet).sort((a, b) => a - b);
  const zs = Array.from(zsSet).sort((a, b) => a - b);
  const xIndex = new Map(xs.map((value, index) => [value, index]));
  const zIndex = new Map(zs.map((value, index) => [value, index]));
  const heights = new Float32Array(xs.length * zs.length);
  const counts = new Uint8Array(heights.length);
  for (let i = 0; i < count; i++) {
    const ix = xIndex.get(quant(coordsX[i])), iz = zIndex.get(quant(coordsZ[i]));
    if (ix === undefined || iz === undefined) continue;
    const slot = ix * zs.length + iz;
    heights[slot] = (heights[slot] * counts[slot] + coordsY[i]) / (counts[slot] + 1);
    counts[slot]++;
  }
  return { xs, zs, heights };
}

function ensureTankObjects(snapshot) {
  const aliveIds = new Set(snapshot.vehicles.map(v => v.id));
  for (const [id, object] of tankObjects) {
    if (!aliveIds.has(id)) { tankRoot.remove(object); tankObjects.delete(id); }
  }
  for (const vehicle of snapshot.vehicles) {
    let object = tankObjects.get(vehicle.id);
    const modelSignature = JSON.stringify({template_id:vehicle.template_id,team:vehicle.team,visual:vehicle.visual});
    if (object && object.userData.modelSignature !== modelSignature) {
      tankRoot.remove(object);
      disposeObject3D(object);
      tankObjects.delete(vehicle.id);
      object = null;
    }
    if (!object) {
      object = makeTankMesh(vehicle);
      object.userData.modelSignature = modelSignature;
      tankObjects.set(vehicle.id, object);
      tankRoot.add(object);
    }
    object.position.set(vehicle.x, groundHeightAt(vehicle.x, vehicle.z) + 0.12, vehicle.z);
    object.rotation.y = vehicle.yaw;
    if (object.userData.turret) object.userData.turret.rotation.y = vehicle.turret_yaw;
    if (object.userData.selectionRing) object.userData.selectionRing.visible = vehicle.id === selectedId;
    object.visible = vehicle.alive;
    object.traverse(child => { if (child.isMesh) child.castShadow = vehicle.alive; });
  }
}

function clearGroup(group) {
  while (group.children.length) {
    const child = group.children[0];
    group.remove(child);
    child.traverse?.(node => {
      node.geometry?.dispose?.();
      if (Array.isArray(node.material)) node.material.forEach(material => material.dispose?.());
      else node.material?.dispose?.();
    });
  }
}
function rebuildMapOverlays(map) {
  const signature = JSON.stringify({id:map.id,width:map.width,depth:map.depth,obstacles:map.obstacles,bases:(map.bases||[]).map(b=>({id:b.id,x:b.x,z:b.z,radius:b.radius,owner_team:b.owner_team}))});
  if (signature === lastOverlaySignature) return;
  lastOverlaySignature = signature;
  clearGroup(overlayRoot);
  for (const obstacle of map.obstacles || []) {
    const geometry = new THREE.BoxGeometry(obstacle.width || 5, obstacle.height || 4, obstacle.depth || 5);
    const material = new THREE.MeshStandardMaterial({ color: '#465247', roughness: 1, transparent: true, opacity: 0.9 });
    const block = new THREE.Mesh(geometry, material);
    block.position.set(obstacle.x, groundHeightAt(obstacle.x, obstacle.z) + (obstacle.height || 4) / 2, obstacle.z);
    block.castShadow = true; block.receiveShadow = true; overlayRoot.add(block);
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geometry), new THREE.LineBasicMaterial({ color: '#7b8b79', transparent: true, opacity: 0.34 }));
    edges.position.copy(block.position); overlayRoot.add(edges);
  }
  for (const base of map.bases || []) {
    const teamColor = base.owner_team === 0 ? '#80a9b0' : base.owner_team === 1 ? '#c08c7d' : '#9ca995';
    const ring = new THREE.Mesh(new THREE.TorusGeometry(base.radius || 10, 0.18, 5, 64), new THREE.MeshBasicMaterial({ color: teamColor, transparent: true, opacity: 0.72 }));
    ring.rotation.x = Math.PI / 2; ring.position.set(base.x, groundHeightAt(base.x, base.z) + 0.35, base.z); overlayRoot.add(ring);
    const center = new THREE.Mesh(new THREE.CircleGeometry(0.65, 24), new THREE.MeshBasicMaterial({ color: teamColor, transparent: true, opacity: 0.7 }));
    center.rotation.x = -Math.PI / 2; center.position.set(base.x, groundHeightAt(base.x, base.z) + 0.38, base.z); overlayRoot.add(center);
  }
  floor.scale.set(Math.max(1, map.width / 120), 1, Math.max(1, map.depth / 120));
  grid.scale.set(map.width / 120, 1, map.depth / 120);
}

function updateProjectiles(snapshot) {
  const ids = new Set(snapshot.projectiles.map(p => p.id));
  for (const [id, object] of projectileObjects) {
    if (!ids.has(id)) {
      projectileRoot.remove(object);
      disposeObject3D(object);
      projectileObjects.delete(id);
    }
  }
  for (const p of snapshot.projectiles) {
    let object = projectileObjects.get(p.id);
    if (!object) {
      const color = TEAM_COLORS[p.team];
      object = new THREE.Mesh(new THREE.SphereGeometry(0.24, 8, 8), new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.95 }));
      projectileObjects.set(p.id, object); projectileRoot.add(object);
    }
    object.position.set(p.x, p.y, p.z);
  }
}

function onSnapshot(snapshot) {
  if (!snapshot || snapshot.type !== 'snapshot') return;
  if (lastMatchId && lastMatchId !== snapshot.match_id) {
    lastEventSeq = 0;
    $('eventList').innerHTML = '<div class="empty-state">Новый бой запущен</div>';
  }
  lastMatchId = snapshot.match_id;
  latestSnapshot = snapshot;
  ensureTankObjects(snapshot);
  updateProjectiles(snapshot);
  if (!mapConfig || mapConfig.id !== snapshot.map.id || mapConfig.width !== snapshot.map.width || mapConfig.depth !== snapshot.map.depth) {
    mapConfig = { ...(mapConfig || {}), ...snapshot.map };
    $('mapName').textContent = snapshot.map.name || snapshot.map.id;
    $('mapDimensions').textContent = `${snapshot.map.width} × ${snapshot.map.depth} м`;
    rebuildMapOverlays(snapshot.map);
  } else {
    mapConfig.bases = snapshot.map.bases;
    rebuildMapOverlays(snapshot.map);
  }
  updateHud(snapshot);
  updateRosters(snapshot);
  updateSelected(snapshot);
  updateEvents(snapshot);
  $('telemetryEvents').textContent = snapshot.event_count ?? 0;
  $('telemetryTicks').textContent = snapshot.tick ?? 0;
  $('footerState').textContent = snapshot.ended ? 'Бой завершён' : `${snapshot.tick} ticks · ${snapshot.vehicles.filter(v => v.alive).length} танков активны`;
  $('battleStatus').textContent = snapshot.ended ? 'ЗАВЕРШЁН' : (snapshot.paused ? 'ПАУЗА' : 'В БОЮ');
  paused = Boolean(snapshot.paused);
  $('pauseButton').textContent = paused ? 'Продолжить' : 'Пауза';
}

function updateHud(snapshot) {
  const mins = Math.floor(snapshot.time / 60).toString().padStart(2, '0');
  const secs = Math.floor(snapshot.time % 60).toString().padStart(2, '0');
  $('matchClock').textContent = `${mins}:${secs}`;
  $('scoreA').textContent = Math.floor(snapshot.scores[0]);
  $('scoreB').textContent = Math.floor(snapshot.scores[1]);
  const alive = [0,1].map(t => snapshot.vehicles.filter(v => v.team === t && v.alive).length);
  $('aliveA').textContent = `${alive[0]} / 7`;
  $('aliveB').textContent = `${alive[1]} / 7`;
  $('timeProgress').style.width = `${Math.min(100, snapshot.time / snapshot.time_limit * 100)}%`;
  $('simRate').textContent = '20';
  if (snapshot.ended) $('battleStatus').textContent = snapshot.winner === null ? 'НИЧЬЯ' : `ПОБЕДА TEAM ${snapshot.winner === 0 ? 'A' : 'B'}`;
}

function updateRosters(snapshot) {
  for (const team of [0,1]) {
    const list = $(`roster${team === 0 ? 'A' : 'B'}`);
    const items = snapshot.vehicles.filter(v => v.team === team);
    $(`rosterCount${team === 0 ? 'A' : 'B'}`).textContent = items.filter(v => v.alive).length;
    list.innerHTML = items.map(v => {
      const pct = Math.max(0, v.hp / v.max_hp * 100);
      return `<div class="roster-item ${v.alive ? '' : 'dead'} ${v.id === selectedId ? 'selected' : ''}" data-id="${v.id}">
        <span class="roster-id">${v.id}</span><span class="roster-type">${v.class.slice(0,3)}</span>
        <span class="roster-name">${v.name.split(' · ')[0]}</span><span class="roster-hp">${v.alive ? v.hp : 'OUT'}</span>
        <span class="hp-mini"><span style="width:${pct}%"></span></span></div>`;
    }).join('');
    list.querySelectorAll('.roster-item').forEach(el => el.addEventListener('click', () => selectTank(el.dataset.id)));
  }
}

function selectTank(id) {
  if (manualMode && selectedId && selectedId !== id) send({type:'manual_release',entity_id:selectedId});
  selectedId = id;
  if (latestSnapshot) { ensureTankObjects(latestSnapshot); updateRosters(latestSnapshot); updateSelected(latestSnapshot); }
}

function updateSelected(snapshot) {
  const v = snapshot.vehicles.find(x => x.id === selectedId);
  if (!v) {
    $('selectedName').textContent = 'Не выбран'; $('selectedSub').textContent = 'Выберите танк в списке или на поле боя';
    $('selectedLabel').textContent = 'Танк не выбран'; $('selectedStatus').textContent = '—';
    $('selectedHpText').textContent = '—'; $('selectedHpBar').style.width = '0%';
    for (const id of ['selectedX','selectedZ','selectedSpeed','selectedTurret','selectedMaxSpeed','selectedDamage','selectedReload','selectedRange']) $(id).textContent = '—';
    return;
  }
  $('selectedName').textContent = v.name;
  $('selectedSub').textContent = `${v.id} · ${v.class} · ${v.template_id} · ${v.team === 0 ? 'TEAM A' : 'TEAM B'} · placeholder`;
  $('selectedLabel').textContent = `${v.id} / ${v.class}`;
  $('selectedStatus').textContent = v.alive ? 'ACTIVE' : 'DESTROYED';
  $('selectedStatus').className = `status-pill ${v.alive ? '' : 'dead'}`;
  $('selectedHpText').textContent = `${v.hp} / ${v.max_hp}`;
  $('selectedHpBar').style.width = `${Math.max(0,v.hp/v.max_hp*100)}%`;
  $('selectedX').textContent = v.x.toFixed(1);
  $('selectedZ').textContent = v.z.toFixed(1);
  $('selectedSpeed').textContent = `${v.speed.toFixed(1)} м/с`;
  $('selectedTurret').textContent = `${(v.turret_yaw * 180 / Math.PI).toFixed(0)}°`;
  $('selectedMaxSpeed').textContent = `${v.stats?.max_speed ?? '—'} м/с`;
  $('selectedDamage').textContent = `${v.stats?.damage ?? '—'}`;
  $('selectedReload').textContent = `${v.stats?.reload_time ?? '—'} с`;
  $('selectedRange').textContent = `${v.stats?.max_range ?? '—'} м`;
}

function eventText(event) {
  const name = id => latestSnapshot?.vehicles.find(v => v.id === id)?.name || id;
  switch (event.type) {
    case 'battle_start': return ['Начало боя', 'Матч 7×7 запущен', ''];
    case 'shot_fired': return ['Выстрел', `${name(event.entity_id)} произвёл выстрел`, ''];
    case 'hit': return ['Попадание', `${name(event.shooter)} → ${name(event.target)} · −${event.damage} HP`, 'damage'];
    case 'kill': return ['Уничтожение', `${name(event.killer)} вывел из строя ${name(event.victim)}`, 'damage'];
    case 'base_captured': return ['Захват базы', `База ${event.base} — TEAM ${event.owner_team === 0 ? 'A' : 'B'}`, 'capture'];
    case 'score_tick': return ['Очки', `TEAM ${event.team === 0 ? 'A' : 'B'} · +${event.delta}`, 'capture'];
    case 'battle_end': return ['Конец боя', event.winner_team === null ? 'Ничья' : `Победа TEAM ${event.winner_team === 0 ? 'A' : 'B'}`, ''];
    default: return null;
  }
}
function updateEvents(snapshot) {
  const events = snapshot.events || [];
  const fresh = events.filter(e => e.seq > lastEventSeq).map(e => ({...e, label:eventText(e)})).filter(e => e.label);
  if (fresh.length) {
    const list = $('eventList');
    if (list.querySelector('.empty-state')) list.innerHTML = '';
    for (const e of fresh.slice(-12)) {
      const mins = Math.floor(e.time/60).toString().padStart(2,'0');
      const secs = Math.floor(e.time%60).toString().padStart(2,'0');
      const entry = document.createElement('div'); entry.className = `event-entry ${e.label[2]}`;
      entry.innerHTML = `<span class="event-time">${mins}:${secs}</span><div><strong>${e.label[0]}</strong><br>${e.label[1]}</div>`;
      list.prepend(entry);
    }
    while (list.children.length > 35) list.lastElementChild.remove();
  }
  if (events.length) lastEventSeq = Math.max(lastEventSeq, ...events.map(e => e.seq || 0));
  $('eventCount').textContent = snapshot.event_count || 0;
}

function toast(message, error=false) {
  const old = document.querySelector('.toast'); if (old) old.remove();
  const el = document.createElement('div'); el.className = `toast ${error ? 'error' : ''}`; el.textContent = message;
  viewport.append(el); setTimeout(() => el.remove(), 3000);
}

function connectSocket() {
  const host = location.hostname || '127.0.0.1';
  socket = new WebSocket(`ws://${host}:8765/render`);
  socket.addEventListener('open', () => {
    $('connectionDot').classList.add('online');
    $('connectionLabel').textContent = 'СИМУЛЯЦИЯ ПОДКЛЮЧЕНА';
    $('footerState').textContent = 'WebSocket connected';
    socket.send(JSON.stringify({ type: 'ping' }));
  });
  socket.addEventListener('message', event => {
    let message; try { message = JSON.parse(event.data); } catch { return; }
    if (message.type === 'snapshot') onSnapshot(message);
    else if (message.type === 'map_config_loaded') toast(`Конфигурация карты: ${message.name}`);
    else if (message.type === 'vehicle_config_loaded') toast(`Загружено типов танков: ${message.count}`);
    else if (message.type === 'telemetry') downloadText(message.content, `tank-battle-${Date.now()}.jsonl`, 'application/x-ndjson');
    else if (message.type === 'error') toast(message.error, true);
  });
  socket.addEventListener('close', () => {
    $('connectionDot').classList.remove('online');
    $('connectionLabel').textContent = 'НЕТ СОЕДИНЕНИЯ С СИМУЛЯЦИЕЙ';
    $('footerState').textContent = 'Запустите npm run dev';
  });
  socket.addEventListener('error', () => $('connectionLabel').textContent = 'ОШИБКА ПОДКЛЮЧЕНИЯ');
}
function send(payload) { if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(payload)); }
function downloadText(text, filename, type) {
  const blob = new Blob([text], {type}); const url = URL.createObjectURL(blob);
  const a = document.createElement('a'); a.href = url; a.download = filename; a.click();
  URL.revokeObjectURL(url);
}

async function loadDefaultConfig() {
  try {
    const response = await fetch('http://127.0.0.1:8765/api/config');
    if (!response.ok) throw new Error('API config unavailable');
    const config = await response.json();
    mapConfig = config.map; vehicleConfig = config.vehicles;
    $('mapName').textContent = mapConfig.name || mapConfig.id;
    $('mapDimensions').textContent = `${mapConfig.width} × ${mapConfig.depth} м`;
    $('tankConfigLabel').textContent = `${vehicleConfig.catalog?.length || 0} шаблона`;
    rebuildMapOverlays({ ...mapConfig, bases: (mapConfig.bases || []).map(b => ({...b,owner_team:null})) });
    drawPlayzoneBoundary(mapConfig.playzone_boundary);
    if (mapConfig.visual?.full_model) loadFullMapUrl(mapConfig.visual.full_model, true);
    const boundaryCount = mapConfig.playzone_boundary?.length || mapConfig.playable_polygon?.length || 0;
    $('mapHint').textContent = `FULL загружается · PLAYZONE: ${boundaryCount} точек границы · движение ограничено полигоном.`;
  } catch (error) { console.warn(error); }
}

function disposeObject3D(root) {
  root.traverse?.(node => {
    node.geometry?.dispose?.();
    if (Array.isArray(node.material)) node.material.forEach(material => material.dispose?.());
    else node.material?.dispose?.();
  });
}

// The supplied DAVA FULL GLB contains geometry and UVs, but no materials,
// texture images or PBR definitions. Keep a local procedural fallback for
// the Landscape mesh so the playable ground is never rendered as a black void.
const terrainTexture = new THREE.TextureLoader().load(
  '/maps/rudniki_v2/terrain_procedural.png',
  texture => {
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());
    texture.wrapS = THREE.ClampToEdgeWrapping;
    texture.wrapT = THREE.ClampToEdgeWrapping;
    texture.needsUpdate = true;
  },
  undefined,
  error => console.warn('Procedural terrain texture could not be loaded:', error)
);
terrainTexture.colorSpace = THREE.SRGBColorSpace;

function applyMapMaterials(root) {
  root.traverse(node => {
    if (!node.isMesh) return;
    const name = (node.name || '').toLowerCase();
    const hasAuthoredTexture = node.material && (
      (Array.isArray(node.material) ? node.material : [node.material])
        .some(material => material?.map || material?.normalMap || material?.roughnessMap)
    );

    if (name.includes('landscape')) {
      // Some terrain exports omit normals although they contain UV coordinates.
      // Recompute only when needed; the landscape has 262k vertices.
      if (!node.geometry.getAttribute('normal')) node.geometry.computeVertexNormals();
      if (!hasAuthoredTexture) {
        node.material = new THREE.MeshStandardMaterial({
          map: terrainTexture,
          color: '#ffffff',
          roughness: 1,
          metalness: 0,
          emissive: '#242719',
          emissiveIntensity: 0.08,
          side: THREE.DoubleSide
        });
      }
    } else if (!hasAuthoredTexture) {
      let color = '#858477';
      if (name.startsWith('bld_')) color = '#938c7b';
      else if (name.startsWith('env_')) color = '#697064';
      else if (name.includes('water')) color = '#536e72';
      node.material = new THREE.MeshStandardMaterial({
        color, roughness: 0.88, metalness: 0.02, side: THREE.DoubleSide
      });
    }
    node.castShadow = false;
    node.receiveShadow = true;
  });
}

function drawPlayzoneBoundary(points) {
  if (playzoneLine) {
    mapRoot.remove(playzoneLine);
    playzoneLine.geometry.dispose();
    playzoneLine.material.dispose();
    playzoneLine = null;
  }
  if (!Array.isArray(points) || points.length < 3) return;
  const vertices = [];
  for (const point of points) {
    if (!Array.isArray(point) || point.length < 3) continue;
    vertices.push(Number(point[0]), Number(point[1]), Number(point[2]));
  }
  if (vertices.length < 9) return;
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
  const material = new THREE.LineBasicMaterial({ color: '#f04f45', transparent: true, opacity: 0.98, depthTest: false });
  playzoneLine = new THREE.LineLoop(geometry, material);
  playzoneLine.renderOrder = 20;
  mapRoot.add(playzoneLine);
}

function clearMapScene() {
  clearGroup(mapRoot);
  terrainMesh = null;
  terrainHeightSampler = null;
  playzoneLine = null;
}

function mountFullMap(gltf, label, preferConfiguredOffset = false) {
  clearMapScene();
  const object = gltf.scene;
  object.updateMatrixWorld(true);
  const landscape = object.getObjectByName(mapConfig?.visual?.full_mesh || 'Landscape');
  const bounds = new THREE.Box3().setFromObject(landscape || object);
  const size = bounds.getSize(new THREE.Vector3());
  const center = bounds.getCenter(new THREE.Vector3());
  const configured = mapConfig?.coordinate_system?.origin_offset;
  const offset = preferConfiguredOffset && configured
    ? { x: Number(configured.x) || 0, y: Number(configured.y) || 0, z: Number(configured.z) || 0 }
    : { x: -center.x, y: -bounds.min.y, z: -center.z };
  object.position.set(offset.x, offset.y, offset.z);
  object.updateMatrixWorld(true);
  applyMapMaterials(object);
  mapRoot.add(object);
  object.updateMatrixWorld(true);
  terrainMesh = object.getObjectByName(mapConfig?.visual?.full_mesh || 'Landscape') || null;
  terrainHeightSampler = buildTerrainHeightSampler(terrainMesh);
  latestMapTransform = offset;
  floor.visible = false;
  grid.visible = false;
  drawPlayzoneBoundary(mapConfig?.playzone_boundary);

  const targetY = groundHeightAt(0, 0);
  if (mapConfig) {
    lastOverlaySignature = '';
    rebuildMapOverlays({ ...mapConfig, bases: (mapConfig.bases || []).map(base => ({ ...base, owner_team: null })) });
  }
  controls.target.set(0, targetY, 0);
  camera.position.set(Math.max(220, size.x * 0.48), targetY + Math.max(220, size.x * 0.60), Math.max(240, size.z * 0.52));
  controls.update();
  $('mapName').textContent = label || mapConfig?.name || 'FULL';
  $('mapDimensions').textContent = `${Math.round(size.x)} × ${Math.round(size.z)} м`;
  $('mapHint').textContent = `FULL загружен · ${Math.round(size.x)} × ${Math.round(size.z)} м · рельеф: ${terrainHeightSampler ? `${terrainHeightSampler.xs.length} × ${terrainHeightSampler.zs.length}` : 'нет heightmap'}.`;
  toast(`FULL загружен: ${label || 'карта'}`);
}

function loadFullMapUrl(url, preferConfiguredOffset = false) {
  const loader = new GLTFLoader();
  $('mapHint').textContent = `Загрузка FULL: ${url}…`;
  loader.load(url, gltf => mountFullMap(gltf, mapConfig?.name || url.split('/').pop(), preferConfiguredOffset), undefined, error => {
    $('mapHint').textContent = `Ошибка загрузки FULL: ${error.message}`;
    toast('Не удалось загрузить FULL GLB', true);
  });
}

function loadMapFile(file) {
  if (!file) return;
  currentMapFile = file;
  if (mapObjectUrl) URL.revokeObjectURL(mapObjectUrl);
  mapObjectUrl = URL.createObjectURL(file);
  const loader = new GLTFLoader();
  $('mapHint').textContent = `Загрузка FULL ${file.name}…`;
  loader.load(mapObjectUrl, gltf => mountFullMap(gltf, file.name, false), undefined, error => {
    $('mapHint').textContent = `Ошибка загрузки FULL GLB: ${error.message}`;
    toast('Не удалось загрузить FULL GLB', true);
  });
}

function extractPlayzoneLoop(gltf) {
  gltf.scene.updateMatrixWorld(true);
  let mesh = null;
  gltf.scene.traverse(node => {
    if (node.isMesh && node.geometry?.attributes?.position && node.geometry?.index && (!mesh || node.geometry.index.count > mesh.geometry.index.count)) mesh = node;
  });
  if (!mesh) throw new Error('В PLAYZONE не найдена индексированная треугольная сетка');
  const geometry = mesh.geometry;
  const position = geometry.attributes.position;
  const indices = geometry.index.array;
  const vertexCount = position.count;
  const triangleCount = Math.floor(indices.length / 3);
  const edgeKeys = new Float64Array(triangleCount * 3);
  let cursor = 0;
  for (let i = 0; i < triangleCount; i++) {
    const a = indices[i * 3], b = indices[i * 3 + 1], c = indices[i * 3 + 2];
    edgeKeys[cursor++] = Math.min(a, b) * vertexCount + Math.max(a, b);
    edgeKeys[cursor++] = Math.min(b, c) * vertexCount + Math.max(b, c);
    edgeKeys[cursor++] = Math.min(c, a) * vertexCount + Math.max(c, a);
  }
  edgeKeys.sort();
  const adjacency = new Map();
  for (let i = 0; i < edgeKeys.length;) {
    let j = i + 1;
    while (j < edgeKeys.length && edgeKeys[j] === edgeKeys[i]) j++;
    if (j - i === 1) {
      const a = Math.floor(edgeKeys[i] / vertexCount);
      const b = edgeKeys[i] - a * vertexCount;
      if (!adjacency.has(a)) adjacency.set(a, []);
      if (!adjacency.has(b)) adjacency.set(b, []);
      adjacency.get(a).push(b); adjacency.get(b).push(a);
    }
    i = j;
  }
  if (!adjacency.size || Array.from(adjacency.values()).some(neighbours => neighbours.length !== 2)) {
    throw new Error('Граница PLAYZONE не образует замкнутую линию без ветвлений');
  }
  const visited = new Set();
  let largest = [];
  for (const start of adjacency.keys()) {
    if (visited.has(start)) continue;
    const stack = [start], component = [];
    visited.add(start);
    while (stack.length) {
      const current = stack.pop(); component.push(current);
      for (const next of adjacency.get(current)) if (!visited.has(next)) { visited.add(next); stack.push(next); }
    }
    if (component.length > largest.length) largest = component;
  }
  const start = largest[0];
  const loop = [start];
  let previous = -1, current = start;
  for (let guard = 0; guard <= largest.length; guard++) {
    const neighbours = adjacency.get(current);
    const next = neighbours[0] === previous ? neighbours[1] : neighbours[0];
    if (next === start) break;
    loop.push(next); previous = current; current = next;
  }
  if (loop.length !== largest.length) throw new Error('Не удалось пройти весь контур PLAYZONE');
  const origin = latestMapTransform || { x: 0, y: 0, z: 0 };
  const line = [];
  const polygon = [];
  const point = new THREE.Vector3();
  for (const index of loop) {
    point.fromBufferAttribute(position, index);
    mesh.localToWorld(point);
    const x = point.x + origin.x, y = point.y + origin.y, z = point.z + origin.z;
    line.push([Number(x.toFixed(4)), Number((y + 0.45).toFixed(4)), Number(z.toFixed(4))]);
    polygon.push({ x: Number(x.toFixed(4)), z: Number(z.toFixed(4)) });
  }
  return { line, polygon, meshName: mesh.name, vertexCount: loop.length };
}

function loadPlayzoneFile(file) {
  if (!file) return;
  if (!latestMapTransform) {
    toast('Сначала загрузите FULL, затем PLAYZONE', true);
    return;
  }
  if (playzoneObjectUrl) URL.revokeObjectURL(playzoneObjectUrl);
  playzoneObjectUrl = URL.createObjectURL(file);
  const loader = new GLTFLoader();
  $('mapHint').textContent = `Извлечение игровой границы из ${file.name}…`;
  loader.load(playzoneObjectUrl, gltf => {
    try {
      const boundary = extractPlayzoneLoop(gltf);
      mapConfig = mapConfig || {};
      mapConfig.playable_polygon = boundary.polygon;
      mapConfig.playzone_boundary = boundary.line;
      mapConfig.visual = { ...(mapConfig.visual || {}), playzone_source: file.name, playzone_mesh: boundary.meshName };
      drawPlayzoneBoundary(boundary.line);
      send({ type: 'map_config', config: mapConfig });
      $('mapHint').textContent = `PLAYZONE подключён · ${boundary.vertexCount} граничных вершин · движение ограничено контуром.`;
      toast(`PLAYZONE загружен: ${boundary.vertexCount} вершин`);
      gltf.scene.traverse(node => { if (node.isMesh) node.geometry.dispose(); });
    } catch (error) {
      $('mapHint').textContent = `Ошибка PLAYZONE: ${error.message}`;
      toast(`Не удалось разобрать PLAYZONE: ${error.message}`, true);
    }
  }, undefined, error => {
    $('mapHint').textContent = `Ошибка загрузки PLAYZONE: ${error.message}`;
    toast('Не удалось загрузить PLAYZONE GLB', true);
  });
}

$('mapUploadButton').addEventListener('click', () => $('mapFileInput').click());
$('mapFileInput').addEventListener('change', e => loadMapFile(e.target.files[0]));
$('playzoneUploadButton').addEventListener('click', () => $('playzoneFileInput').click());
$('playzoneFileInput').addEventListener('change', e => loadPlayzoneFile(e.target.files[0]));
function bindMapDrop(id, callback) {
  const drop = $(id);
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('drag'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('drag'));
  drop.addEventListener('drop', e => {
    e.preventDefault(); drop.classList.remove('drag');
    const file = e.dataTransfer.files[0];
    if (file?.name.toLowerCase().endsWith('.glb')) callback(file);
  });
}
bindMapDrop('mapDrop', loadMapFile);
bindMapDrop('playzoneDrop', loadPlayzoneFile);
$('mapConfigInput').addEventListener('change', async e => {
  const file = e.target.files[0]; if (!file) return;
  try {
    const config = JSON.parse(await file.text());
    mapConfig = config;
    send({ type: 'map_config', config });
    $('mapName').textContent = mapConfig.name || mapConfig.id;
    $('mapDimensions').textContent = `${mapConfig.width} × ${mapConfig.depth} м`;
    rebuildMapOverlays({ ...mapConfig, bases: (mapConfig.bases || []).map(b => ({...b,owner_team:null})) });
    drawPlayzoneBoundary(mapConfig.playzone_boundary);
    $('mapHint').textContent = `Метаданные карты загружены: ${file.name}`;
    if (currentMapFile) loadMapFile(currentMapFile);
    else if (mapConfig.visual?.full_model) loadFullMapUrl(mapConfig.visual.full_model, true);
  } catch (error) { toast(`Некорректный map.json: ${error.message}`, true); }
});
$('tankConfigButton').addEventListener('click', () => $('tankConfigInput').click());
$('tankConfigInput').addEventListener('change', async e => {
  const file=e.target.files[0]; if(!file)return;
  try { const config=JSON.parse(await file.text()); vehicleConfig=config; send({type:'vehicle_config',config}); $('tankConfigLabel').textContent=`${config.catalog?.length||0} типов`; }
  catch(error){toast(`Некорректный JSON ТТХ: ${error.message}`,true);}
});
$('resetButton').addEventListener('click', () => {lastEventSeq=0;$('eventList').innerHTML='<div class="empty-state">Новый бой запущен</div>';send({type:'reset',seed:Date.now()});});
$('pauseButton').addEventListener('click', () => {paused=!paused;send({type:'pause',paused});$('pauseButton').textContent=paused?'Продолжить':'Пауза';});
$('speedSelect').addEventListener('change', e => send({type:'speed',value:Number(e.target.value)}));
$('cameraFreeButton').addEventListener('click', () => {followSelected=false;$('cameraFreeButton').classList.add('active');$('cameraSelectedButton').classList.remove('active');});
$('cameraSelectedButton').addEventListener('click', () => {followSelected=true;$('cameraSelectedButton').classList.add('active');$('cameraFreeButton').classList.remove('active');});
$('manualModeButton').addEventListener('click', () => {manualMode=!manualMode;$('manualModeButton').textContent=`Ручное управление: ${manualMode?'вкл.':'выкл.'}`;$('manualModeButton').classList.toggle('active',manualMode);if(manualMode)toast('WASD · Q/E · SPACE — управление выбранным танком');else if(selectedId)send({type:'manual_release',entity_id:selectedId});});
$('exportTelemetryButton').addEventListener('click', () => send({type:'get_telemetry'}));
$('openDocsButton').addEventListener('click', () => window.open('/README.md','_blank','noopener'));

renderer.domElement.addEventListener('pointerdown', e => {
  const rect=renderer.domElement.getBoundingClientRect();pointer.x=((e.clientX-rect.left)/rect.width)*2-1;pointer.y=-((e.clientY-rect.top)/rect.height)*2+1;
  raycaster.setFromCamera(pointer,camera);
  const hits=raycaster.intersectObjects([...tankObjects.values()],true);
  if(hits.length){let obj=hits[0].object;while(obj&&!obj.userData.entityId)obj=obj.parent;if(obj?.userData.entityId)selectTank(obj.userData.entityId);}
});

window.addEventListener('keydown', e => {
  if (!manualMode || !selectedId || ['INPUT','TEXTAREA','SELECT'].includes(document.activeElement?.tagName)) return;
  const key=e.key.toLowerCase(); if(['w','a','s','d','q','e',' '].includes(key)){e.preventDefault();keyState.add(key);}
});
window.addEventListener('keyup', e => {keyState.delete(e.key.toLowerCase());});
window.addEventListener('blur', () => keyState.clear());
setInterval(() => {
  if(!manualMode||!selectedId||!latestSnapshot)return;
  const action={throttle:(keyState.has('w')?1:0)-(keyState.has('s')?1:0),turn:(keyState.has('d')?1:0)-(keyState.has('a')?1:0),turret:(keyState.has('e')?1:0)-(keyState.has('q')?1:0),fire:keyState.has(' ')};
  send({type:'control',entity_id:selectedId,action});
},100);

const resizeObserver=new ResizeObserver(() => {
  const w=Math.max(1,viewport.clientWidth),h=Math.max(1,viewport.clientHeight);
  camera.aspect=w/h;camera.updateProjectionMatrix();renderer.setSize(w,h);
});
resizeObserver.observe(viewport);

function animate(){
  requestAnimationFrame(animate);
  controls.update();
  if(followSelected&&latestSnapshot&&selectedId){const v=latestSnapshot.vehicles.find(x=>x.id===selectedId);if(v){const next=new THREE.Vector3(v.x,groundHeightAt(v.x,v.z),v.z);controls.target.lerp(next,0.12);}}
  renderer.render(scene,camera);
}

await loadDefaultConfig();
connectSocket();
animate();
$('viewportLoading').classList.add('hidden');
