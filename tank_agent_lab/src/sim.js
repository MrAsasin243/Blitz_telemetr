export const SIM_HZ = 20;
export const DT = 1 / SIM_HZ;
export const TELEMETRY_SCHEMA = "tank-agent-lab.telemetry.v1";

// Maps are immutable during an episode; reuse their expensive navigation grid
// across resets so headless experiment batches do not rebuild it every match.
const NAVIGATION_CACHE = new WeakMap();

const DEFAULT_MAP = {
  id: "training_yard", name: "Тестовая арена", width: 120, depth: 120,
  time_limit: 300, capture_seconds: 8, score_rate: 1,
  spawns: {
    0: Array.from({length:7},(_,i)=>({x:-48,z:-36+i*12,yaw:Math.PI/2})),
    1: Array.from({length:7},(_,i)=>({x:48,z:-36+i*12,yaw:-Math.PI/2}))
  },
  obstacles: [
    {id:"block_west",x:-18,z:-21,width:13,depth:18,height:5},
    {id:"block_east",x:19,z:20,width:15,depth:17,height:6},
    {id:"cover_north",x:0,z:-34,width:23,depth:7,height:4},
    {id:"cover_south",x:1,z:35,width:25,depth:7,height:4}
  ],
  bases:[{id:"A",x:-25,z:0,radius:10},{id:"B",x:0,z:0,radius:10},{id:"C",x:25,z:0,radius:10}]
};

const DEFAULT_CATALOG = [
  {id:"ARC-H1",name:"Atlas H1",class:"HEAVY",placeholder:true,max_hp:1500,max_speed:28,reverse_speed:12,acceleration:8,braking_acceleration:13,coast_deceleration:0.9,rotation_speed:24,turret_rotation_speed:22,gun_pitch_speed:9,min_gun_elevation_deg:-8,max_gun_elevation_deg:18,reload_time:5.2,damage:210,shell_speed:62,shell_gravity:5.5,max_range:78,view_range:72,collision_height:1.8,visual:{length:5.8,width:3.4,height:1.8,turret:1.6,barrel:2.8}},
  {id:"ARC-M1",name:"Morrow M1",class:"MEDIUM",placeholder:true,max_hp:1150,max_speed:42,reverse_speed:18,acceleration:13,braking_acceleration:20,coast_deceleration:1.0,rotation_speed:36,turret_rotation_speed:30,gun_pitch_speed:11,min_gun_elevation_deg:-8,max_gun_elevation_deg:18,reload_time:4.4,damage:165,shell_speed:70,shell_gravity:5.5,max_range:82,view_range:72,collision_height:1.5,visual:{length:5.1,width:3,height:1.5,turret:1.35,barrel:2.6}},
  {id:"ARC-L1",name:"Swift L1",class:"LIGHT",placeholder:true,max_hp:850,max_speed:56,reverse_speed:23,acceleration:19,braking_acceleration:28,coast_deceleration:1.2,rotation_speed:48,turret_rotation_speed:40,gun_pitch_speed:14,min_gun_elevation_deg:-8,max_gun_elevation_deg:18,reload_time:3.4,damage:115,shell_speed:78,shell_gravity:5.5,max_range:75,view_range:78,collision_height:1.35,visual:{length:4.3,width:2.6,height:1.35,turret:1.15,barrel:2.2}},
  {id:"ARC-S1",name:"Bastion S1",class:"SUPPORT",placeholder:true,max_hp:980,max_speed:36,reverse_speed:15,acceleration:11,braking_acceleration:17,coast_deceleration:1.0,rotation_speed:30,turret_rotation_speed:34,gun_pitch_speed:12,min_gun_elevation_deg:-8,max_gun_elevation_deg:18,reload_time:3.8,damage:135,shell_speed:74,shell_gravity:5.5,max_range:88,view_range:82,collision_height:1.45,visual:{length:5,width:2.9,height:1.45,turret:1.25,barrel:2.4}}
];
const DEFAULT_LINEUP = ["ARC-H1","ARC-H1","ARC-M1","ARC-M1","ARC-M1","ARC-L1","ARC-S1"];

function clamp(value,min,max){return Math.max(min,Math.min(max,value));}
function wrapAngle(a){while(a>Math.PI)a-=Math.PI*2;while(a< -Math.PI)a+=Math.PI*2;return a;}
function angleTo(dx,dz){return Math.atan2(dx,dz);}
function distance2D(a,b){return Math.hypot(a.x-b.x,a.z-b.z);}
function clone(value){return JSON.parse(JSON.stringify(value));}
function seeded(seed){let s=(seed>>>0)||1;return ()=>{s+=0x6D2B79F5;let t=s;t=Math.imul(t^(t>>>15),t|1);t^=t+Math.imul(t^(t>>>7),t|61);return ((t^(t>>>14))>>>0)/4294967296;};}
function safeNumber(n,fallback=0){return Number.isFinite(Number(n))?Number(n):fallback;}
function groundHeightAt(map,x,z){
  const h=map.heightmap;
  if(!h?.values||!h?.x_coordinates||!h?.z_coordinates)return 0;
  const locate=(coords,value)=>{
    const last=coords.length-1;
    if(last<1)return [0,0];
    if(value<=coords[0])return [0,0];
    if(value>=coords[last])return [last-1,1];
    let lo=0,hi=last;
    while(hi-lo>1){const mid=(lo+hi)>>1;if(coords[mid]<=value)lo=mid;else hi=mid;}
    return [lo,(value-coords[lo])/(coords[lo+1]-coords[lo])];
  };
  const [ix,tx]=locate(h.x_coordinates,x),[iz,tz]=locate(h.z_coordinates,z);
  const width=h.width;
  const at=(a,b)=>h.values[a*width+b];
  const h00=at(ix,iz),h10=at(ix+1,iz),h01=at(ix,iz+1),h11=at(ix+1,iz+1);
  const h0=h00+(h10-h00)*tx,h1=h01+(h11-h01)*tx;
  return h0+(h1-h0)*tz;
}

export function normaliseMap(input={}){
  const map={...clone(DEFAULT_MAP),...clone(input)};
  map.width=Math.max(30,safeNumber(map.width,120));
  map.depth=Math.max(30,safeNumber(map.depth,120));
  map.time_limit=Math.max(30,safeNumber(map.time_limit,300));
  map.capture_seconds=Math.max(1,safeNumber(map.capture_seconds,8));
  map.score_rate=Math.max(0,safeNumber(map.score_rate,1));
  map.obstacles=Array.isArray(map.obstacles)?map.obstacles:[];
  map.colliders=Array.isArray(map.colliders)?map.colliders.map((collider,index)=>{
    const polygon=Array.isArray(collider.polygon)?collider.polygon
      .filter(p=>Array.isArray(p)&&p.length>=2&&Number.isFinite(Number(p[0]))&&Number.isFinite(Number(p[1])))
      .map(p=>({x:Number(p[0]),z:Number(p[1])})):[];
    return {...collider,id:String(collider.id||`collider_${index}`),polygon,
      min_y:safeNumber(collider.min_y,-Infinity),max_y:safeNumber(collider.max_y,Infinity),
      blocks_movement:collider.blocks_movement!==false,
      blocks_projectiles:collider.blocks_projectiles!==false,
      blocks_sight:collider.blocks_sight!==false};
  }).filter(c=>c.polygon.length>=3):[];
  map.physics={collision_substep:0.55,max_slope_deg:58,max_step_height:2.0,tank_collision_margin:0.12,navigation_cell_size:3,navigation_clearance_extra:1.5,...(map.physics||{})};
  map.bases=Array.isArray(map.bases)?map.bases:[];
  map.playable_polygon=Array.isArray(map.playable_polygon)
    ? map.playable_polygon.filter(p=>p&&Number.isFinite(Number(p.x))&&Number.isFinite(Number(p.z))).map(p=>({x:Number(p.x),z:Number(p.z)}))
    : null;
  if(!map.playable_polygon||map.playable_polygon.length<3) map.playable_polygon=null;
  const hm=map.heightmap;
  map.heightmap=hm&&Array.isArray(hm.values)&&Array.isArray(hm.x_coordinates)&&Array.isArray(hm.z_coordinates)
    &&hm.width===hm.x_coordinates.length&&hm.height===hm.z_coordinates.length
    &&hm.values.length===hm.width*hm.height?hm:null;
  map.spawns=map.spawns&&typeof map.spawns==="object"?map.spawns:clone(DEFAULT_MAP.spawns);
  for(const team of [0,1]){
    const spawns=map.spawns[team]||map.spawns[String(team)];
    if(!Array.isArray(spawns)||spawns.length<7) map.spawns[team]=clone(DEFAULT_MAP.spawns[team]);
  }
  prepareStaticGeometry(map);
  return map;
}

