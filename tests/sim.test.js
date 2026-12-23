import test from 'node:test';
import assert from 'node:assert/strict';
import { createBattle, stepBattle, observationFor, mapGeometryForAgents, exportTelemetry, inspectNavigationPath, SIM_HZ } from '../src/sim.js';
import { readFile } from 'node:fs/promises';

const map = JSON.parse(await readFile(new URL('../config/map.json', import.meta.url), 'utf8'));
const vehicleConfig = JSON.parse(await readFile(new URL('../config/vehicles.json', import.meta.url), 'utf8'));

test('creates a 7v7 roster with placeholder templates', () => {
  const state = createBattle({ seed: 11, map, vehicleConfig });
  assert.equal(state.vehicles.length, 14);
  assert.equal(state.vehicles.filter(v => v.team === 0).length, 7);
  assert.equal(state.vehicles.filter(v => v.team === 1).length, 7);
  assert.ok(state.vehicles.every(v => v.placeholder === true));
});

test('fixed-step simulation advances deterministic time and state', () => {
  const a = createBattle({ seed: 123, map, vehicleConfig });
  const b = createBattle({ seed: 123, map, vehicleConfig });
  stepBattle(a, { A1: { throttle: 1, turn: 0, turret: 0, fire: false } }, 20);
  stepBattle(b, { A1: { throttle: 1, turn: 0, turret: 0, fire: false } }, 20);
  assert.equal(a.tick, 20);
  assert.equal(a.time, 1);
  assert.equal(a.vehicles.find(v => v.id === 'A1').x, b.vehicles.find(v => v.id === 'A1').x);
  assert.equal(SIM_HZ, 20);
});

test('observation is team-scoped and contains telemetry version', () => {
  const state = createBattle({ seed: 4, map, vehicleConfig });
  const obs = observationFor(state, 'A1');
  assert.equal(obs.schema, 'tank-agent-lab.telemetry.v1');
  assert.equal(obs.self.entity_id, 'A1');
  assert.equal(obs.allies.length, 6);
  assert.equal(obs.enemies.length, 0); // initial spawn distance exceeds visibility range
});

test('JSONL telemetry has a header, events and final summary', () => {
  const state = createBattle({ seed: 8, map, vehicleConfig });
  stepBattle(state, { A1: { throttle: 0, turn: 0, turret: 0, fire: false } }, 4);
  const lines = exportTelemetry(state).trim().split('\n').map(line => JSON.parse(line));
  assert.equal(lines[0].record_type, 'header');
  assert.ok(lines.some(line => line.type === 'movement'));
  assert.equal(lines.at(-1).record_type, 'summary');
});

test('arcade shot emits firing, hit and hp events against a nearby target', () => {
  const state = createBattle({ seed: 2, map, vehicleConfig });
  const shooter = state.vehicles.find(v => v.id === 'A1');
  const target = state.vehicles.find(v => v.id === 'B1');
  shooter.x = 0; shooter.z = 0; shooter.yaw = 0; shooter.turret_yaw = 0; shooter.reload = 0;
  target.x = 0; target.z = 18; target.yaw = Math.PI;
  // Freeze surrounding bots far away so this test isolates a single arcadey shot.
  for (const v of state.vehicles) if (v !== shooter && v !== target) { v.x = v.team === 0 ? -54 : 54; v.z = 52 - v.index; }
  stepBattle(state, { A1: { throttle: 0, turn: 0, turret: 0, fire: true }, B1: { throttle: 0, turn: 0, turret: 0, fire: false } }, 8);
  assert.ok(state.events.some(e => e.type === 'shot_fired'));
  assert.ok(state.events.some(e => e.type === 'hit' && e.target === 'B1'));
  assert.ok(target.hp < target.max_hp);
});

test('custom partial vehicle JSON is imported without requiring a preset ID', () => {
  const custom = {
    catalog: [{ id: 'TEST-X', name: 'Custom hull', class: 'EXPERIMENTAL', max_hp: 555, max_speed: 17 }]
  };
  const state = createBattle({ seed: 5, map, vehicleConfig: custom });
  assert.ok(state.vehicles.every(v => v.template_id === 'TEST-X'));
  assert.ok(state.vehicles.every(v => v.max_hp === 555));
  assert.ok(state.vehicles.every(v => v.stats.max_speed === 17));
  assert.ok(state.vehicles.every(v => v.stats.damage > 0));
});

