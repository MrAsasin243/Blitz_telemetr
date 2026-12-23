const $ = (id) => document.getElementById(id);
const API_BASE = 'http://127.0.0.1:8765';
const canvas = $('replayCanvas');
const ctx = canvas.getContext('2d');
const state = {
  replay: null,
  currentTime: 0,
  duration: 0,
  playing: false,
  speed: 1,
  lastFrame: 0,
  selectedId: null,
  bounds: null,
  transform: null,
  markers: [],
  names: new Map(),
  vehicleById: new Map(),
  colors: new Map(),
  entityEvents: new Map(),
  projectiles: new Map(),
  eventsByType: new Map(),
  resizeObserver: null,
};

const teamPalette = ['#7fb0bb', '#bd8278', '#b5ab78', '#91aa88', '#ad93b5', '#77a18d', '#c18e62', '#8d9cb7'];
const eventLabels = {
  shot: 'Выстрел', hit: 'Попадание', kill: 'Уничтожение', hp: 'Изменение HP',
  base: 'Состояние базы', score: 'Изменение очков', visibility: 'Видимость',
  turret: 'Поворот башни', battle_end: 'Конец боя', reload: 'Состояние перезарядки',
  period: 'Состояние периода боя', avatar_ready: 'Танк готов', statistics: 'Статистика состава',
  arena: 'Прочее событие арены',
};

function formatTime(seconds) {
  const t = Math.max(0, Number(seconds) || 0);
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  return `${String(m).padStart(2, '0')}:${s.toFixed(1).padStart(4, '0')}`;
}
function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
}
function entityName(id) {
  const v = state.vehicleById.get(Number(id));
  return v?.nickname && !v.nickname.startsWith('#') ? v.nickname : `#${id}`;
}
function teamColor(team) {
  return state.colors.get(team) || '#8d9990';
}
function lowerBound(array, time, selector = item => item[0]) {
  let lo = 0, hi = array.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (selector(array[mid]) < time) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}