function polygonBounds(polygon){
  const xs=polygon.map(p=>p.x),zs=polygon.map(p=>p.z);
  return {min_x:Math.min(...xs),max_x:Math.max(...xs),min_z:Math.min(...zs),max_z:Math.max(...zs)};
}
function prepareStaticGeometry(map){
  const entries=[];
  for(const collider of map.colliders){
    if(collider.polygon.length<3)continue;
    entries.push({...collider,...polygonBounds(collider.polygon)});
  }
  for(const obstacle of map.obstacles){
    const polygon=colliderPolygon(obstacle);
    const baseY=groundHeightAt(map,safeNumber(obstacle.x),safeNumber(obstacle.z));
    entries.push({
      id:String(obstacle.id||`obstacle_${entries.length}`),category:obstacle.category||"obstacle",polygon,
      ...polygonBounds(polygon),min_y:Number.isFinite(obstacle.min_y)?obstacle.min_y:baseY,
      max_y:Number.isFinite(obstacle.max_y)?obstacle.max_y:baseY+safeNumber(obstacle.height,4),
      blocks_movement:obstacle.blocks_movement!==false,
      blocks_projectiles:obstacle.blocks_projectiles!==false,
      blocks_sight:obstacle.blocks_sight!==false
    });
  }
  const cellSize=24,buckets=new Map();
  for(let i=0;i<entries.length;i++){
    const item=entries[i];
    const c0=Math.floor(item.min_x/cellSize),c1=Math.floor(item.max_x/cellSize);
    const r0=Math.floor(item.min_z/cellSize),r1=Math.floor(item.max_z/cellSize);
    for(let row=r0;row<=r1;row++)for(let col=c0;col<=c1;col++){
      const key=`${col},${row}`;let bucket=buckets.get(key);if(!bucket){bucket=[];buckets.set(key,bucket);}bucket.push(i);
    }
  }
  map.static_geometry=entries;
  map.static_spatial_index={cell_size:cellSize,buckets,entries};
}
function queryStaticGeometry(map,minX,minZ,maxX,maxZ){
  const index=map.static_spatial_index;
  if(!index)return map.static_geometry||[];
  const c0=Math.floor(minX/index.cell_size),c1=Math.floor(maxX/index.cell_size);
  const r0=Math.floor(minZ/index.cell_size),r1=Math.floor(maxZ/index.cell_size);
  const found=new Set();
  for(let row=r0;row<=r1;row++)for(let col=c0;col<=c1;col++){
    const bucket=index.buckets.get(`${col},${row}`);if(bucket)for(const item of bucket)found.add(item);
  }
  return [...found].map(i=>index.entries?.[i]).filter(Boolean);
}

export function normaliseCatalog(input = {}) {
  const hasCustomCatalog = Array.isArray(input.catalog) && input.catalog.length > 0;
  const rows = hasCustomCatalog ? input.catalog : DEFAULT_CATALOG;
  const byId = new Map(rows.filter(v => v && v.id).map(v => [v.id, v]));
  const requestedLineup = Array.isArray(input.lineup) && input.lineup.length
    ? input.lineup
    : rows.map(v => v?.id).filter(Boolean);
  const lineup = requestedLineup.length ? requestedLineup : DEFAULT_LINEUP;
  const result = [];

  for (let i = 0; i < 7; i++) {
    const fallback = DEFAULT_CATALOG[i % DEFAULT_CATALOG.length];
    const source = byId.get(lineup[i % lineup.length]) || rows[i % rows.length] || fallback;
    const template = { ...clone(fallback), ...clone(source) };
    template.id = String(template.id || fallback.id);
    template.name = String(template.name || fallback.name);
    template.class = String(template.class || fallback.class);
    template.placeholder = source.placeholder === undefined ? Boolean(fallback.placeholder) : Boolean(source.placeholder);
    template.visual = { ...clone(fallback.visual), ...(source.visual || {}) };
    for (const key of [
      "max_hp", "max_speed", "reverse_speed", "acceleration", "braking_acceleration",
      "coast_deceleration", "rotation_speed", "turret_rotation_speed", "gun_pitch_speed",
      "min_gun_elevation_deg", "max_gun_elevation_deg", "reload_time", "damage",
      "shell_speed", "shell_gravity", "max_range", "view_range", "collision_height"
    ]) {
      const fallbackValue=fallback[key]??0;
      template[key] = safeNumber(source[key], fallbackValue);
    }
    template.max_hp=Math.max(1,template.max_hp);
    template.max_speed=Math.max(0,template.max_speed);
    template.reverse_speed=Math.max(0,template.reverse_speed);
    template.acceleration=Math.max(0.1,template.acceleration);
    template.braking_acceleration=Math.max(0.1,template.braking_acceleration||template.acceleration*1.6);
    template.coast_deceleration=Math.max(0,template.coast_deceleration);
    template.rotation_speed=Math.max(0,template.rotation_speed);
    template.turret_rotation_speed=Math.max(0,template.turret_rotation_speed);
    template.gun_pitch_speed=Math.max(0,template.gun_pitch_speed);
    template.reload_time=Math.max(0.1,template.reload_time);
    template.shell_speed=Math.max(1,template.shell_speed);
    template.shell_gravity=Math.max(0,template.shell_gravity);
    template.view_range=Math.max(1,template.view_range);
    template.collision_height=Math.max(0.5,template.collision_height||template.visual.height);
    result.push(template);
  }
  return result;
}

function pushEvent(state,type,data={}){
  const event={seq:state.events.length+1,time:Number(state.time.toFixed(3)),tick:state.tick,type,...data};
  state.events.push(event);
  state.eventsSinceStep.push(event);
  return event;
}

function makeVehicle(id,team,index,template,spawn){
  const s=spawn||{x:team===0?-46:46,z:-36+index*12,yaw:team===0?Math.PI/2:-Math.PI/2};
  return {
    id,entity_id:id,team,index,template_id:template.id,name:`${template.name} · ${String(index+1).padStart(2,"0")}`,
    class:template.class,placeholder:Boolean(template.placeholder),stats:clone(template),
    x:safeNumber(s.x),y:safeNumber(s.y,0),z:safeNumber(s.z),yaw:safeNumber(s.yaw),pitch:0,roll:0,
    turret_yaw:0,gun_pitch:0,speed:0,hp:template.max_hp,max_hp:template.max_hp,reload:0,alive:true,
    damage_dealt:0,damage_received:0,shots:0,hits:0,kills:0,deaths:0,visible:true,
    collision_cooldown:0,last_collision_id:null,last_collision_kind:null,last_collision_tick:-1e9,collision_recovery:null,navigation_cache:null,navigation_retry_tick:0,
    last_action:{throttle:0,turn:0,turret:0,gun_elevation:0,fire:false},
    reward_stats:{damage_dealt:0,damage_received:0,kills:0,deaths:0}
  };
}

export function createBattle({seed=Date.now(),map=DEFAULT_MAP,vehicleConfig={}}={}){
  const rng=seeded(seed);
  const arena=normaliseMap(map);
  const templates=normaliseCatalog(vehicleConfig);
  const navSignature=`cell:${arena.physics.navigation_cell_size};clear:${arena.physics.navigation_clearance_extra};`+templates.map(v=>`${v.visual?.length||5}x${v.visual?.width||3}x${v.collision_height||v.visual?.height||1.5}`).join("|");
  let cacheForMap=map&&typeof map==="object"?NAVIGATION_CACHE.get(map):null;
  if(!cacheForMap&&map&&typeof map==="object"){cacheForMap=new Map();NAVIGATION_CACHE.set(map,cacheForMap);}
  let navigation=cacheForMap?.get(navSignature)||null;
  if(!navigation){navigation=buildNavigationGrid(arena,arena.physics.navigation_cell_size,templates);cacheForMap?.set(navSignature,navigation);}
  arena.navigation=navigation;
  const vehicles=[];
  for(let team=0;team<2;team++){
    for(let i=0;i<7;i++){
      const template=templates[i];
      const vehicle=makeVehicle(`${team===0?"A":"B"}${i+1}`,team,i,template,arena.spawns[team][i]);
      const safeSpawn=resolveSpawnPosition(arena,vehicles,vehicle,arena.spawns[team][i]);
      vehicle.x=safeSpawn.x;vehicle.z=safeSpawn.z;
      updateTerrainPose(arena,vehicle);
      vehicles.push(vehicle);
    }
  }
  const bases=arena.bases.map(b=>({id:String(b.id),x:safeNumber(b.x),z:safeNumber(b.z),radius:safeNumber(b.radius,10),owner:null,capturing_team:null,progress:0,progress_team:null,score_clock:0}));
  const state={
    match_id:`match-${Math.floor(rng()*1e9).toString(36)}-${Date.now().toString(36)}`,
    seed,random:rng,map:arena,vehicles,projectiles:[],bases,scores:[0,0],time:0,tick:0,
    time_limit:arena.time_limit,ended:false,winner:null,finish_reason:null,paused:false,
    events:[],eventsSinceStep:[],telemetryHeader:{schema:TELEMETRY_SCHEMA,match_id:null,created_at:new Date().toISOString(),sim_hz:SIM_HZ,map_id:arena.id,map_name:arena.name,map_width:arena.width,map_depth:arena.depth,coordinate_system:arena.coordinate_system||{ground_axes:"X/Z",up_axis:"Y"},playable_polygon:arena.playable_polygon,collision_geometry_ref:`${arena.id}:collision-v1`,collider_count:arena.colliders.length,seed},
    telemetryMovementTick:0,observationCache:new Map(),max_projectiles:400,
    navigation_stats:{searches:0,failures:0,partial_routes:0,visited_nodes:0}
  };
  state.telemetryHeader.match_id=state.match_id;
  pushEvent(state,"battle_start",{map_id:arena.id,teams:[0,1],roster:vehicles.map(v=>({entity_id:v.id,team:v.team,tank_id:v.template_id,class:v.class,placeholder:v.placeholder}))});
  for(const v of vehicles){
    pushEvent(state,"spawn",{entity_id:v.id,team:v.team,x:v.x,y:v.y,z:v.z,yaw:v.yaw,hp:v.hp,max_hp:v.max_hp});
  }
  for(const base of bases) pushEvent(state,"base_state",{base:base.id,x:base.x,z:base.z,owner_team:null,progress:0});
  return state;
}