test('bot teams contest and capture control points during an episode', () => {
  const testMap=makeSyntheticMap({bases:[{id:'A',x:-24,z:0,radius:8},{id:'B',x:0,z:0,radius:8},{id:'C',x:24,z:0,radius:8}]});
  const state = createBattle({ seed: 77, map:testMap, vehicleConfig });
  stepBattle(state, {}, 1000);
  assert.ok(state.bases.some(base => base.owner === 0 || base.owner === 1));
  assert.ok(state.scores[0] + state.scores[1] > 0);
});

test('playzone polygon constrains tank movement and keeps all spawns inside the playable area', () => {
  const state = createBattle({ seed: 33, map, vehicleConfig });
  const polygon = map.playable_polygon;
  assert.ok(Array.isArray(polygon) && polygon.length >= 3);
  for (const vehicle of state.vehicles) {
    assert.ok(vehicle.x > -239.6484 && vehicle.x < 251.3672);
    assert.ok(vehicle.z > -266.6016 && vehicle.z < 254.8828);
  }
  const tank = state.vehicles.find(v => v.id === 'A1');
  tank.x = 251.3672 - 2.7;
  tank.z = 0;
  tank.yaw = Math.PI / 2;
  tank.speed = 0;
  for (const other of state.vehicles) if (other !== tank) other.alive = false;
  stepBattle(state, { A1: { throttle: 1, turn: 0, turret: 0, fire: false } }, 80);
  assert.ok(tank.x <= 251.3672 - 2.5 + 0.02, `tank crossed playzone edge: x=${tank.x}`);
});

test('terrain heightmap supplies nonzero Y coordinates to agents and movement telemetry', () => {
  const state = createBattle({ seed: 91, map, vehicleConfig });
  const tank = state.vehicles.find(v => v.id === 'A1');
  assert.ok(tank.y > 0);
  const observation = observationFor(state, 'A1');
  assert.ok(Math.abs(observation.self.y - tank.y) < 0.001);
  assert.deepEqual(observation.map.playable_polygon, map.playable_polygon);
  stepBattle(state, { A1: { throttle: 1, turn: 0, turret: 0, fire: false } }, 8);
  const movement = state.events.filter(event => event.type === 'movement' && event.entity_id === 'A1').at(-1);
  assert.ok(movement && movement.y > 0);
  assert.ok(observation.self.parameters.max_speed > 0);
  assert.ok(observation.self.parameters.acceleration > 0);
});


function makeSyntheticMap({colliders=[],bases=[]}={}){
  const team0=[{x:0,z:0,yaw:0},...Array.from({length:6},(_,i)=>({x:-45,z:-45+i*12,yaw:0}))];
  const team1=[{x:0,z:20,yaw:Math.PI},...Array.from({length:6},(_,i)=>({x:45,z:-45+i*12,yaw:Math.PI}))];
  return {id:`synthetic-${Math.random().toString(36).slice(2)}`,name:"Synthetic test map",width:120,depth:120,
    playable_polygon:[{x:-55,z:-55},{x:55,z:-55},{x:55,z:55},{x:-55,z:55}],
    time_limit:60,spawns:{0:team0,1:team1},obstacles:[],colliders,bases};
}
function isolatePair(state){
  for(const v of state.vehicles)if(v.id!=="A1"&&v.id!=="B1")v.alive=false;
  const a=state.vehicles.find(v=>v.id==="A1"),b=state.vehicles.find(v=>v.id==="B1");
  a.x=0;a.z=0;a.yaw=0;a.turret_yaw=0;a.gun_pitch=0;a.speed=0;a.reload=0;
  b.x=0;b.z=20;b.yaw=Math.PI;b.speed=0;
  return {a,b};
}