function positionAt(track, time) {
  if (!track?.length || time < track[0][0]) return null;
  const i = lowerBound(track, time);
  if (i <= 0) return { frame: track[0], previous: null, index: 0 };
  if (i >= track.length) return { frame: track[track.length - 1], previous: track[Math.max(0, track.length - 2)], index: track.length - 1 };
  const a = track[i - 1], b = track[i];
  const span = Math.max(1e-6, b[0] - a[0]);
  const ratio = Math.max(0, Math.min(1, (time - a[0]) / span));
  const lerp = (x, y) => x + (y - x) * ratio;
  let yawDelta = b[4] - a[4];
  while (yawDelta > Math.PI) yawDelta -= Math.PI * 2;
  while (yawDelta < -Math.PI) yawDelta += Math.PI * 2;
  const frame = [time, lerp(a[1],b[1]), lerp(a[2],b[2]), lerp(a[3],b[3]), a[4]+yawDelta*ratio, lerp(a[5],b[5]), lerp(a[6],b[6]), ratio < 1 ? a[7] : b[7]];
  return { frame, previous: a, index: i };
}
function lastEventAt(items, time) {
  if (!items?.length) return null;
  const i = lowerBound(items, time, e => e.t);
  return i === 0 ? null : items[i - 1];
}
function computeBounds(replay) {
  let minX = Infinity, maxX = -Infinity, minZ = Infinity, maxZ = -Infinity;
  for (const track of Object.values(replay.tracks || {})) {
    if (!track.length) continue;
    const stride = Math.max(1, Math.floor(track.length / 250));
    for (let i = 0; i < track.length; i += stride) {
      const p = track[i]; minX = Math.min(minX,p[1]); maxX = Math.max(maxX,p[1]);
      minZ = Math.min(minZ,p[3]); maxZ = Math.max(maxZ,p[3]);
    }
    const p = track[track.length - 1]; minX = Math.min(minX,p[1]); maxX = Math.max(maxX,p[1]);
    minZ = Math.min(minZ,p[3]); maxZ = Math.max(maxZ,p[3]);
  }
  for (const v of replay.vehicles || []) {
    if (v.spawn) { minX=Math.min(minX,v.spawn[0]); maxX=Math.max(maxX,v.spawn[0]); minZ=Math.min(minZ,v.spawn[2]); maxZ=Math.max(maxZ,v.spawn[2]); }
  }
  if (!Number.isFinite(minX)) return {minX:-100,maxX:100,minZ:-100,maxZ:100};
  let dx = maxX-minX, dz=maxZ-minZ;
  if (dx < 1) { minX-=50; maxX+=50; dx=100; }
  if (dz < 1) { minZ-=50; maxZ+=50; dz=100; }
  const padX = Math.max(12,dx*0.08), padZ=Math.max(12,dz*0.08);
  return {minX:minX-padX,maxX:maxX+padX,minZ:minZ-padZ,maxZ:maxZ+padZ};
}
function prepareReplay(replay) {
  state.replay = replay;
  state.duration = Math.max(Number(replay.meta?.duration)||0, Number(replay.diagnostics?.clock_end)||0.01);
  state.currentTime = 0;
  state.selectedId = replay.vehicles?.find(v => v.is_recorder)?.entity_id ?? replay.vehicles?.[0]?.entity_id ?? null;
  state.vehicleById = new Map((replay.vehicles || []).map(v => [Number(v.entity_id),v]));
  state.names = new Map((replay.vehicles || []).map(v => [Number(v.entity_id), v.nickname || `#${v.entity_id}`]));
  state.bounds = computeBounds(replay);
  state.entityEvents = new Map();
  state.projectiles = new Map();
  state.eventsByType = new Map();
  for (const e of replay.events || []) {
    if (e.entity_id != null) {
      const id = Number(e.entity_id);
      if (!state.entityEvents.has(id)) state.entityEvents.set(id, []);
      state.entityEvents.get(id).push(e);
    }
    if (e.type === 'shot') {
      const id = Number(e.projectile_id);
      if (!state.projectiles.has(id)) state.projectiles.set(id,{});
      state.projectiles.get(id).shot = e;
    } else if (e.type === 'projectile_end') {
      const id = Number(e.projectile_id);
      if (!state.projectiles.has(id)) state.projectiles.set(id,{});
      state.projectiles.get(id).end = e;
    }
    if (!state.eventsByType.has(e.type)) state.eventsByType.set(e.type,[]);
    state.eventsByType.get(e.type).push(e);
  }
  const teams = [...new Set((replay.vehicles || []).map(v => v.team).filter(v => v != null))].sort((a,b)=>a-b);
  state.colors = new Map(teams.map((team,i) => [team, teamPalette[i % teamPalette.length]]));
  populateReplayMeta();
  populateVehicles();
  $('timeline').disabled = false;
  $('timeline').max = String(state.duration);
  $('timeline').value = '0';
  $('durationLabel').textContent = formatTime(state.duration);
  $('currentTimeLabel').textContent = formatTime(0);
  $('recordingTag').textContent = `${replay.meta?.client_version || 'UNKNOWN'} · ${replay.decoder?.client_version_verified ? 'SCHEMA VERIFIED' : 'UNVERIFIED SCHEMA'}`;
  $('canvasEmpty').style.display = 'none';
  $('statusText').textContent = 'Реплей загружен';
  renderStats();
  renderAtTime(0);
}
function populateReplayMeta() {
  const r = state.replay;
  const m = r.meta || {}, d = r.diagnostics || {};
  $('replayTitle').textContent = `${m.map_name || 'Неизвестная карта'} · ${m.player_vehicle_name || 'Танк не указан'}`;
  $('replaySubtitle').textContent = `${r.source_filename || 'Импортированный реплей'} · ${m.player_name || 'Игрок не указан'} · ${formatTime(m.duration || 0)}`;
  $('metaMap').textContent = `${m.map_name || '—'}${m.map_id != null ? ` (#${m.map_id})` : ''}`;
  $('metaVersion').textContent = m.client_version || '—';
  $('metaMode').textContent = m.arena_bonus_type ?? 'Неизвестно';
  $('metaResults').textContent = m.results_decoded ? 'Декодированы' : m.results_available ? 'Файл есть, не декодирован' : 'Отсутствует';
  $('metaVehicle').textContent = m.player_vehicle_name || '—';
  const rosters = d.roster_vehicles ?? r.vehicles?.filter(v=>v.team!=null).length ?? 0;
  const tracked = d.tracked_vehicles ?? 0;
  const partial = tracked < (r.vehicles?.length || 0) || rosters < (r.vehicles?.length || 0);
  $('dataWarning').textContent = partial
    ? `Неполная телеметрия: ${tracked} танков имеют трек движения, ростер содержит ${rosters} участников. Отсутствующие траектории не восстанавливаются.`
    : 'В этом файле для всех распознанных танков есть треки движения. Отдельные редкие поля могут отсутствовать.';
  $('diagnostics').innerHTML = [
    `Пакеты: <b>${Number(d.packet_count||0).toLocaleString('ru-RU')}</b>`,
    `Кадры движения: <b>${Number(d.movement_frames||0).toLocaleString('ru-RU')}</b>`,
    `Треки / танки: <b>${tracked} / ${r.vehicles?.length || 0}</b>`,
    `События временной шкалы: <b>${(r.events||[]).length.toLocaleString('ru-RU')}</b>`,
    `Пакеты выстрела / показанные выстрелы: <b>${Number(d.method_counts?.["35"]||0).toLocaleString('ru-RU')} / ${(r.events||[]).filter(e=>e.type==='shot').length.toLocaleString('ru-RU')}</b>`,
    `Схема клиента: <b>${r.decoder?.client_version_verified ? 'проверена' : 'не проверена'}</b>`,
    `Результаты боя: <b>${m.results_decoded ? 'декодированы' : m.results_available ? 'не декодированы' : 'нет файла'}</b>`,
    `Предупреждения разбора: <b>${d.warnings?.length || 0}</b>`,
    ...(d.warnings || []).slice(0,3).map(w=>`<span class="diag-warning">${escapeHtml(w)}</span>`)
  ].join('<br>');
}
function populateVehicles() {
  const vehicles = state.replay.vehicles || [];
  const select = $('vehicleSelect');
  select.innerHTML = '<option value="">Все танки</option>' + vehicles.map(v => {
    const track = state.replay.tracks?.[String(v.entity_id)];
    const label = `${v.nickname || `#${v.entity_id}`} · ${v.team == null ? 'команда ?' : `команда ${v.team}`}${track?.length ? '' : ' · нет трека'}`;
    return `<option value="${v.entity_id}">${escapeHtml(label)}</option>`;
  }).join('');
  select.disabled = vehicles.length === 0;
  const groups = new Map();
  for (const v of vehicles) {
    const key = v.team == null ? 'unknown' : String(v.team);
    if (!groups.has(key)) groups.set(key,[]);
    groups.get(key).push(v);
  }
  $('vehicleList').innerHTML = [...groups.entries()].map(([team,items]) => `
    <div class="vehicle-group-label">${team==='unknown'?'КОМАНДА НЕ УКАЗАНА':`КОМАНДА ${escapeHtml(team)}`}</div>
    ${items.map(v => `<button class="vehicle-row" data-vehicle-id="${v.entity_id}">
      <i class="vehicle-swatch" style="background:${teamColor(v.team)}"></i>
      <span class="vehicle-title">${escapeHtml(v.nickname || `#${v.entity_id}`)}${v.is_recorder?' · Я':''}</span>
      <span class="vehicle-meta">${state.replay.tracks?.[String(v.entity_id)]?.length ? `${state.replay.tracks[String(v.entity_id)].length} кадр.` : 'нет трека'}</span>
    </button>`).join('')}
  `).join('');
  $('vehicleList').querySelectorAll('[data-vehicle-id]').forEach(button => button.addEventListener('click',()=>selectVehicle(Number(button.dataset.vehicleId))));
}
function selectVehicle(id) {
  state.selectedId = id;
  $('vehicleSelect').value = String(id ?? '');
  $('vehicleList').querySelectorAll('.vehicle-row').forEach(button => button.classList.toggle('active', Number(button.dataset.vehicleId)===id));
  renderAtTime(state.currentTime);
}
function renderStats() {
  const r=state.replay,d=r.diagnostics||{}, events=r.events||[];
  $('statVehicles').textContent = r.vehicles?.length ?? 0;
  $('statTracked').textContent = d.tracked_vehicles ?? Object.keys(r.tracks||{}).length;
  $('statFrames').textContent = Number(d.movement_frames||0).toLocaleString('ru-RU');
  $('statEvents').textContent = events.length.toLocaleString('ru-RU');
  $('statShots').textContent = events.filter(e=>e.type==='shot').length;
  $('statHits').textContent = events.filter(e=>e.type==='hit').length;
}
function canvasSize() {
  const rect=canvas.getBoundingClientRect();
  const dpr=Math.min(window.devicePixelRatio||1,2);
  const width=Math.max(1,Math.floor(rect.width*dpr)), height=Math.max(1,Math.floor(rect.height*dpr));
  if(canvas.width!==width||canvas.height!==height){canvas.width=width;canvas.height=height;}
  ctx.setTransform(dpr,0,0,dpr,0,0);
  return {width:rect.width,height:rect.height};
}
function buildTransform(width,height) {
  const b=state.bounds||{minX:-100,maxX:100,minZ:-100,maxZ:100};
  const pad=48, worldW=b.maxX-b.minX, worldH=b.maxZ-b.minZ;
  const scale=Math.min((width-pad*2)/worldW,(height-pad*2)/worldH);
  const drawW=worldW*scale, drawH=worldH*scale;
  const ox=(width-drawW)/2-b.minX*scale;
  const oy=(height-drawH)/2+b.maxZ*scale;
  state.transform={scale,ox,oy,width,height};
  return (x,z)=>({x:ox+x*scale,y:oy-z*scale});
}
function drawGrid(toScreen) {
  const b=state.bounds; if(!b)return;
  const unit=Math.max(b.maxX-b.minX,b.maxZ-b.minZ);
  const step=unit>1000?100:unit>500?50:unit>250?25:10;
  ctx.lineWidth=1;ctx.strokeStyle='#1b2820';ctx.fillStyle='#64756a';ctx.font='9px Segoe UI, sans-serif';
  const startX=Math.ceil(b.minX/step)*step, startZ=Math.ceil(b.minZ/step)*step;
  ctx.beginPath();
  for(let x=startX;x<=b.maxX;x+=step){const p=toScreen(x,0);ctx.moveTo(p.x,0);ctx.lineTo(p.x,state.transform.height);}
  for(let z=startZ;z<=b.maxZ;z+=step){const p=toScreen(0,z);ctx.moveTo(0,p.y);ctx.lineTo(state.transform.width,p.y);}
  ctx.stroke();
  const zero=toScreen(0,0);ctx.strokeStyle='#34463a';ctx.beginPath();ctx.moveTo(zero.x,0);ctx.lineTo(zero.x,state.transform.height);ctx.moveTo(0,zero.y);ctx.lineTo(state.transform.width,zero.y);ctx.stroke();
  for(let x=startX;x<=b.maxX;x+=step*2){const p=toScreen(x,b.minZ);ctx.fillText(`${x}`,p.x+3,state.transform.height-9);}
}
function drawTrack(track,toScreen,time,color,selected) {
  if(!track?.length)return;
  const idx=lowerBound(track,time);
  const end=Math.min(track.length-1,idx<track.length&&track[idx][0]>time?idx-1:idx);
  if(end<0)return;
  const start=Math.max(0,end-600);
  if(end-start<2)return;
  ctx.beginPath();
  for(let i=start;i<=end;i++){
    const p=toScreen(track[i][1],track[i][3]);
    if(i===start)ctx.moveTo(p.x,p.y);else ctx.lineTo(p.x,p.y);
  }
  ctx.strokeStyle=color;ctx.globalAlpha=selected?0.76:0.23;ctx.lineWidth=selected?2.3:1.15;ctx.stroke();ctx.globalAlpha=1;
}
function drawSpawnOnly(v,toScreen,selected) {
  if(!v.spawn)return;
  const p=toScreen(v.spawn[0],v.spawn[2]);
  ctx.beginPath();ctx.arc(p.x,p.y,5,0,Math.PI*2);ctx.strokeStyle=teamColor(v.team);ctx.lineWidth=1.5;ctx.setLineDash([2,2]);ctx.stroke();ctx.setLineDash([]);
  if(selected){ctx.fillStyle='#d8e0d9';ctx.font='600 10px Segoe UI';ctx.fillText(`${v.nickname||`#${v.entity_id}`} · spawn only`,p.x+8,p.y-7);}
  state.markers.push({id:Number(v.entity_id),x:p.x,y:p.y});
}
function drawTank(v,position,toScreen,selected) {
  const f=position.frame, p=toScreen(f[1],f[3]), color=teamColor(v.team), yaw=f[4];
  const scale=Math.max(3,Math.min(8,(state.transform?.scale||1)*3.2));
  const fx=Math.sin(yaw), fy=-Math.cos(yaw), rx=Math.cos(yaw), ry=Math.sin(yaw);
  const nose={x:p.x+fx*scale*1.35,y:p.y+fy*scale*1.35};
  const left={x:p.x-fx*scale*0.72-rx*scale*0.7,y:p.y-fy*scale*0.72-ry*scale*0.7};
  const right={x:p.x-fx*scale*0.72+rx*scale*0.7,y:p.y-fy*scale*0.72+ry*scale*0.7};
  ctx.beginPath();ctx.moveTo(nose.x,nose.y);ctx.lineTo(left.x,left.y);ctx.lineTo(right.x,right.y);ctx.closePath();
  ctx.fillStyle=color;ctx.globalAlpha=selected?1:0.88;ctx.fill();ctx.globalAlpha=1;
  ctx.strokeStyle=selected?'#f0ead8':'#0a110d';ctx.lineWidth=selected?2:1;ctx.stroke();
  const evs=state.entityEvents.get(Number(v.entity_id))||[];
  const turret=lastEventAt(evs.filter(e=>e.type==='turret'),state.currentTime);
  const turretYaw=(turret?.yaw||0)+yaw;
  const tfx=Math.sin(turretYaw),tfy=-Math.cos(turretYaw);
  ctx.strokeStyle='#d9dfd6';ctx.lineWidth=selected?2.2:1.3;ctx.beginPath();ctx.moveTo(p.x,p.y);ctx.lineTo(p.x+tfx*scale*1.3,p.y+tfy*scale*1.3);ctx.stroke();
  if(selected){ctx.beginPath();ctx.arc(p.x,p.y,scale*2.15,0,Math.PI*2);ctx.strokeStyle='#e7e1ca';ctx.lineWidth=1;ctx.setLineDash([3,3]);ctx.stroke();ctx.setLineDash([]);}
  const label=v.nickname||`#${v.entity_id}`;
  if(selected||v.is_recorder){ctx.font=selected?'600 10px Segoe UI':'9px Segoe UI';ctx.fillStyle='#d8e0d9';ctx.fillText(label,p.x+8,p.y-8);}
  state.markers.push({id:Number(v.entity_id),x:p.x,y:p.y});
}
function drawProjectiles(toScreen,time) {
  for(const [id,pair] of state.projectiles){
    const shot=pair.shot,end=pair.end;if(!shot||!end||!Array.isArray(shot.origin)||!Array.isArray(end.position))continue;
    const vel=shot.velocity||[];const hspeed=Math.hypot(vel[0]||0,vel[2]||0);if(hspeed<0.01)continue;
    const distance=Math.hypot(end.position[0]-shot.origin[0],end.position[2]-shot.origin[2]);
    const flight=distance/hspeed;if(!Number.isFinite(flight)||flight<0.05||flight>6)continue;
    const elapsed=time-shot.t;if(elapsed<0||elapsed>flight)continue;
    const fraction=elapsed/flight;
    const x=shot.origin[0]+(end.position[0]-shot.origin[0])*fraction;
    const z=shot.origin[2]+(end.position[2]-shot.origin[2])*fraction;
    const a=toScreen(shot.origin[0],shot.origin[2]),b=toScreen(x,z);
    ctx.strokeStyle='#d9bf85';ctx.globalAlpha=0.48;ctx.lineWidth=1.2;ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();ctx.globalAlpha=1;
    ctx.fillStyle='#f1d59a';ctx.beginPath();ctx.arc(b.x,b.y,2.4,0,Math.PI*2);ctx.fill();
  }
}
function drawCanvas() {
  const {width,height}=canvasSize();
  ctx.clearRect(0,0,width,height);ctx.fillStyle='#0a100d';ctx.fillRect(0,0,width,height);
  if(!state.replay)return;
  const toScreen=buildTransform(width,height);
  drawGrid(toScreen);state.markers=[];
  const vehicles=state.replay.vehicles||[];
  for(const v of vehicles){
    const id=String(v.entity_id),track=state.replay.tracks?.[id];
    const selected=Number(v.entity_id)===Number(state.selectedId);
    drawTrack(track,toScreen,state.currentTime,teamColor(v.team),selected);
  }
  for(const v of vehicles){
    const id=String(v.entity_id),track=state.replay.tracks?.[id];
    const point=positionAt(track,state.currentTime);
    if(point)drawTank(v,point,toScreen,Number(v.entity_id)===Number(state.selectedId));
    else drawSpawnOnly(v,toScreen,Number(v.entity_id)===Number(state.selectedId));
  }
  drawProjectiles(toScreen,state.currentTime);
  const b=state.bounds;
  $('viewRange').textContent=`${Math.round(b.maxX-b.minX)} × ${Math.round(b.maxZ-b.minZ)} м`;
}
function currentEntityState(id,time) {
  const track=state.replay?.tracks?.[String(id)]||[];
  const pos=positionAt(track,time);
  const v=state.vehicleById.get(Number(id));
  const spawnFallback=!pos&&v?.spawn?{frame:[time,v.spawn[0],v.spawn[1],v.spawn[2],0,0,0,0],previous:null,index:0}:null;
  const evs=state.entityEvents.get(Number(id))||[];
  const hp=lastEventAt(evs.filter(e=>e.type==='hp'),time);
  const turret=lastEventAt(evs.filter(e=>e.type==='turret'),time);
  const visibility=lastEventAt(evs.filter(e=>e.type==='visibility'),time);
  const reload=lastEventAt(evs.filter(e=>e.type==='reload'),time);
  let speed=null;
  if(pos?.previous){const dt=Math.max(1e-4,pos.frame[0]-pos.previous[0]);speed=Math.hypot(pos.frame[1]-pos.previous[1],pos.frame[3]-pos.previous[3])/dt;}
  return {pos:pos||spawnFallback,hp,turret,visibility,reload,speed,spawnOnly:!pos&&!!spawnFallback};
}
function renderSelectedState() {
  const id=state.selectedId;const v=state.vehicleById.get(Number(id));
  if(!v){$('selectedVehicleName').textContent='Не выбран';$('selectedVehicleSub').textContent='Выберите танк в списке или на поле';return;}
  const s=currentEntityState(id,state.currentTime),f=s.pos?.frame;
  $('selectedVehicleName').textContent=v.nickname||`#${id}`;
  $('selectedVehicleSub').textContent=`ID ${id} · команда ${v.team??'не указана'}${v.is_recorder?' · записывавший игрок':''}`;
  $('stateX').textContent=f?`${f[1].toFixed(2)}${s.spawnOnly?'*':''}`:'нет трека';
  $('stateY').textContent=f?`${f[2].toFixed(2)}${s.spawnOnly?'*':''}`:'—';
  $('stateZ').textContent=f?`${f[3].toFixed(2)}${s.spawnOnly?'*':''}`:'—';
  $('stateSpeed').textContent=s.spawnOnly?'нет трека':s.speed==null?'—':`${s.speed.toFixed(1)} м/с`;
  $('stateYaw').textContent=s.spawnOnly?'нет трека':f?`${(f[4]*180/Math.PI).toFixed(1)}°`:'—';
  $('stateTurret').textContent=s.turret?`${(s.turret.yaw*180/Math.PI).toFixed(1)}°`:'—';
  $('stateHp').textContent=s.hp?`${s.hp.hp}${v.max_hp?` / ${v.max_hp}`:''}`:(v.max_hp?`до ${v.max_hp}`:'нет данных');
  $('stateVisibility').textContent=s.visibility?(s.visibility.visible?'виден':'не виден'):'нет данных';
  $('stateReload').textContent=s.reload
    ? `${s.reload.time_left==null?'—':`${Number(s.reload.time_left).toFixed(2)} с`} · state ${s.reload.reload_state}`
    : 'нет данных';
  const stats=v.battle_results?.stats||{};
  $('stateDamage').textContent=stats.damage_dealt==null?'—':Number(stats.damage_dealt).toLocaleString('ru-RU');
  $('stateXp').textContent=stats.xp==null?'—':Number(stats.xp).toLocaleString('ru-RU');
  $('stateMileage').textContent=stats.mileage_m==null?'—':`${Number(stats.mileage_m).toLocaleString('ru-RU')} м`;
}
function describeEvent(e) {
  switch(e.type){
    case 'shot': return `<b>${escapeHtml(entityName(e.shooter))}</b> · выстрел`;
    case 'hit': return `<b>${escapeHtml(entityName(e.shooter))}</b> попал по <b>${escapeHtml(entityName(e.target))}</b> · ${e.potential_damage||0} потенциального урона${e.applied?' · применён':''}`;
    case 'kill': return `<b>${escapeHtml(entityName(e.killer))}</b> уничтожил <b>${escapeHtml(entityName(e.victim))}</b>${e.reason!=null?` · причина ${e.reason}`:''}${e.ammo_explosion?' · взрыв боеукладки':''}`;
    case 'base': return `База ${String.fromCharCode(65+(e.base||0))} · прогресс ${e.progress||0}%${e.owner_team!=null?` · владелец ${e.owner_team}`:''}${e.capture_stopped?' · захват остановлен':''}${e.player_on_point?' · игрок на точке':''}`;
    case 'score': return `Команда ${e.team??'?'} · счёт ${e.points??'—'}`;
    case 'battle_end': return `Бой завершён · победитель команды ${e.winner_team??'—'}`;
    case 'reload': return `<b>${escapeHtml(entityName(e.vehicle??e.entity_id))}</b> · состояние ${e.reload_state??'—'} · осталось ${e.time_left==null?'—':`${Number(e.time_left).toFixed(2)} с`} · в магазине ${e.clip_size_left??'—'}`;
    case 'period': return `Период ${e.period??'—'} · осталось ${e.time_left==null?'—':`${Number(e.time_left).toFixed(1)} с`}${e.winner_team!=null?` · winner_team=${e.winner_team}`:''}${e.finish_reason!=null?` · finish_reason=${e.finish_reason}`:''}`;
    case 'avatar_ready': return `${escapeHtml(entityName(e.player))} · готов к бою`;
    case 'statistics': return `Обновление статистики состава · ${e.vehicle_entities?.length??0} танков`;
    case 'arena': return `Событие арены ${e.arena_type} · ${escapeHtml(e.arena_kind||'неизвестный тип')}`;
    case 'hp': return `${escapeHtml(entityName(e.entity_id))} · HP ${e.hp}`;
    default: return escapeHtml(eventLabels[e.type]||e.type);
  }
}
function renderEventList() {
  const events=state.replay?.events||[];const end=lowerBound(events,state.currentTime+1e-6,e=>e.t);
  const startTime=Math.max(0,state.currentTime-12);const start=lowerBound(events,startTime,e=>e.t);
  const window=events.slice(start,end).filter(e=>['shot','hit','kill','base','score','battle_end','reload','period','avatar_ready','arena'].includes(e.type)).slice(-22).reverse();
  $('eventList').innerHTML=window.length?window.map(e=>`<div class="event-row ${e.type}"><span class="event-time">${formatTime(e.t)}</span><span class="event-message"><i class="event-mark"></i>${describeEvent(e)}</span></div>`).join(''):'<div class="empty">Нет значимых событий в последние 12 секунд</div>';
}
function renderAtTime(time) {
  if(!state.replay)return;
  state.currentTime=Math.max(0,Math.min(state.duration,time));
  $('timeline').value=String(state.currentTime);
  $('currentTimeLabel').textContent=formatTime(state.currentTime);
  $('timeReadout').textContent=formatTime(state.currentTime);
  drawCanvas();renderSelectedState();renderEventList();
}
function frame(timestamp) {
  if(state.playing&&state.replay){
    if(state.lastFrame){const dt=Math.min(0.1,(timestamp-state.lastFrame)/1000);const next=state.currentTime+dt*state.speed;if(next>=state.duration){state.playing=false;$('playButton').textContent='▶';renderAtTime(state.duration);}else renderAtTime(next);}
    state.lastFrame=timestamp;
  }else state.lastFrame=timestamp;
  requestAnimationFrame(frame);
}
function setPlaying(value){state.playing=Boolean(value)&&Boolean(state.replay);state.lastFrame=0;$('playButton').textContent=state.playing?'Ⅱ':'▶';$('playButton').title=state.playing?'Пауза':'Воспроизвести';}
async function loadReplay(id) {
  if(!id)return;
  setPlaying(false);$('statusText').textContent='Загрузка данных реплея…';
  try{
    const response=await fetch(`${API_BASE}/api/replays/${encodeURIComponent(id)}`);
    if(!response.ok)throw new Error(`HTTP ${response.status}`);
    const replay=await response.json();
    prepareReplay(replay);
    $('replaySelect').value=id;
    $('statusText').textContent=`Загружен: ${replay.meta?.map_name||'карта не указана'}`;
  }catch(error){$('statusText').textContent=`Ошибка загрузки: ${error.message}`;console.error(error);}
}
async function refreshReplayList(selectId=null) {
  const response=await fetch(`${API_BASE}/api/replays`);
  if(!response.ok)throw new Error('Не удалось получить список реплеев.');
  const data=await response.json();const select=$('replaySelect');
  select.innerHTML=data.replays?.length?data.replays.map(r=>`<option value="${escapeHtml(r.id)}">${escapeHtml(r.map_name)} · ${escapeHtml(r.player_vehicle_name||'танк ?')} · ${formatTime(r.duration)} · ${r.vehicle_count} танк.</option>`).join(''):'<option value="">Нет импортированных реплеев</option>';
  if(selectId&&data.replays?.some(r=>r.id===selectId))select.value=selectId;
  else if(data.replays?.length)select.value=data.replays[0].id;
  if(select.value)await loadReplay(select.value);
  else $('statusText').textContent='Импортируйте файл .tbreplay';
}
async function importFiles(files) {
  const list=[...files];if(!list.length)return;
  setPlaying(false);
  for(let i=0;i<list.length;i++){
    const file=list[i];$('statusText').textContent=`Импорт ${i+1}/${list.length}: ${file.name}`;
    try{
      const response=await fetch(`${API_BASE}/api/replays/import?filename=${encodeURIComponent(file.name)}`,{
        method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file
      });
      const payload=await response.json();
      if(!response.ok)throw new Error(payload.error||`HTTP ${response.status}`);
      $('statusText').textContent=`Импортирован ${file.name}`;
      if(i===list.length-1)await refreshReplayList(payload.id);
    }catch(error){$('statusText').textContent=`Ошибка импорта ${file.name}: ${error.message}`;console.error(error);}
  }
}

$('replaySelect').addEventListener('change',e=>loadReplay(e.target.value));
$('importButton').addEventListener('click',()=>$('replayFiles').click());
$('replayFiles').addEventListener('change',e=>{importFiles(e.target.files);e.target.value='';});
$('playButton').addEventListener('click',()=>{if(state.currentTime>=state.duration)renderAtTime(0);setPlaying(!state.playing);});
$('stepBack').addEventListener('click',()=>{setPlaying(false);renderAtTime(state.currentTime-1);});
$('stepForward').addEventListener('click',()=>{setPlaying(false);renderAtTime(state.currentTime+1);});
$('stopButton').addEventListener('click',()=>{setPlaying(false);renderAtTime(0);});
$('speedSelect').addEventListener('change',e=>state.speed=Math.max(0.1,Number(e.target.value)||1));
$('timeline').addEventListener('input',e=>{setPlaying(false);renderAtTime(Number(e.target.value));});
$('vehicleSelect').addEventListener('change',e=>selectVehicle(e.target.value?Number(e.target.value):null));
canvas.addEventListener('click',e=>{
  const rect=canvas.getBoundingClientRect(),x=e.clientX-rect.left,y=e.clientY-rect.top;
  let best=null,dist=18;
  for(const m of state.markers){const d=Math.hypot(m.x-x,m.y-y);if(d<dist){dist=d;best=m;}}
  if(best)selectVehicle(best.id);
});
window.addEventListener('resize',()=>drawCanvas());
requestAnimationFrame(frame);
refreshReplayList().catch(error=>{$('statusText').textContent=`Ошибка соединения с локальным сервером: ${error.message}`;$('canvasEmpty').textContent='Не удаётся подключиться к серверу. Запустите start.bat.';});