function nearestEnemy(state,vehicle){
  let best=null,bestDist=Infinity;
  for(const other of state.vehicles){
    if(!other.alive||other.team===vehicle.team)continue;
    const d=distance2D(vehicle,other);
    if(d>vehicle.stats.view_range||!canSeeTarget(state,vehicle,other,vehicle.stats.view_range))continue;
    if(d<bestDist){best=other;bestDist=d;}
  }
  return best?{vehicle:best,distance:bestDist}:null;
}
function solveBallisticPitch(shooter,target,distance){
  const speed=shooter.stats.shell_speed,gravity=shooter.stats.shell_gravity;
  const originY=shooter.y+(shooter.stats.visual.height||1.5)*0.78;
  const targetY=target.y+(target.stats.collision_height||1.5)*0.55;
  const dy=targetY-originY;
  if(gravity<1e-5||distance<1e-4)return Math.atan2(dy,Math.max(distance,1e-4));
  const a=gravity*distance*distance/(2*speed*speed);
  const discriminant=distance*distance-4*a*(a+dy);
  if(discriminant<0)return Math.atan2(dy,distance);
  const tanTheta=(distance-Math.sqrt(discriminant))/(2*a);
  return Math.atan(tanTheta);
}
function botAction(state,v){
  const found=nearestEnemy(state,v);
  // Recover from a static/dynamic contact by translating along the current
  // hull axis first. Rotating a tracked hull while its corner touches a rock
  // can itself be rejected by SAT, leaving a bot permanently stuck.
  if(v.collision_recovery){
    const recovery=v.collision_recovery;
    if(distance2D(v,recovery.origin)>1.8){
      v.collision_recovery=null;
      v.navigation_cache=null;
    }else if(state.tick<=recovery.until_tick){
      return {throttle:recovery.throttle,turn:0,turret:0,gun_elevation:0,brake:0,fire:false};
    }else if(recovery.attempt<2){
      recovery.attempt++;
      recovery.throttle=-recovery.throttle;
      recovery.until_tick=state.tick+24;
      return {throttle:recovery.throttle,turn:0,turret:0,gun_elevation:0,brake:0,fire:false};
    }else{
      v.collision_recovery=null;
      v.navigation_cache=null;
    }
  }
  let objective=null,objectiveCost=Infinity;
  // Assign each team its near-side objective plus a shared central objective.
  // This prevents the baseline bots from abandoning their own flank and
  // creates a predictable contest over the middle control point.
  const configuredIds=state.map.team_objectives?.[String(v.team)]
    ||state.map.team_objectives?.[v.team];
  const allowedIds=Array.isArray(configuredIds)&&configuredIds.length
    ?configuredIds.map(String):state.bases.map(base=>base.id);
  const preferredId=allowedIds.length?allowedIds[v.index%allowedIds.length]:null;
  for(const base of state.bases){
    if(base.owner===v.team||!allowedIds.includes(base.id))continue;
    const distance=distance2D(v,base);
    const alliedPressure=state.vehicles.filter(other=>other.alive&&other.team===v.team&&other.id!==v.id&&distance2D(other,base)<base.radius*2.2).length;
    const preferencePenalty=base.id===preferredId?0:28;
    const enemyPressure=state.vehicles.filter(other=>other.alive&&other.team!==v.team&&distance2D(other,base)<base.radius*2.2).length;
    const cost=distance+alliedPressure*14-enemyPressure*9+preferencePenalty+(base.progress_team===v.team?-12:0);
    if(cost<objectiveCost){objective=base;objectiveCost=cost;}
  }
  const engageEnemy=found&&found.distance<Math.min(42,v.stats.max_range);
  const target=engageEnemy?found.vehicle:(objective||found?.vehicle);
  if(!target)return {throttle:0,turn:0,turret:0,gun_elevation:0,fire:false};
  const targetIsBase=!engageEnemy&&Boolean(objective);
  const routePoint=navigationWaypoint(state,v,target)||target;
  const absolute=angleTo(routePoint.x-v.x,routePoint.z-v.z);
  const hullError=wrapAngle(absolute-v.yaw);
  const aimTarget=found?.vehicle||null;
  const turretAbsolute=aimTarget?angleTo(aimTarget.x-v.x,aimTarget.z-v.z):absolute;
  const turretError=wrapAngle(turretAbsolute-(v.yaw+v.turret_yaw));
  const desiredPitch=aimTarget?solveBallisticPitch(v,aimTarget,found.distance):0;
  const pitchError=desiredPitch-v.gun_pitch;
  let throttle;
  const navCache=v.navigation_cache;
  const atPartialEndpoint=Boolean(navCache?.partial&&navCache.path.length
    &&navCache.index===navCache.path.length-1
    &&distance2D(v,navCache.path[navCache.index])<state.map.navigation.cellSize*0.85);
  if(targetIsBase){
    const distance=distance2D(v,objective);
    throttle=distance>Math.max(4,objective.radius*0.55)?1:0;
  }else{
    // Keep a firing distance instead of pushing the entire team into one spot.
    throttle=found.distance>29?1:(found.distance<12?-0.3:0);
  }
  if(atPartialEndpoint)throttle=0;
  // Short-range ally separation reduces deadlocks in narrow passages.
  let repelX=0,repelZ=0;
  for(const ally of state.vehicles){
    if(!ally.alive||ally.team!==v.team||ally.id===v.id)continue;
    const dx=v.x-ally.x,dz=v.z-ally.z,d=Math.hypot(dx,dz);
    if(d>0.05&&d<8){const force=((8-d)/8)**2;repelX+=(dx/d)*force;repelZ+=(dz/d)*force;}
  }
  let steeringError=hullError;
  if(Math.hypot(repelX,repelZ)>0.08){
    const desired=angleTo(routePoint.x-v.x,routePoint.z-v.z);
    const mixX=Math.sin(desired)+repelX*1.35,mixZ=Math.cos(desired)+repelZ*1.35;
    steeringError=wrapAngle(angleTo(mixX,mixZ)-v.yaw);
  }
  // Turn in place for large heading errors and slow down before waypoint corners.
  // A tank's hull cannot follow a sharp A* corner instantaneously.
  const headingError=Math.abs(steeringError);
  if(headingError>0.72)throttle=0;
  else if(headingError>0.38)throttle*=0.2;
  else if(headingError>0.2)throttle*=0.55;
  const turn=clamp(steeringError*1.7+(state.random()-0.5)*0.025,-1,1);
  const turret=clamp(turretError*2.8+(state.random()-0.5)*0.012,-1,1);
  const gun_elevation=clamp(pitchError*2.8,-1,1);
  const fire=Boolean(found&&found.distance<v.stats.max_range&&Math.abs(turretError)<0.10&&Math.abs(pitchError)<0.08&&v.reload<=0);
  return {throttle,turn,turret,gun_elevation,fire};
}
function tankFootprint(x,z,yaw,stats,margin=0){
  const length=(stats.visual?.length||5)/2+margin;
  const width=(stats.visual?.width||3)/2+margin;
  const fx=Math.sin(yaw),fz=Math.cos(yaw),rx=Math.cos(yaw),rz=-Math.sin(yaw);
  return [
    {x:x+fx*length+rx*width,z:z+fz*length+rz*width},
    {x:x+fx*length-rx*width,z:z+fz*length-rz*width},
    {x:x-fx*length-rx*width,z:z-fz*length-rz*width},
    {x:x-fx*length+rx*width,z:z-fz*length+rz*width}
  ];
}
function rectanglePolygon(x,z,width,depth){
  const hw=Math.max(0.1,width)/2,hd=Math.max(0.1,depth)/2;
  return [{x:x-hw,z:z-hd},{x:x+hw,z:z-hd},{x:x+hw,z:z+hd},{x:x-hw,z:z+hd}];
}
function projectPolygon(poly,axis){
  let min=Infinity,max=-Infinity;
  for(const p of poly){const value=p.x*axis.x+p.z*axis.z;min=Math.min(min,value);max=Math.max(max,value);}
  return {min,max};
}
function polygonsIntersect(a,b){
  for(const poly of [a,b]){
    for(let i=0;i<poly.length;i++){
      const p=poly[i],q=poly[(i+1)%poly.length];
      const edge={x:q.x-p.x,z:q.z-p.z};
      const axis={x:-edge.z,z:edge.x};
      const pa=projectPolygon(a,axis),pb=projectPolygon(b,axis);
      if(pa.max<pb.min||pb.max<pa.min)return false;
    }
  }
  return true;
}
function pointInsidePolygon(x,z,polygon){
  let inside=false;
  for(let i=0,j=polygon.length-1;i<polygon.length;j=i++){
    const a=polygon[i],b=polygon[j];
    const crosses=(a.z>z)!==(b.z>z);
    if(crosses&&x<(b.x-a.x)*(z-a.z)/(b.z-a.z)+a.x)inside=!inside;
  }
  return inside;
}
function distanceToSegment(x,z,a,b){
  const dx=b.x-a.x,dz=b.z-a.z,len2=dx*dx+dz*dz;
  if(len2<1e-9)return Math.hypot(x-a.x,z-a.z);
  const t=clamp(((x-a.x)*dx+(z-a.z)*dz)/len2,0,1);
  return Math.hypot(x-(a.x+t*dx),z-(a.z+t*dz));
}
function insidePlayableArea(x,z,polygon,margin=2.5){
  if(!pointInsidePolygon(x,z,polygon))return false;
  for(let i=0;i<polygon.length;i++)if(distanceToSegment(x,z,polygon[i],polygon[(i+1)%polygon.length])<margin)return false;
  return true;
}
function colliderPolygon(collider){
  if(Array.isArray(collider.polygon)&&collider.polygon.length>=3)return collider.polygon;
  return rectanglePolygon(safeNumber(collider.x),safeNumber(collider.z),safeNumber(collider.width,4),safeNumber(collider.depth,4));
}
function colliderVerticalOverlap(collider,groundY,tankHeight){
  if(Number.isFinite(collider.max_y)&&collider.max_y<groundY+0.15)return false;
  if(Number.isFinite(collider.min_y)&&collider.min_y>groundY+tankHeight)return false;
  return true;
}
function getCollision(state,v,x,z,yaw,ignoreTanks=false){
  const margin=state.map.physics.tank_collision_margin;
  const footprint=tankFootprint(x,z,yaw,v.stats,margin);
  // Use the rotated hull corners against PLAYZONE rather than a circular
  // half-diagonal margin. The latter rejected valid poses near the boundary
  // when the long hull axis was parallel to the edge.
  if(state.map.playable_polygon&&footprint.some(point=>!pointInsidePolygon(point.x,point.z,state.map.playable_polygon)))
    return {blocked:true,kind:"playzone",id:"playzone"};
  const groundY=groundHeightAt(state.map,x,z),height=v.stats.collision_height||v.stats.visual?.height||1.5;
  const minX=Math.min(...footprint.map(p=>p.x)),maxX=Math.max(...footprint.map(p=>p.x));
  const minZ=Math.min(...footprint.map(p=>p.z)),maxZ=Math.max(...footprint.map(p=>p.z));
  for(const collider of queryStaticGeometry(state.map,minX,minZ,maxX,maxZ)){
    if(!collider.blocks_movement||!colliderVerticalOverlap(collider,groundY,height))continue;
    if(maxX<collider.min_x||minX>collider.max_x||maxZ<collider.min_z||minZ>collider.max_z)continue;
    if(polygonsIntersect(footprint,collider.polygon))return {blocked:true,kind:collider.category||"static",id:collider.id};
  }
  if(!ignoreTanks){
    for(const other of state.vehicles){
      if(other===v||!other.alive)continue;
      const otherPoly=tankFootprint(other.x,other.z,other.yaw,other.stats,margin*0.25);
      if(polygonsIntersect(footprint,otherPoly))return {blocked:true,kind:"vehicle",id:other.id};
    }
  }
  return {blocked:false};
}
function pointPolygonDistance(x,z,polygon){
  if(pointInsidePolygon(x,z,polygon))return 0;
  let best=Infinity;
  for(let i=0;i<polygon.length;i++)best=Math.min(best,distanceToSegment(x,z,polygon[i],polygon[(i+1)%polygon.length]));
  return best;
}
function buildNavigationGrid(map,cellSize=3,templates=DEFAULT_CATALOG){
  if(!map.playable_polygon||map.playable_polygon.length<3)return null;
  const minX=Math.min(...map.playable_polygon.map(p=>p.x)),maxX=Math.max(...map.playable_polygon.map(p=>p.x));
  const minZ=Math.min(...map.playable_polygon.map(p=>p.z)),maxZ=Math.max(...map.playable_polygon.map(p=>p.z));
  const cols=Math.ceil((maxX-minX)/cellSize),rows=Math.ceil((maxZ-minZ)/cellSize);
  const grid={originX:minX,originZ:minZ,cellSize,cols,rows,blocked:new Uint8Array(cols*rows)};
  const tankRadius=Math.max(...templates.map(v=>Math.hypot((v.visual?.length||5)/2,(v.visual?.width||3)/2)))+map.physics.tank_collision_margin;
  const cellHalf=cellSize/2;
  const sampleCoverage=cellSize*Math.SQRT2/4;
  const navigationClearance=tankRadius+sampleCoverage+Math.max(0,safeNumber(map.physics.navigation_clearance_extra,1.5));
  const cellOffsets=[
    [0,0],[-cellHalf,-cellHalf],[0,-cellHalf],[cellHalf,-cellHalf],
    [-cellHalf,0],[cellHalf,0],[-cellHalf,cellHalf],[0,cellHalf],[cellHalf,cellHalf]
  ];
  for(let row=0;row<rows;row++)for(let col=0;col<cols;col++){
    const x=minX+(col+0.5)*cellSize,z=minZ+(row+0.5)*cellSize;
    if(!insidePlayableArea(x,z,map.playable_polygon,navigationClearance))grid.blocked[row*cols+col]=1;
  }
  const polygons=map.static_geometry.filter(c=>c.blocks_movement);
  const navigationTankHeight=Math.max(...templates.map(v=>v.collision_height||v.visual?.height||1.5));
  for(const collider of polygons){
    const polygon=collider.polygon;
    const broadClearance=navigationClearance+sampleCoverage;
    const c0=clamp(Math.floor((collider.min_x-broadClearance-minX)/cellSize),0,cols-1);
    const c1=clamp(Math.floor((collider.max_x+broadClearance-minX)/cellSize),0,cols-1);
    const r0=clamp(Math.floor((collider.min_z-broadClearance-minZ)/cellSize),0,rows-1);
    const r1=clamp(Math.floor((collider.max_z+broadClearance-minZ)/cellSize),0,rows-1);
    for(let row=r0;row<=r1;row++)for(let col=c0;col<=c1;col++){
      const x=minX+(col+0.5)*cellSize,z=minZ+(row+0.5)*cellSize;
      // A grid cell represents a 6 m square, not a point. Sample its centre,
      // edge midpoints and corners so the planner does not choose a route
      // whose centre is below a ledge but whose actual tank position rises
      // into a rock/building collider between cell centres.
      let blocked=false;
      for(const [ox,oz] of cellOffsets){
        const sx=x+ox,sz=z+oz;
        if(pointPolygonDistance(sx,sz,polygon)>navigationClearance)continue;
        const groundY=groundHeightAt(map,sx,sz);
        if(colliderVerticalOverlap(collider,groundY,navigationTankHeight)){blocked=true;break;}
      }
      if(blocked)grid.blocked[row*cols+col]=1;
    }
  }
  annotateNavigationComponents(grid,map);
  return grid;
}
function gridIndex(grid,col,row){return row*grid.cols+col;}
function worldToGrid(grid,x,z){
  return {col:clamp(Math.floor((x-grid.originX)/grid.cellSize),0,grid.cols-1),row:clamp(Math.floor((z-grid.originZ)/grid.cellSize),0,grid.rows-1)};
}
function gridToWorld(grid,index){
  const row=Math.floor(index/grid.cols),col=index-row*grid.cols;
  return {x:grid.originX+(col+0.5)*grid.cellSize,z:grid.originZ+(row+0.5)*grid.cellSize};
}
function nearestWalkableCell(grid,x,z,maxRadius=12){
  const start=worldToGrid(grid,x,z);
  if(!grid.blocked[gridIndex(grid,start.col,start.row)])return gridIndex(grid,start.col,start.row);
  for(let radius=1;radius<=maxRadius;radius++){
    let best=null,bestDist=Infinity;
    for(let dr=-radius;dr<=radius;dr++)for(let dc=-radius;dc<=radius;dc++){
      if(Math.max(Math.abs(dc),Math.abs(dr))!==radius)continue;
      const col=start.col+dc,row=start.row+dr;
      if(col<0||row<0||col>=grid.cols||row>=grid.rows)continue;
      const idx=gridIndex(grid,col,row);
      if(grid.blocked[idx])continue;
      const p=gridToWorld(grid,idx),d=(p.x-x)**2+(p.z-z)**2;
      if(d<bestDist){bestDist=d;best=idx;}
    }
    if(best!==null)return best;
  }
  return null;
}
function annotateNavigationComponents(grid,map){
  const total=grid.cols*grid.rows;
  const componentId=new Int32Array(total);componentId.fill(-1);
  const queue=new Int32Array(total),sizes=[];
  const directions=[[-1,0],[1,0],[0,-1],[0,1],[-1,-1],[1,-1],[-1,1],[1,1]];
  let component=0;
  for(let start=0;start<total;start++){
    if(grid.blocked[start]||componentId[start]!==-1)continue;
    let head=0,tail=0;queue[tail++]=start;componentId[start]=component;
    while(head<tail){
      const current=queue[head++],row=Math.floor(current/grid.cols),col=current-row*grid.cols;
      for(const [dc,dr] of directions){
        const nc=col+dc,nr=row+dr;
        if(nc<0||nr<0||nc>=grid.cols||nr>=grid.rows)continue;
        const next=gridIndex(grid,nc,nr);
        if(grid.blocked[next]||componentId[next]!==-1)continue;
        if(dc&&dr&&(grid.blocked[gridIndex(grid,col+dc,row)]||grid.blocked[gridIndex(grid,col,row+dr)]))continue;
        componentId[next]=component;queue[tail++]=next;
      }
    }
    sizes.push(tail);component++;
  }
  const objectiveComponents=new Set();
  for(const base of map.bases||[]){
    const goal=nearestWalkableCell(grid,safeNumber(base.x),safeNumber(base.z),16);
    if(goal!==null&&componentId[goal]>=0)objectiveComponents.add(componentId[goal]);
  }
  grid.componentId=componentId;
  grid.componentSizes=sizes;
  grid.objectiveComponents=[...objectiveComponents];
}
class MinHeap{
  constructor(){this.items=[];}
  push(item){const a=this.items;a.push(item);let i=a.length-1;while(i>0){const p=(i-1)>>1;if(a[p].priority<=item.priority)break;a[i]=a[p];i=p;}a[i]=item;}
  pop(){const a=this.items;if(!a.length)return null;const top=a[0],last=a.pop();if(a.length){let i=0;while(true){let l=i*2+1,r=l+1,b=i;if(l<a.length&&a[l].priority<a[b].priority)b=l;if(r<a.length&&a[r].priority<a[b].priority)b=r;if(b===i)break;a[i]=a[b];i=b;}a[i]=last;}return top;}
  get length(){return this.items.length;}
}
export function reconstructGridPath(grid,parent,startIndex,endIndex){
  const path=[];let cursor=endIndex;
  while(cursor!==-1&&cursor!==startIndex){path.push(gridToWorld(grid,cursor));cursor=parent[cursor];}
  path.reverse();
  return path.length?path:[gridToWorld(grid,startIndex)];
}
function gridSegmentClear(grid,a,b){
  const distance=distance2D(a,b);
  const samples=Math.max(2,Math.ceil(distance/(grid.cellSize*0.35)));
  for(let i=1;i<samples;i++){
    const t=i/samples,x=a.x+(b.x-a.x)*t,z=a.z+(b.z-a.z)*t;
    const cell=worldToGrid(grid,x,z);
    if(grid.blocked[gridIndex(grid,cell.col,cell.row)])return false;
  }
  return true;
}
function smoothGridPath(grid,path){
  if(path.length<3)return path;
  const smoothed=[];let anchor=0;
  while(anchor<path.length){
    let furthest=anchor;
    const limit=Math.min(path.length-1,anchor+10);
    for(let candidate=anchor+1;candidate<=limit;candidate++){
      if(gridSegmentClear(grid,path[anchor],path[candidate]))furthest=candidate;
      else break;
    }
    smoothed.push(path[furthest]);
    if(furthest===path.length-1)break;
    anchor=furthest;
  }
  smoothed.reachedGoal=Boolean(path.reachedGoal);
  return smoothed;
}
function findGridPath(grid,startIndex,goalIndex,stats=null){
  if(!grid||startIndex===null||goalIndex===null)return null;
  if(startIndex===goalIndex){const path=[gridToWorld(grid,goalIndex)];path.reachedGoal=true;return path;}
  const total=grid.cols*grid.rows,gScore=new Float32Array(total);gScore.fill(Infinity);
  const parent=new Int32Array(total);parent.fill(-1);
  const closed=new Uint8Array(total),open=new MinHeap();
  const goalCol=goalIndex%grid.cols,goalRow=Math.floor(goalIndex/grid.cols);
  const heuristic=index=>{const row=Math.floor(index/grid.cols),col=index-row*grid.cols;const dx=Math.abs(col-goalCol),dz=Math.abs(row-goalRow);return (Math.max(dx,dz)+(Math.SQRT2-1)*Math.min(dx,dz))*grid.cellSize;};
  gScore[startIndex]=0;open.push({index:startIndex,priority:heuristic(startIndex)});
  const moves=[[-1,0,1],[1,0,1],[0,-1,1],[0,1,1],[-1,-1,Math.SQRT2],[1,-1,Math.SQRT2],[-1,1,Math.SQRT2],[1,1,Math.SQRT2]];
  let visited=0,closest=startIndex,closestH=heuristic(startIndex);
  while(open.length&&visited<total){
    const current=open.pop().index;if(closed[current])continue;closed[current]=1;visited++;
    if(stats)stats.visited_nodes++;
    const h=heuristic(current);
    if(h<closestH){closest=current;closestH=h;}
    if(current===goalIndex){
      const path=reconstructGridPath(grid,parent,startIndex,goalIndex);
      path.reachedGoal=true;return path;
    }
    const row=Math.floor(current/grid.cols),col=current-row*grid.cols;
    for(const [dc,dr,cost] of moves){
      const nc=col+dc,nr=row+dr;if(nc<0||nr<0||nc>=grid.cols||nr>=grid.rows)continue;
      const next=gridIndex(grid,nc,nr);if(grid.blocked[next]||closed[next])continue;
      if(dc!==0&&dr!==0&&(grid.blocked[gridIndex(grid,col+dc,row)]||grid.blocked[gridIndex(grid,col,row+dr)]))continue;
      const tentative=gScore[current]+cost*grid.cellSize;
      if(tentative<gScore[next]){parent[next]=current;gScore[next]=tentative;open.push({index:next,priority:tentative+heuristic(next)});}
    }
  }
  // If a wall, cliff or disconnected island separates the target, return a
  // route to the closest reachable cell instead of steering blindly at it.
  const path=reconstructGridPath(grid,parent,startIndex,closest);
  path.reachedGoal=false;return path;
}
export function inspectNavigationPath(state, from, to) {
  const grid = state.map.navigation;
  if (!grid) return { reachable: false, reason: "navigation_unavailable", path: [] };
  const start = nearestWalkableCell(grid, safeNumber(from.x), safeNumber(from.z));
  const goal = nearestWalkableCell(grid, safeNumber(to.x), safeNumber(to.z), 16);
  if (start === null || goal === null) return { reachable: false, reason: "no_walkable_cell", start, goal, path: [] };
  const path = findGridPath(grid, start, goal);
  return { reachable: Boolean(path?.reachedGoal), start, goal, path: path || [], grid: { cols: grid.cols, rows: grid.rows, cell_size: grid.cellSize } };
}