test('agent observations expose own movement and gun limits, but not hidden enemy telemetry',()=>{
  const wall={id:"test_wall",category:"building",polygon:[[-7,8],[7,8],[7,10],[-7,10]],min_y:0,max_y:7,blocks_movement:true,blocks_projectiles:true,blocks_sight:true};
  const state=createBattle({seed:19,map:makeSyntheticMap({colliders:[wall]}),vehicleConfig});
  const {a,b}=isolatePair(state);
  state.eventsSinceStep=[
    {seq:900,time:1,tick:20,type:"movement",entity_id:"B1",x:b.x,y:0,z:b.z},
    {seq:901,time:1,tick:20,type:"hp_changed",entity_id:"B1",hp:500,attacker:"A1"}
  ];
  const obs=observationFor(state,"A1");
  assert.equal(obs.enemies.length,0,"wall should block line of sight");
  assert.ok(obs.self.parameters.max_speed>0);
  assert.ok(obs.self.parameters.gun_pitch_speed>0);
  assert.ok(!obs.last_events.some(e=>e.entity_id==="B1"));
  const geometry=mapGeometryForAgents(state);
  assert.equal(geometry.colliders.length,1);
  assert.equal(geometry.colliders[0].id,"test_wall");
});

test('tank dynamics include acceleration, braking, hull steering and gun elevation',()=>{
  const state=createBattle({seed:22,map:makeSyntheticMap(),vehicleConfig});
  const {a,b}=isolatePair(state);
  b.x=100;b.z=100;b.alive=true; // keep the opposing team alive without interfering with the test
  state.map.playable_polygon=null; // isolate drivetrain from arena-boundary collisions
  stepBattle(state,{A1:{throttle:1,turn:1,turret:1,gun_elevation:1}},100);
  assert.ok(a.speed>20&&a.speed<=a.stats.max_speed+0.001,`unexpected speed ${a.speed}`);
  assert.ok(Math.abs(a.yaw)>0.1,"hull did not turn");
  assert.ok(a.turret_yaw>0.1,"turret did not traverse");
  assert.ok(a.gun_pitch>0.15,"gun elevation did not move");
  stepBattle(state,{A1:{throttle:0,brake:1}},20);
  assert.ok(Math.abs(a.speed)<0.1,`brakes did not stop the tank: ${a.speed}`);
});

test('static map colliders stop tank movement and block projectiles',()=>{
  const wall={id:"test_wall",category:"building",polygon:[[-7,8],[7,8],[7,10],[-7,10]],min_y:0,max_y:7,blocks_movement:true,blocks_projectiles:true,blocks_sight:true};
  const state=createBattle({seed:27,map:makeSyntheticMap({colliders:[wall]}),vehicleConfig});
  const {a,b}=isolatePair(state);
  stepBattle(state,{A1:{throttle:1},B1:{throttle:0}},100);
  assert.ok(a.z<7,`tank crossed static wall: z=${a.z}`);
  assert.ok(state.events.some(e=>e.type==="collision"&&e.entity_id==="A1"&&e.collider_id==="test_wall"));

  // Reset the pair to clear the wall approach, then fire at the target behind it.
  a.x=0;a.z=0;a.yaw=0;a.turret_yaw=0;a.gun_pitch=0;a.reload=0;a.shots=0;
  b.x=0;b.z=20;b.alive=true;b.hp=b.max_hp;
  stepBattle(state,{A1:{fire:true},B1:{throttle:0}},5);
  assert.equal(a.shots,1);
  assert.ok(state.events.some(e=>e.type==="projectile_end"&&e.collider_id==="test_wall"));
  assert.equal(b.hp,b.max_hp,"shell should not pass through the wall");
});


test('A* navigation routes around static obstacles without cutting blocked corners',()=>{
  const wall={id:"path_wall",category:"building",polygon:[[-7,8],[7,8],[7,10],[-7,10]],min_y:0,max_y:7,blocks_movement:true};
  const state=createBattle({seed:71,map:makeSyntheticMap({colliders:[wall]}),vehicleConfig});
  const result=inspectNavigationPath(state,{x:0,z:0},{x:0,z:20});
  assert.equal(result.reachable,true);
  assert.ok(result.path.length>3);
  for(const point of result.path){
    const insideExpandedWall=Math.abs(point.x)<10&&point.z>5&&point.z<13;
    assert.equal(insideExpandedWall,false,`path crossed obstacle clearance: ${JSON.stringify(point)}`);
  }
});