function navigationWaypoint(state,v,target){
  const grid=state.map.navigation;if(!grid)return null;
  const start=nearestWalkableCell(grid,v.x,v.z),goal=nearestWalkableCell(grid,target.x,target.z,16);
  if(start===null||goal===null)return null;
  const targetCell=worldToGrid(grid,target.x,target.z);
  const targetIndex=gridIndex(grid,targetCell.col,targetCell.row);
  const targetWasBlocked=targetIndex!==goal;
  const cache=v.navigation_cache;
  const retryFailed=cache?.failed&&state.tick>=cache.retry_tick;
  // Static navigation paths remain valid for the whole trip. Replanning on a
  // short timer reset the first waypoint before a hull could finish turning,
  // leaving bots rotating in place. Replan only when the goal changes, a
  // previous search retry expires, the route is consumed, or a collision
  // explicitly invalidates it.
  const refreshPath=cache?.path?.length&&cache.index>=cache.path.length;
  if(!cache||cache.goal!==goal||retryFailed||(!cache.failed&&refreshPath)){
    state.navigation_stats.searches++;
    const rawPath=findGridPath(grid,start,goal,state.navigation_stats);
    if(rawPath){
      const path=smoothGridPath(grid,rawPath);
      const partial=!path.reachedGoal||targetWasBlocked;
      if(partial)state.navigation_stats.partial_routes++;
      v.navigation_cache={goal,tick:state.tick,path,index:0,failed:false,partial};
    }else{
      state.navigation_stats.failures++;
      v.navigation_cache={goal,tick:state.tick,path:[],index:0,failed:true,retry_tick:state.tick+40};
    }
  }
  const nav=v.navigation_cache;if(!nav||nav.failed||!nav.path.length)return null;
  while(nav.index<nav.path.length-1&&distance2D(v,nav.path[nav.index])<grid.cellSize*1.05)nav.index++;
  return nav.path[nav.index];
}

function updateTerrainPose(map,v){
  const halfLength=(v.stats.visual?.length||5)*0.42,halfWidth=(v.stats.visual?.width||3)*0.42;
  const fx=Math.sin(v.yaw),fz=Math.cos(v.yaw),rx=Math.cos(v.yaw),rz=-Math.sin(v.yaw);
  const front=groundHeightAt(map,v.x+fx*halfLength,v.z+fz*halfLength);
  const back=groundHeightAt(map,v.x-fx*halfLength,v.z-fz*halfLength);
  const right=groundHeightAt(map,v.x+rx*halfWidth,v.z+rz*halfWidth);
  const left=groundHeightAt(map,v.x-rx*halfWidth,v.z-rz*halfWidth);
  v.y=groundHeightAt(map,v.x,v.z);
  v.pitch=Math.atan2(front-back,Math.max(0.1,halfLength*2));
  v.roll=Math.atan2(right-left,Math.max(0.1,halfWidth*2));
}
function emitMovement(state,v){
  pushEvent(state,"movement",{entity_id:v.id,x:Number(v.x.toFixed(3)),y:Number(v.y.toFixed(3)),z:Number(v.z.toFixed(3)),error_x:0,error_y:0,error_z:0,yaw:Number(v.yaw.toFixed(5)),pitch:Number(v.pitch.toFixed(5)),roll:Number(v.roll.toFixed(5)),speed:Number(v.speed.toFixed(3)),volatile:false});
  pushEvent(state,"turret_yaw",{entity_id:v.id,yaw:Number(v.turret_yaw.toFixed(5)),gun_pitch:Number(v.gun_pitch.toFixed(5))});
}
function moveVehicle(state,v,action,dt){
  const st=v.stats;
  v.reload=Math.max(0,v.reload-dt);
  v.collision_cooldown=Math.max(0,v.collision_cooldown-dt);
  const throttle=clamp(safeNumber(action.throttle),-1,1);
  const turn=clamp(safeNumber(action.turn??action.steering),-1,1);
  const turret=clamp(safeNumber(action.turret??action.turret_rotation),-1,1);
  const gunInput=clamp(safeNumber(action.gun_elevation),-1,1);
  const brake=clamp(safeNumber(action.brake),0,1);
  v.last_action={throttle,turn,turret,gun_elevation:gunInput,brake,fire:Boolean(action.fire)};
  const minPitch=(st.min_gun_elevation_deg??-8)*Math.PI/180;
  const maxPitch=(st.max_gun_elevation_deg??18)*Math.PI/180;
  v.turret_yaw=wrapAngle(v.turret_yaw+turret*(st.turret_rotation_speed*Math.PI/180)*dt);
  v.gun_pitch=clamp(v.gun_pitch+gunInput*(st.gun_pitch_speed*Math.PI/180)*dt,minPitch,maxPitch);

  const targetSpeed=throttle>=0?throttle*st.max_speed:throttle*st.reverse_speed;
  let rate=st.acceleration;
  if(Math.abs(targetSpeed)<Math.abs(v.speed)||Math.sign(targetSpeed)!==Math.sign(v.speed))rate=st.braking_acceleration||st.acceleration*1.6;
  if(Math.abs(throttle)<0.01)rate=st.coast_deceleration||0.8;
  if(brake>0)rate=Math.max(rate,st.braking_acceleration||st.acceleration*1.6)*(1+brake*2.2);
  v.speed+=clamp(targetSpeed-v.speed,-rate*dt,rate*dt);
  if(brake>0&&Math.abs(v.speed)<0.05)v.speed=0;

  const maxSpeed=Math.max(1,st.max_speed);
  // Tracked hulls can pivot at low speed; preserve most steering authority
  // while stationary so navigation does not stall while aligning to a waypoint.
  const turnFactor=0.82+0.18*clamp(Math.abs(v.speed)/maxSpeed,0,1);
  const yawDelta=turn*(st.rotation_speed*Math.PI/180)*turnFactor*dt;
  const startYaw=v.yaw,startX=v.x,startZ=v.z;
  const distance=Math.abs(v.speed*dt);
  const steps=Math.max(1,Math.ceil(distance/state.map.physics.collision_substep),Math.ceil(Math.abs(yawDelta)/(Math.PI/180*1.5)));
  let blocked=null;
  for(let i=1;i<=steps;i++){
    const fraction=i/steps;
    const candidateYaw=wrapAngle(startYaw+yawDelta*fraction);
    const candidateX=v.x+Math.sin(candidateYaw)*(v.speed*dt/steps);
    const candidateZ=v.z+Math.cos(candidateYaw)*(v.speed*dt/steps);
    const collision=getCollision(state,v,candidateX,candidateZ,candidateYaw);
    if(collision.blocked){blocked=collision;break;}
    const oldY=groundHeightAt(state.map,v.x,v.z),newY=groundHeightAt(state.map,candidateX,candidateZ);
    const horizontal=Math.max(0.001,Math.hypot(candidateX-v.x,candidateZ-v.z));
    const rise=Math.abs(newY-oldY);
    const slope=Math.atan2(rise,horizontal)*180/Math.PI;
    if(rise>state.map.physics.max_step_height||slope>state.map.physics.max_slope_deg){
      blocked={blocked:true,kind:"terrain",id:"terrain_slope"};break;
    }
    v.x=candidateX;v.z=candidateZ;v.yaw=candidateYaw;
  }
  if(blocked){
    const impactSpeed=Math.abs(v.speed);
    v.speed=0;
    if(v.last_collision_id!==blocked.id){
      // A collision means the current route is not executable from the actual
      // pose. Drop it once on contact and start a short straight back-off.
      v.navigation_cache=null;
      v.navigation_retry_tick=state.tick;
      let obstacleX=0,obstacleZ=0,hasObstacle=false;
      if(blocked.kind==="vehicle"){
        const other=state.vehicles.find(item=>item.id===blocked.id);
        if(other){obstacleX=other.x;obstacleZ=other.z;hasObstacle=true;}
      }else if(blocked.kind==="playzone"){
        obstacleX=state.map.playable_polygon.reduce((sum,p)=>sum+p.x,0)/state.map.playable_polygon.length;
        obstacleZ=state.map.playable_polygon.reduce((sum,p)=>sum+p.z,0)/state.map.playable_polygon.length;
        hasObstacle=true;
      }else{
        const obstacle=state.map.static_geometry.find(item=>item.id===blocked.id);
        if(obstacle?.polygon?.length){
          obstacleX=obstacle.polygon.reduce((sum,p)=>sum+p.x,0)/obstacle.polygon.length;
          obstacleZ=obstacle.polygon.reduce((sum,p)=>sum+p.z,0)/obstacle.polygon.length;
          hasObstacle=true;
        }
      }
      const forwardX=Math.sin(v.yaw),forwardZ=Math.cos(v.yaw);
      const towardX=obstacleX-v.x,towardZ=obstacleZ-v.z;
      const ahead=hasObstacle?towardX*forwardX+towardZ*forwardZ:1;
      const recoveryThrottle=blocked.kind==="playzone"?(ahead>=0?0.68:-0.78):(ahead>=0?-0.78:0.68);
      v.collision_recovery={origin:{x:v.x,z:v.z},throttle:recoveryThrottle,until_tick:state.tick+24,attempt:0,collider_id:blocked.id};
    }
    v.last_collision_kind=blocked.kind;
    v.last_collision_tick=state.tick;
    if(v.collision_cooldown<=0||v.last_collision_id!==blocked.id){
      pushEvent(state,"collision",{entity_id:v.id,collider_id:blocked.id,kind:blocked.kind,impact_speed:Number(impactSpeed.toFixed(3)),x:Number(v.x.toFixed(3)),z:Number(v.z.toFixed(3))});
      v.collision_cooldown=0.35;
    }
    v.last_collision_id=blocked.id;
  }else{
    if(distance>0.02){
      v.last_collision_id=null;
      v.last_collision_kind=null;
    }
    if(distance<1e-6&&Math.abs(yawDelta)>1e-6){
      const candidateYaw=wrapAngle(startYaw+yawDelta);
      const collision=getCollision(state,v,startX,startZ,candidateYaw);
      v.yaw=collision.blocked?startYaw:candidateYaw;
      if(collision.blocked&&v.collision_cooldown<=0){
        pushEvent(state,"collision",{entity_id:v.id,collider_id:collision.id,kind:collision.kind,x:Number(v.x.toFixed(3)),z:Number(v.z.toFixed(3))});
        v.collision_cooldown=0.35;v.last_collision_id=collision.id;v.last_collision_kind=collision.kind;v.last_collision_tick=state.tick;
      }
    }
  }
  // Avoid creeping forever after a collision while throttle is released.
  if(Math.abs(throttle)<0.01&&Math.abs(v.speed)<0.025)v.speed=0;
  updateTerrainPose(state.map,v);

  if(action.fire&&v.reload<=0&&state.projectiles.length<state.max_projectiles){
    const gunYaw=v.yaw+v.turret_yaw,pitch=v.gun_pitch;
    const horizontal=Math.cos(pitch),dx=Math.sin(gunYaw)*horizontal,dz=Math.cos(gunYaw)*horizontal;
    const muzzleY=v.y+(st.visual.height||1.5)*0.78;
    const muzzleDistance=(st.visual.barrel||2.4)+0.4;
    const projectile={id:`p${state.tick}-${v.id}-${v.shots}`,owner:v.id,team:v.team,
      x:v.x+dx*muzzleDistance,y:muzzleY+Math.sin(pitch)*muzzleDistance,z:v.z+dz*muzzleDistance,
      vx:dx*st.shell_speed,vy:Math.sin(pitch)*st.shell_speed,vz:dz*st.shell_speed,
      gravity:st.shell_gravity,remaining:st.max_range/Math.max(1,st.shell_speed)+0.05,
      damage:st.damage,travelled:0,max_range:st.max_range};
    state.projectiles.push(projectile);v.reload=st.reload_time;v.shots++;
    pushEvent(state,"shot_fired",{entity_id:v.id,projectile_id:projectile.id,x:Number(projectile.x.toFixed(3)),y:Number(projectile.y.toFixed(3)),z:Number(projectile.z.toFixed(3)),direction_x:dx,direction_y:Math.sin(pitch),direction_z:dz,speed:st.shell_speed,gun_pitch:Number(pitch.toFixed(4))});
  }
}
function segmentIntersectionFraction(ax,az,bx,bz,cx,cz,dx,dz){
  const rX=bx-ax,rZ=bz-az,sX=dx-cx,sZ=dz-cz;
  const denominator=rX*sZ-rZ*sX;
  if(Math.abs(denominator)<1e-9)return null;
  const qX=cx-ax,qZ=cz-az;
  const t=(qX*sZ-qZ*sX)/denominator,u=(qX*rZ-qZ*rX)/denominator;
  return t>=0&&t<=1&&u>=0&&u<=1?t:null;
}
function segmentPolygonFraction(ax,az,bx,bz,polygon){
  if(pointInsidePolygon(ax,az,polygon))return 0;
  let best=Infinity;
  for(let i=0;i<polygon.length;i++){
    const a=polygon[i],b=polygon[(i+1)%polygon.length];
    const t=segmentIntersectionFraction(ax,az,bx,bz,a.x,a.z,b.x,b.z);
    if(t!==null&&t<best)best=t;
  }
  return Number.isFinite(best)?best:null;
}
function firstProjectileBlock(state,a,b){
  let best=null;
  const minX=Math.min(a.x,b.x),maxX=Math.max(a.x,b.x),minZ=Math.min(a.z,b.z),maxZ=Math.max(a.z,b.z);
  const candidates=queryStaticGeometry(state.map,minX,minZ,maxX,maxZ).filter(c=>c.blocks_projectiles);
  for(const collider of candidates){
    const fraction=segmentPolygonFraction(a.x,a.z,b.x,b.z,collider.polygon);
    if(fraction===null||best&&fraction>=best.fraction)continue;
    const y=a.y+(b.y-a.y)*fraction;
    if(Number.isFinite(collider.min_y)&&y<collider.min_y-0.25)continue;
    if(Number.isFinite(collider.max_y)&&y>collider.max_y+0.25)continue;
    best={fraction,collider};
  }
  // Terrain is a separate collision layer; sample along the shell segment.
  for(let i=1;i<=6;i++){
    const fraction=i/6,x=a.x+(b.x-a.x)*fraction,z=a.z+(b.z-a.z)*fraction,y=a.y+(b.y-a.y)*fraction;
    if(y<=groundHeightAt(state.map,x,z)+0.15&&(!best||fraction<best.fraction))best={fraction,collider:{id:"terrain",category:"terrain"}};
  }
  return best;
}
function segmentTankHitFraction(a,b,v){
  const dx=b.x-a.x,dy=b.y-a.y,dz=b.z-a.z;
  const cx=v.x-a.x,cy=(v.y+(v.stats.collision_height||1.5)*0.55)-a.y,cz=v.z-a.z;
  const denom=dx*dx+dy*dy+dz*dz;
  const t=denom>1e-9?clamp((cx*dx+cy*dy+cz*dz)/denom,0,1):0;
  const x=a.x+dx*t,z=a.z+dz*t,y=a.y+dy*t;
  const radius=Math.max(1.1,(v.stats.visual?.width||3)*0.48);
  return Math.hypot(x-v.x,z-v.z)<=radius&&y>=v.y+0.12&&y<=v.y+(v.stats.collision_height||1.5)+0.45?t:null;
}
function updateProjectiles(state,dt){
  const keep=[];
  for(const p of state.projectiles){
    const a={x:p.x,y:p.y,z:p.z};
    const nextVy=p.vy-p.gravity*dt;
    const b={x:p.x+p.vx*dt,y:p.y+p.vy*dt-0.5*p.gravity*dt*dt,z:p.z+p.vz*dt};
    p.vy=nextVy;p.x=b.x;p.y=b.y;p.z=b.z;
    const segmentLength=Math.hypot(b.x-a.x,b.z-a.z);p.travelled+=segmentLength;p.remaining-=dt;
    let target=null,targetFraction=Infinity;
    for(const v of state.vehicles){
      if(!v.alive||v.team===p.team||v.id===p.owner)continue;
      const fraction=segmentTankHitFraction(a,b,v);
      if(fraction!==null&&fraction<targetFraction){target=v;targetFraction=fraction;}
    }
    const block=firstProjectileBlock(state,a,b);
    if(target&&targetFraction<(block?.fraction??Infinity)){
      const impact={x:a.x+(b.x-a.x)*targetFraction,y:a.y+(b.y-a.y)*targetFraction,z:a.z+(b.z-a.z)*targetFraction};
      const owner=state.vehicles.find(v=>v.id===p.owner),before=target.hp;
      target.hp=Math.max(0,target.hp-p.damage);const applied=before-target.hp;
      target.damage_received+=applied;if(owner){owner.damage_dealt+=applied;owner.hits++;}
      pushEvent(state,"hit",{shooter:p.owner,target:target.id,projectile_id:p.id,damage:applied,hp_before:before,hp_after:target.hp,impact_x:Number(impact.x.toFixed(3)),impact_y:Number(impact.y.toFixed(3)),impact_z:Number(impact.z.toFixed(3)),applied:applied>0});
      pushEvent(state,"hp_changed",{entity_id:target.id,hp:target.hp,max_hp:target.max_hp,attacker:p.owner,flags:0});
      if(target.hp<=0){target.alive=false;target.deaths++;if(owner)owner.kills++;pushEvent(state,"kill",{victim:target.id,killer:p.owner,team:target.team});}
      continue;
    }
    if(block){
      const impact={x:a.x+(b.x-a.x)*block.fraction,y:a.y+(b.y-a.y)*block.fraction,z:a.z+(b.z-a.z)*block.fraction};
      pushEvent(state,"projectile_end",{projectile_id:p.id,entity_id:p.owner,x:Number(impact.x.toFixed(3)),y:Number(impact.y.toFixed(3)),z:Number(impact.z.toFixed(3)),reason:block.collider.category||"obstacle",collider_id:block.collider.id});
      continue;
    }
    if(p.remaining>0&&p.travelled<p.max_range&&p.y>groundHeightAt(state.map,p.x,p.z)-0.25)keep.push(p);
    else pushEvent(state,"projectile_end",{projectile_id:p.id,entity_id:p.owner,x:Number(p.x.toFixed(3)),y:Number(p.y.toFixed(3)),z:Number(p.z.toFixed(3)),reason:"range_or_boundary"});
  }
  state.projectiles=keep;
}
function canSeeTarget(state,observer,target,range=observer.stats.view_range){
  if(!observer.alive||!target.alive)return false;
  const horizontalDistance=distance2D(observer,target);
  if(horizontalDistance>range)return false;
  const start={x:observer.x,z:observer.z},end={x:target.x,z:target.z};
  const eyeA=observer.y+(observer.stats.visual?.height||1.5)*0.85;
  const eyeB=target.y+(target.stats.collision_height||1.5)*0.62;
  const sightBlockers=queryStaticGeometry(state.map,Math.min(start.x,end.x),Math.min(start.z,end.z),Math.max(start.x,end.x),Math.max(start.z,end.z)).filter(c=>c.blocks_sight);
  for(const collider of sightBlockers){
    const fraction=segmentPolygonFraction(start.x,start.z,end.x,end.z,collider.polygon);
    if(fraction===null||fraction<0.015||fraction>0.985)continue;
    const rayY=eyeA+(eyeB-eyeA)*fraction;
    if(rayY>=collider.min_y-0.3&&rayY<=collider.max_y+0.3)return false;
  }
  // Coarse terrain occlusion prevents seeing over a ridge through the heightfield.
  const samples=Math.max(2,Math.ceil(horizontalDistance/5));
  for(let i=1;i<samples;i++){
    const t=i/samples,x=start.x+(end.x-start.x)*t,z=start.z+(end.z-start.z)*t;
    const rayY=eyeA+(eyeB-eyeA)*t;
    if(groundHeightAt(state.map,x,z)>rayY+0.8)return false;
  }
  return true;
}
function updateVisibility(state){
  for(const v of state.vehicles){
    const detected=v.alive&&state.vehicles.some(other=>other.alive&&other.team!==v.team&&canSeeTarget(state,other,v,other.stats.view_range));
    if(v.visible!==detected){v.visible=detected;pushEvent(state,"visibility",{entity_id:v.id,visible:detected});}
  }
}
function resolveSpawnPosition(map,existing,vehicle,spawn){
  const origin={x:safeNumber(spawn?.x,vehicle.x),z:safeNumber(spawn?.z,vehicle.z)};
  const state={map,vehicles:existing};
  const valid=(x,z)=>{
    // Spawn tanks in cells the planner itself considers traversable. Merely
    // avoiding exact SAT overlap can leave a tank pressed against a collider,
    // where its first route waypoint may lie on the opposite side of the mesh.
    if(map.navigation){
      const cell=worldToGrid(map.navigation,x,z);
      const index=gridIndex(map.navigation,cell.col,cell.row);
      if(map.navigation.blocked[index])return false;
      const objectiveComponents=map.navigation.objectiveComponents;
      if(objectiveComponents?.length&&!objectiveComponents.includes(map.navigation.componentId[index]))return false;
    }
    return !getCollision(state,vehicle,x,z,vehicle.yaw).blocked;
  };
  if(valid(origin.x,origin.z))return origin;
  const side=Math.sign(origin.x)|| (vehicle.team===0?-1:1);
  for(let radius=2;radius<=36;radius+=2){
    const candidates=[];
    for(let i=0;i<32;i++){
      const angle=i*Math.PI/16;
      const x=origin.x+Math.cos(angle)*radius,z=origin.z+Math.sin(angle)*radius;
      if(side<0&&x>origin.x+1||side>0&&x<origin.x-1)continue;
      if(valid(x,z))candidates.push({x,z,score:(x-origin.x)**2+(z-origin.z)**2});
    }
    if(candidates.length){candidates.sort((a,b)=>a.score-b.score);return {x:candidates[0].x,z:candidates[0].z};}
  }
  return origin;
}
function updateBases(state,dt){
  for(const base of state.bases){
    const present=[0,1].map(team=>state.vehicles.filter(v=>v.alive&&v.team===team&&distance2D(v,base)<=base.radius).length);
    const active=present[0]===present[1]?null:(present[0]>present[1]?0:1);
    if(active!==null){
      if(base.progress_team!==active){base.progress_team=active;base.progress=0;}
      if(base.owner!==active){base.progress=Math.min(100,base.progress+100*dt/state.map.capture_seconds);}
      if(base.progress>=100&&base.owner!==active){base.owner=active;base.progress=100;pushEvent(state,"base_captured",{base:base.id,owner_team:active,progress:100});}
    }else if(present[0]===0&&present[1]===0&&base.owner===null){base.progress=Math.max(0,base.progress-8*dt);}
    if(base.owner!==null){base.score_clock+=dt;if(base.score_clock>=1){const points=Math.floor(base.score_clock);base.score_clock-=points;state.scores[base.owner]+=points*state.map.score_rate;pushEvent(state,"score_tick",{team:base.owner,points:state.scores[base.owner],delta:points*state.map.score_rate,base:base.id});}}
    const old=base._lastReported??-1;
    if(Math.floor(base.progress/10)!==old){base._lastReported=Math.floor(base.progress/10);pushEvent(state,"base_progress",{base:base.id,progress:Number(base.progress.toFixed(1)),capturing_team:base.progress_team,owner_team:base.owner});}
  }
}