test('same seed reproduces bot motion while a different seed changes bot behavior',()=>{
  const a=createBattle({seed:501,map,vehicleConfig});
  const b=createBattle({seed:501,map,vehicleConfig});
  const c=createBattle({seed:502,map,vehicleConfig});
  stepBattle(a,{},240);stepBattle(b,{},240);stepBattle(c,{},240);
  const motion=s=>s.vehicles.map(v=>[v.x,v.z,v.yaw]);
  assert.deepEqual(motion(a),motion(b));
  assert.notDeepEqual(motion(a),motion(c));
});

test('map collider vertical bounds are expressed in the simulation height coordinate system',()=>{
  assert.equal(map.collider_coordinate_system.vertical_offset_applied,-11.976654);
  assert.ok(map.colliders.length>100);
  const first=map.colliders[0];
  assert.ok(Number.isFinite(first.min_y)&&Number.isFinite(first.max_y));
  assert.ok(first.max_y>first.min_y);
});

test('navigation clearance cache is separated for different custom tank footprints',()=>{
  const sharedMap=makeSyntheticMap({colliders:[{id:"cache_wall",category:"building",polygon:[[-5,5],[5,5],[5,7],[-5,7]],min_y:0,max_y:8,blocks_movement:true}]});
  const smallConfig={catalog:[{id:"SMALL",name:"Small",max_hp:500,visual:{length:3,width:2,height:1}}],lineup:["SMALL"]};
  const largeConfig={catalog:[{id:"LARGE",name:"Large",max_hp:500,visual:{length:12,width:7,height:2}}],lineup:["LARGE"]};
  const small=createBattle({seed:1,map:sharedMap,vehicleConfig:smallConfig});
  const large=createBattle({seed:1,map:sharedMap,vehicleConfig:largeConfig});
  const blocked=s=>s.map.navigation.blocked.reduce((sum,value)=>sum+value,0);
  assert.ok(blocked(large)>blocked(small));
});


test('agent map package includes terrain samples, static colliders and navigation occupancy',()=>{
  const state=createBattle({seed:63,map,vehicleConfig});
  const geometry=mapGeometryForAgents(state);
  assert.ok(geometry.heightmap&&geometry.heightmap.values.length===geometry.heightmap.width*geometry.heightmap.height);
  assert.ok(geometry.navigation_grid&&geometry.navigation_grid.blocked.length===geometry.navigation_grid.cols*geometry.navigation_grid.rows);
  assert.ok(geometry.colliders.length>100);
  assert.deepEqual(geometry.team_objectives,{'0':['A','B'],'1':['C','B']});
});

test('Rudniki baseline reaches both flanks and produces combat in a 120-second match',()=>{
  const state=createBattle({seed:41,map,vehicleConfig});
  for(let remaining=2400;remaining>0;){const frames=Math.min(1000,remaining);stepBattle(state,{},frames);remaining-=frames;}
  assert.equal(state.bases.find(base=>base.id==='A')?.owner,0);
  assert.equal(state.bases.find(base=>base.id==='C')?.owner,1);
  assert.ok(state.vehicles.reduce((sum,v)=>sum+v.shots,0)>0,'bots should fire after contact');
  assert.ok(state.events.some(event=>event.type==='hit'),'at least one shell should hit');
});


test('all Rudniki spawns are in navigation components connected to at least one base',()=>{
  const state=createBattle({seed:701,map,vehicleConfig});
  const grid=state.map.navigation;
  for(const vehicle of state.vehicles){
    const col=Math.floor((vehicle.x-grid.originX)/grid.cellSize);
    const row=Math.floor((vehicle.z-grid.originZ)/grid.cellSize);
    const index=row*grid.cols+col;
    assert.equal(grid.blocked[index],0,`${vehicle.id} spawned in a blocked cell`);
    const routes=state.bases.filter(base=>inspectNavigationPath(state,vehicle,base).reachable);
    assert.ok(routes.length>0,`${vehicle.id} spawned in an isolated component`);
  }
});