function finishCheck(state){
  if(state.ended)return;
  const alive=[0,1].map(team=>state.vehicles.filter(v=>v.team===team&&v.alive).length);
  if(alive[0]===0||alive[1]===0){state.ended=true;state.finish_reason="team_eliminated";state.winner=alive[0]===alive[1]?null:(alive[0]>0?0:1);}
  else if(state.time>=state.time_limit){state.ended=true;state.finish_reason="time_limit";state.winner=state.scores[0]===state.scores[1]?null:(state.scores[0]>state.scores[1]?0:1);}
  if(state.ended)pushEvent(state,"battle_end",{winner_team:state.winner,reason:state.finish_reason,scores:state.scores.slice()});
}

export function stepBattle(state,actions={},frames=1){
  const dt=DT;const frameCount=clamp(Math.trunc(frames)||1,1,1000);let rewardByEntity={};
  const controlledIds=new Set(Object.keys(actions||{}));
  for(const v of state.vehicles){v.reward_stats={damage_dealt:v.damage_dealt,damage_received:v.damage_received,kills:v.kills,deaths:v.deaths};}
  const oldScores = state.scores.slice();
  state.eventsSinceStep=[];
  for(let frame=0;frame<frameCount&&!state.ended;frame++){
    state.tick++;state.time=state.tick*dt;
    for(const v of state.vehicles){if(!v.alive)continue;const action=Object.prototype.hasOwnProperty.call(actions,v.id)?actions[v.id]:botAction(state,v);moveVehicle(state,v,action||{},dt);}
    updateProjectiles(state,dt);updateVisibility(state);updateBases(state,dt);
    if(state.tick%4===0)for(const v of state.vehicles)if(v.alive)emitMovement(state,v);
    finishCheck(state);
  }
  const controlled=controlledIds.size?Array.from(controlledIds):["A1"];
  const team=state.vehicles.find(v=>controlled.includes(v.id))?.team??0;
  const teamScoreDelta = state.scores[team] - oldScores[team];
  for(const id of controlled){const v=state.vehicles.find(x=>x.id===id);if(!v)continue;const old=v.reward_stats;rewardByEntity[id]=(v.damage_dealt-old.damage_dealt)*0.01-(v.damage_received-old.damage_received)*0.004+(v.kills-old.kills)*1.0-(v.deaths-old.deaths)*0.5+teamScoreDelta*0.05;}
  const rewardValues=Object.values(rewardByEntity);
  const reward=rewardValues.length?rewardValues.reduce((a,b)=>a+b,0)/rewardValues.length:0;
  const truncated=state.ended&&state.finish_reason==="time_limit";
  const terminated=state.ended&&!truncated;
  return {reward,reward_by_entity:rewardByEntity,terminated,truncated,info:{tick:state.tick,time:Number(state.time.toFixed(3)),team,winner:state.winner,scores:state.scores.slice(),alive:[0,1].map(t=>state.vehicles.filter(v=>v.team===t&&v.alive).length)}};
}