test('a full-match time limit is reported as truncated, not terminated',()=>{
  const shortMap={...makeSyntheticMap(),time_limit:30};
  const state=createBattle({seed:805,map:shortMap,vehicleConfig});
  const result=stepBattle(state,{A1:{throttle:0}},600);
  assert.equal(state.finish_reason,'time_limit');
  assert.equal(result.terminated,false);
  assert.equal(result.truncated,true);
});

test('team elimination is reported as terminated',()=>{
  const state=createBattle({seed:806,map:makeSyntheticMap(),vehicleConfig});
  for(const vehicle of state.vehicles)if(vehicle.team===1)vehicle.alive=false;
  const result=stepBattle(state,{A1:{throttle:0}},1);
  assert.equal(state.finish_reason,'team_eliminated');
  assert.equal(result.terminated,true);
  assert.equal(result.truncated,false);
});

test('custom vehicle can be marked as real data instead of a placeholder',()=>{
  const realConfig={catalog:[{id:'REAL-X',name:'Imported vehicle',placeholder:false,max_hp:900,max_range:40}],lineup:['REAL-X']};
  const state=createBattle({seed:807,map:makeSyntheticMap(),vehicleConfig:realConfig});
  assert.ok(state.vehicles.every(vehicle=>vehicle.placeholder===false));
  assert.ok(state.vehicles.every(vehicle=>vehicle.stats.max_range===40));
});

test('projectiles respect the configured maximum range',()=>{
  const shortRangeConfig={catalog:[{...vehicleConfig.catalog[1],id:'SHORT',placeholder:false,max_range:10}],lineup:['SHORT']};
  const state=createBattle({seed:808,map:makeSyntheticMap(),vehicleConfig:shortRangeConfig});
  const {a,b}=isolatePair(state);
  a.x=0;a.z=0;a.yaw=0;a.turret_yaw=0;a.gun_pitch=0;a.reload=0;
  b.x=0;b.z=20;b.yaw=Math.PI;b.hp=b.max_hp;
  stepBattle(state,{A1:{fire:true},B1:{throttle:0}},10);
  assert.equal(a.shots,1);
  assert.equal(b.hp,b.max_hp,'target beyond max_range must not be hit');
  assert.ok(state.events.some(event=>event.type==='projectile_end'&&event.entity_id==='A1'));
});

test('Rudniki baseline completes a 300-second headless match without persistent collision lockups',()=>{
  const state=createBattle({seed:701,map,vehicleConfig});
  for(let remaining=6000;remaining>0;){const frames=Math.min(1000,remaining);stepBattle(state,{},frames);remaining-=frames;}
  const collisions=state.events.filter(event=>event.type==='collision');
  const shots=state.vehicles.reduce((sum,vehicle)=>sum+vehicle.shots,0);
  const hits=state.vehicles.reduce((sum,vehicle)=>sum+vehicle.hits,0);
  assert.equal(state.ended,true);
  assert.equal(state.finish_reason,'time_limit');
  assert.ok(collisions.length<1000,`too many collision retries: ${collisions.length}`);
  assert.ok(shots>50,`bots failed to engage: ${shots} shots`);
  assert.ok(hits>20,`combat did not generate hits: ${hits}`);
  assert.ok(state.bases.some(base=>base.owner!==null),'teams did not capture any objective');
});

test('oriented hull footprint permits valid aligned poses near the PLAYZONE edge',()=>{
  const state=createBattle({seed:809,map:makeSyntheticMap(),vehicleConfig});
  const tank=state.vehicles.find(vehicle=>vehicle.id==='A1');
  // Keep one distant opponent alive so the match is not terminated before
  // the in-place rotation can be evaluated.
  for(const other of state.vehicles)if(other!==tank)other.alive=false;
  const opponent=state.vehicles.find(vehicle=>vehicle.id==='B1');
  opponent.alive=true;opponent.x=-40;opponent.z=40;
  tank.x=52;tank.z=0;tank.yaw=0;tank.speed=0;
  stepBattle(state,{A1:{throttle:0,turn:1}},20);
  assert.ok(tank.yaw>0.1,'valid in-place turn near boundary was incorrectly blocked');
  assert.ok(!state.events.some(event=>event.type==='collision'&&event.entity_id==='A1'&&event.kind==='playzone'));
});