function eventForObserver(event,knownIds){
  const globalTypes=new Set(["base_state","base_captured","base_progress","score_tick","battle_end"]);
  if(globalTypes.has(event.type))return event;
  if(["battle_start","spawn"].includes(event.type))return null;
  if(event.type==="hp_changed"){
    if(!knownIds.has(event.entity_id))return null;
    return {...event,attacker:knownIds.has(event.attacker)?event.attacker:null};
  }
  if(event.type==="kill"){
    if(!knownIds.has(event.victim))return null;
    return {...event,killer:knownIds.has(event.killer)?event.killer:null};
  }
  if(event.type==="hit")return knownIds.has(event.shooter)&&knownIds.has(event.target)?event:null;
  if(event.entity_id)return knownIds.has(event.entity_id)?event:null;
  return null;
}
export function mapGeometryForAgents(state){
  return {
    schema:"tank-agent-lab.map-geometry.v1",
    map_id:state.map.id,
    width:state.map.width,
    depth:state.map.depth,
    coordinate_system:state.map.coordinate_system,
    playable_polygon:state.map.playable_polygon,
    heightmap:state.map.heightmap?{width:state.map.heightmap.width,height:state.map.heightmap.height,x_coordinates:state.map.heightmap.x_coordinates,z_coordinates:state.map.heightmap.z_coordinates,values:state.map.heightmap.values,storage_order:"x-major: values[x_index * width + z_index]"}:null,
    colliders:state.map.static_geometry.map(c=>({id:c.id,category:c.category,polygon:c.polygon.map(p=>[p.x,p.z]),min_y:c.min_y,max_y:c.max_y,blocks_movement:c.blocks_movement,blocks_projectiles:c.blocks_projectiles,blocks_sight:c.blocks_sight})),
    navigation_grid:state.map.navigation?{origin_x:state.map.navigation.originX,origin_z:state.map.navigation.originZ,cell_size:state.map.navigation.cellSize,cols:state.map.navigation.cols,rows:state.map.navigation.rows,blocked:Array.from(state.map.navigation.blocked),component_id:Array.from(state.map.navigation.componentId),component_sizes:state.map.navigation.componentSizes,objective_components:state.map.navigation.objectiveComponents,storage_order:"row-major: index = row * cols + col"}:null,
    physics:state.map.physics,
    team_objectives:clone(state.map.team_objectives||{}),
    bases:state.bases.map(b=>({id:b.id,x:b.x,z:b.z,radius:b.radius}))
  };
}
export function observationFor(state,entityId="A1",options={}){
  const self=state.vehicles.find(v=>v.id===entityId);if(!self)throw new Error(`Unknown entity: ${entityId}`);
  const visibilityRange=safeNumber(options.visibility_range,self.stats.view_range);
  const allies=state.vehicles.filter(v=>v.team===self.team&&v.id!==self.id);
  const enemies=state.vehicles.filter(v=>v.team!==self.team&&v.alive&&canSeeTarget(state,self,v,visibilityRange));
  const knownIds=new Set([self.id,...allies.map(v=>v.id),...enemies.map(v=>v.id)]);
  const asTank=(v,visible=true)=>({entity_id:v.id,team:v.team,tank_id:v.template_id,class:v.class,placeholder:v.placeholder,
    x:Number(v.x.toFixed(3)),y:Number(v.y.toFixed(3)),z:Number(v.z.toFixed(3)),
    yaw:Number(v.yaw.toFixed(4)),pitch:Number(v.pitch.toFixed(4)),roll:Number(v.roll.toFixed(4)),
    turret_yaw:Number(v.turret_yaw.toFixed(4)),gun_pitch:Number(v.gun_pitch.toFixed(4)),
    speed:Number(v.speed.toFixed(3)),hp:v.hp,max_hp:v.max_hp,alive:v.alive,visible,
    reload:Number(v.reload.toFixed(2))});
  const selfState=asTank(self,true);
  selfState.parameters={max_hp:self.stats.max_hp,max_speed:self.stats.max_speed,reverse_speed:self.stats.reverse_speed,
    acceleration:self.stats.acceleration,braking_acceleration:self.stats.braking_acceleration,
    coast_deceleration:self.stats.coast_deceleration,rotation_speed:self.stats.rotation_speed,
    turret_rotation_speed:self.stats.turret_rotation_speed,gun_pitch_speed:self.stats.gun_pitch_speed,
    min_gun_elevation_deg:self.stats.min_gun_elevation_deg,max_gun_elevation_deg:self.stats.max_gun_elevation_deg,
    reload_time:self.stats.reload_time,damage:self.stats.damage,shell_speed:self.stats.shell_speed,
    shell_gravity:self.stats.shell_gravity,max_range:self.stats.max_range,view_range:self.stats.view_range,
    footprint_length:self.stats.visual?.length||5,footprint_width:self.stats.visual?.width||3,collision_height:self.stats.collision_height};
  const lastEvents=state.eventsSinceStep.map(event=>eventForObserver(event,knownIds)).filter(Boolean).slice(-50);
  return {
    schema:TELEMETRY_SCHEMA,match_id:state.match_id,tick:state.tick,time:Number(state.time.toFixed(3)),
    self:selfState,allies:allies.map(v=>asTank(v,true)),enemies:enemies.map(v=>asTank(v,true)),
    enemy_count_visible:enemies.length,
    map:{id:state.map.id,width:state.map.width,depth:state.map.depth,playable_polygon:state.map.playable_polygon,
      collision_geometry_id:`${state.map.id}:collision-v1`,collider_count:state.map.colliders.length},
    bases:state.bases.map(b=>({id:b.id,x:b.x,z:b.z,radius:b.radius,owner_team:b.owner,capturing_team:b.progress_team,progress:Number(b.progress.toFixed(1))})),
    scores:state.scores.slice(),time_remaining:Math.max(0,Number((state.time_limit-state.time).toFixed(2))),last_events:lastEvents
  };
}

export function snapshotFor(state){
  return {type:"snapshot",schema:TELEMETRY_SCHEMA,match_id:state.match_id,tick:state.tick,time:Number(state.time.toFixed(3)),time_limit:state.time_limit,ended:state.ended,winner:state.winner,finish_reason:state.finish_reason,scores:state.scores.slice(),map:{id:state.map.id,name:state.map.name,width:state.map.width,depth:state.map.depth,playable_polygon:state.map.playable_polygon,bases:state.bases.map(b=>({id:b.id,x:b.x,z:b.z,radius:b.radius,owner_team:b.owner,progress:b.progress,progress_team:b.progress_team})),obstacles:state.map.obstacles},vehicles:state.vehicles.map(v=>({id:v.id,team:v.team,index:v.index,template_id:v.template_id,name:v.name,class:v.class,x:v.x,y:v.y,z:v.z,yaw:v.yaw,pitch:v.pitch,roll:v.roll,turret_yaw:v.turret_yaw,gun_pitch:v.gun_pitch,speed:v.speed,hp:v.hp,max_hp:v.max_hp,alive:v.alive,reload:v.reload,damage_dealt:v.damage_dealt,damage_received:v.damage_received,shots:v.shots,hits:v.hits,kills:v.kills,placeholder:v.placeholder,visual:v.stats.visual,stats:{max_speed:v.stats.max_speed,damage:v.stats.damage,reload_time:v.stats.reload_time,max_range:v.stats.max_range,shell_speed:v.stats.shell_speed}})),projectiles:state.projectiles.map(p=>({id:p.id,owner:p.owner,team:p.team,x:p.x,y:p.y,z:p.z})),events:state.events.slice(-40),event_count:state.events.length,paused:state.paused};
}

export function exportTelemetry(state){
  const header={...state.telemetryHeader,match_id:state.match_id,ended:state.ended,winner_team:state.winner,finish_reason:state.finish_reason,duration:Number(state.time.toFixed(3)),scores:state.scores.slice()};
  const lines=[JSON.stringify({record_type:"header",...header}),...state.events.map(e=>JSON.stringify({record_type:"event",...e})),JSON.stringify({record_type:"summary",vehicles:state.vehicles.map(v=>({entity_id:v.id,team:v.team,tank_id:v.template_id,damage_dealt:v.damage_dealt,damage_received:v.damage_received,shots:v.shots,hits:v.hits,kills:v.kills,deaths:v.deaths,final_hp:v.hp,alive:v.alive})),scores:state.scores,winner_team:state.winner,finish_reason:state.finish_reason})];
  return lines.join("\n")+"\n";
}

export function getStateStats(state){
  return {alive:[0,1].map(team=>state.vehicles.filter(v=>v.team===team&&v.alive).length),score:state.scores.slice(),events:state.events.length,tick:state.tick,time:state.time,navigation:{...state.navigation_stats}};
}
