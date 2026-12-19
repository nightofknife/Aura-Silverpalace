import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { MeshBVH, acceleratedRaycast } from 'three-mesh-bvh';
import { gunzipSync, strFromU8 } from 'fflate';
import * as vault from './vaults.js';

const get = (id) => document.getElementById(id);
const modelTag = get('model-data');
const model = JSON.parse(modelTag.textContent);
modelTag.remove();
const groupNames = {
  SMRapidAscent: '快速上升', SMRapidDescent: '快速下降', duct: '管道',
  elevator_floor: '升降梯楼层', tram_station: '电车站', cable_car_station: '缆车站',
  SMHook: '固定点钩锁', SMFP: '线性钩锁', SMNP: '移动点候选',
  SMCrouchBox: '蹲伏通道候选', SMShortCrouchBox: '短通道候选', duct_spline_end: '管道曲线终点',
};
const stateNames = { config: '配置连接', geometry: '几何推算 · 待实测', observed: '实机已通过', unverified: '候选 · 连接待确认' };
const hookDirection = direction => direction === 'A_to_B' ? 'A → B' : 'B → A';
const nf = new Intl.NumberFormat('zh-CN');
const toView = ([x, y, z]) => new THREE.Vector3(x / 100, z / 100, -y / 100);
const toGame = ({ x, y, z }) => [x * 100, -z * 100, y * 100];
const gameString = (xyz) => xyz.map((value, i) => `${'XYZ'[i]} ${nf.format(Math.round(value))}`).join('  ');
const fileName = (path) => (path || '').split('/').at(-1);
const displayName = (obj) => groupNames[obj.kind] || '移动道具候选';
const expand = (b64) => gunzipSync(Uint8Array.fromBase64 ? Uint8Array.fromBase64(b64) : Uint8Array.from(atob(b64), (x) => x.charCodeAt(0)));
const decode = (b64, Type) => {
  const bytes = expand(b64);
  return new Type(bytes.buffer, bytes.byteOffset, bytes.byteLength / Type.BYTES_PER_ELEMENT);
};

const data = {
  gray: decode(model.collisionPositions, Float32Array), grayIndices: decode(model.collisionIndices, Uint32Array),
  walk: decode(model.navPositions, Float32Array), walkIndices: decode(model.navIndices, Uint32Array),
};
const reviewColors = { slab: '#e79558', air_wall: '#d599fe', vehicle_blocker: '#72a9ff' };
const reviewLayers = Object.entries(model.review).map(([key, layer]) => ({ key, count: layer.count,
  color: reviewColors[key], wires: decode(layer.wires, Float32Array) }));
delete model.review;
const slopeByFace = new Float32Array(data.walkIndices.length / 3);
const rampFaceList = [];
const rampIndices = [];
const slopeLimit = model.build.configured_agent?.slope_degrees ?? model.build.agent_assumptions.slope_degrees;
for (let i = 0; i < data.walkIndices.length; i += 3) {
  const a = data.walkIndices[i] * 3, b = data.walkIndices[i + 1] * 3, c = data.walkIndices[i + 2] * 3;
  const bx = data.walk[b]-data.walk[a], by = data.walk[b+1]-data.walk[a+1], bz = data.walk[b+2]-data.walk[a+2];
  const cx = data.walk[c]-data.walk[a], cy = data.walk[c+1]-data.walk[a+1], cz = data.walk[c+2]-data.walk[a+2];
  const slope = Math.atan2(Math.hypot(by*cz-bz*cy, bx*cy-by*cx), Math.abs(bz*cx-bx*cz)) * (180 / Math.PI);
  slopeByFace[i/3] = slope;
  if (slope >= 5 && slope <= slopeLimit) {
    rampFaceList.push(i/3);
    rampIndices.push(data.walkIndices[i],data.walkIndices[i+1],data.walkIndices[i+2]);
  }
}
data.rampIndices = Uint32Array.from(rampIndices);
Object.assign(model.collision, JSON.parse(strFromU8(expand(model.meshLookup))));
for (const key of ['collisionPositions', 'collisionIndices', 'navPositions', 'navIndices', 'meshLookup']) delete model[key];

const anchors = model.movement.anchors;
const crossings = model.vaults ? JSON.parse(strFromU8(expand(model.vaults))) : [];
delete model.vaults;
let filteredVaults = crossings;
const markers = model.movement.markers;
const nodes = model.movement.nodes;
const byId = new Map(markers.map((point) => [point.id, point]));
const links = markers.flatMap((point) => point.links);
const arrivals = new Map();
for (const link of links) {
  if (!arrivals.has(link.to)) arrivals.set(link.to, []);
  arrivals.get(link.to).push(link);
}
const entryColor = '#ffda76';
const arrivalColor = '#71effe';
const layers = { gray: true, walk: true, devices: true, destinations: true, routes: false, unverified: false, ramps: false };
layers.vaults = crossings.length > 0;
for (const { key } of reviewLayers) layers[key] = false;
const viewport = get('viewport');
const state = { isTop: false, selection: null, options: [], map: null };

function collisionPart(face) {
  const rows = model.collision.parts;
  let lower = 0;
  let upper = rows.length;
  while (lower < upper) {
    const mid = (lower + upper) >>> 1;
    if (face >= rows[mid][0]) lower = mid + 1;
    else upper = mid;
  }
  return rows[lower];
}

function initialFocus() {
  const buckets = new Map();
  const bin = ([x, , z]) => `${Math.floor(x / 140)},${Math.floor(z / 140)}`;
  const groupAt = (position) => {
    const key = bin(position);
    if (!buckets.has(key)) buckets.set(key, { count: 0, walkArea: 0, grayArea: 0, devices: 0, placements: new Set(), sum: [0, 0, 0] });
    return buckets.get(key);
  };
  for (const [positions, indices, isWalk] of [[data.walk, data.walkIndices, true], [data.gray, data.grayIndices, false]]) {
    let partIndex = 0;
    const step = Math.max(1, Math.floor(indices.length / 450000));
    for (let at = 0; at < indices.length; at += 3 * step) {
      const a = indices[at] * 3, b = indices[at + 1] * 3, c = indices[at + 2] * 3;
      const area = Math.abs((positions[b] - positions[a]) * (positions[c + 2] - positions[a + 2])
        - (positions[b + 2] - positions[a + 2]) * (positions[c] - positions[a])) / 2;
      if (area < .01) continue;
      const midpoint = [0, 1, 2].map((axis) => (positions[a + axis] + positions[b + axis] + positions[c + axis]) / 3);
      const group = groupAt(midpoint);
      if (isWalk) {
        group.count++;
        group.walkArea += area * step;
        midpoint.forEach((value, axis) => { group.sum[axis] += value; });
      } else {
        while (at / 3 >= model.collision.parts[partIndex][0]) partIndex++;
        group.grayArea += area * step;
        group.placements.add(model.collision.parts[partIndex][1]);
      }
    }
  }
  for (const marker of markers) {
    if (marker.state === 'unverified') continue;
    groupAt(toView(marker.xyz_cm).toArray()).devices++;
  }
  const score = (group) => Math.sqrt(Math.max(0, group.grayArea - group.walkArea)) + Math.sqrt(group.walkArea)
    + Math.sqrt(group.placements.size) * 28 + Math.sqrt(group.devices) * 8;
  const busiest = [...buckets.values()].filter((group) => group.count && group.grayArea && group.devices)
    .sort((a, b) => score(b) - score(a))[0];
  if (busiest?.count) return new THREE.Vector3(...busiest.sum.map((value) => value / busiest.count));
  return new THREE.Box3(...model.collision.bounds.map((value) => new THREE.Vector3(...value))).getCenter(new THREE.Vector3());
}

const focus = initialFocus();
const bounds = new THREE.Box3(...model.collision.bounds.map((values) => new THREE.Vector3(...values)));

function setDetailRows(title, entries) {
  placeInspector(state.selection?.type === 'vault');
  const target = get('inspect');
  const heading = document.createElement('p');
  heading.className = 'inspector-heading';
  heading.textContent = title;
  const details = document.createElement('dl');
  details.className = 'details';
  for (const [label, value, classes, tip] of entries) {
    if (!value && value !== 0) continue;
    const key = document.createElement('dt');
    key.textContent = label;
    const content = document.createElement('dd');
    content.textContent = value;
    if (classes) content.className = classes;
    if (tip) content.title = tip;
    details.append(key, content);
  }
  target.replaceChildren(heading, details);
  get('clear-selection').hidden = false;
}

function endpointName(point) {
  const parts = point.id.split(':');
  if (point.kind === 'SMFP' && point.direction) return `线性钩锁 ${parts[2]} · ${hookDirection(point.direction)}`;
  if (point.kind === 'elevator_floor') return `${parts[1]} 号梯 · ${point.floor_id} 层`;
  if (point.kind === 'tram_station' || point.kind === 'cable_car_station') return `${displayName(point)} ${parts[1]} 线 ${parts.at(-1)} 号站`;
  return `${displayName(point)} ${parts.filter((part) => /^\d+$/.test(part)).at(-1) || ''}`.trim();
}

function endpointRoles(link) {
  if (link.kind === 'SMHook') return ['起钩站位', '补偿后落脚', link.client ?
    `PC ${link.client} 验证了该站位。连线只示意方向。` : '按下层站位估算，待现场确认瞄准与通行。'];
  if (link.kind === 'SMFP') return ['出发站位', '落脚位置', link.client ?
    `PC ${link.client}。站位与落脚按实测脚底投影，曲线为索线。` : '按出口方向和地形推算，未确认当前可用。'];
  if (link.kind === 'elevator') return ['上梯楼层参考', '目标楼层停靠点', '从同一梯厢的楼层配置换算。两端采用梯厢的停靠坐标。'];
  if (link.kind === 'tram' || link.kind === 'cable_car') return ['上车站停靠点', '下车站停靠点', '从班次表和样条上的站位换算。两端采用载具的到站坐标。'];
  if (link.kind === 'duct_spline') return ['管道互动点', '管道样条终点', '管口坐标与样条起点匹配。实际出口需进游戏核对。'];
  return ['互动触发点', '配置目标点', '读取移动配置的 TriggerLocation 与 TargetLocation。'];
}

function actionButton(text, callback, className) {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = text;
  if (className) button.className = className;
  button.addEventListener('click', callback);
  return button;
}

function deviceDetails({ point, link, endpoint }) {
  if (!link) {
    const desired = point.fields?.SMHook_DesiredLocation;
    const hookable = point.fields?.SMHook_HookableLocation;
    const splineEnd = point.end_xyz_cm;
    setDetailRows(endpointName(point), [
      ['对象 ID', point.id, 'measure'],
      ['候选坐标', `${gameString(point.xyz_cm)} cm`, 'measure entry-value'],
      ['移动后位置', '待确认'],
      ['钩挂坐标', hookable && `${gameString(hookable)} cm`, 'measure'],
      ['配置期望点', desired && `${gameString(desired)} cm`, 'measure'],
      ['目标引用 ID', point.unresolved_target_id, 'measure'],
      ['样条终点参考', splineEnd && `${gameString(splineEnd)} cm`, 'measure'],
      ['样条起点偏差', point.entry_alignment_cm == null ? '' : `${(point.entry_alignment_cm / 100).toFixed(1)} m`],
      ['来源', fileName(point.source), 'measure', point.source],
    ]);
    return;
  }
  const from = nodes[link.from];
  const to = nodes[link.to];
  const [entryLabel, exitLabel, basis] = endpointRoles(link);
  const delta = (to.xyz_cm[2] - from.xyz_cm[2]) / 100;
  const interaction = from.conditions?.interacting_entity_id || from.interacting_object_id;
  setDetailRows(endpointName(point), [
    ['选中位置', endpoint === 'arrival' ? exitLabel : entryLabel],
    ['出发 ID', from.id, 'measure'],
    [entryLabel, `${gameString(from.xyz_cm)} cm`, 'measure entry-value'],
    ['镜头瞄准', link.aim && `${gameString(link.aim)} cm`, 'measure'],
    ['配置目标', link.target && `${gameString(link.target)} cm`, 'measure'],
    ['停点补偿', link.offset && `类型 3 · 沿站位指向目标的水平方向前移 ${link.offset} cm`],
    ['滑行方向', link.rail && hookDirection(link.direction)],
    ['触发至停稳', link.aim && `${link.client ? '实测' : '预计'} ${link.seconds.toFixed(2)} 秒`],
    ['目标 ID', to.id, 'measure'],
    [exitLabel, `${gameString(to.xyz_cm)} cm`, 'measure arrival-value'],
    ['高度差', `${delta > 0 ? '+' : ''}${delta.toFixed(2)} m`, 'measure'],
    ['互动 ID', interaction, 'measure'],
    ['呼梯互动 ID', from.floor_call_interaction_id || '', 'measure'],
    ['梯厢互动 ID', link.cabin_interaction_id || '', 'measure'],
    ['到站间隔', link.arrival_to_arrival_seconds === undefined ? '' : `${link.arrival_to_arrival_seconds.toFixed(1)} 秒`],
    ['步行网格接入', link.aim ? `${from.surface} → ${to.surface}` :
      [from, to].map((node) => anchors[node.id] ? `偏移 ${Math.round(anchors[node.id].offset_cm)} cm` : '未定位').join(' → '), 'measure'],
    ['证据', `${stateNames[link.state]}。${basis}`],
    ['来源', fileName(link.source), 'measure', link.source],
  ]);
  const actions = document.createElement('div');
  actions.className = 'endpoint-actions';
  actions.append(
    actionButton('定位起点', () => selectTarget(from, true, link, 'entry')),
    actionButton('定位终点', () => selectTarget(to, true, link, 'arrival')),
    actionButton('查看两端', () => {
      const start = toView(from.xyz_cm);
      const end = toView(to.xyz_cm);
      state.map.lookAt(start.clone().lerp(end, .5), Math.min(7300, Math.max(35, start.distanceTo(end) * 1.8)), state.isTop);
    }),
  );
  get('inspect').insertBefore(actions, get('inspect').querySelector('.details'));
  const choices = endpoint === 'arrival' ? arrivals.get(point.id) : byId.get(point.id)?.links;
  if (choices?.length > 1) {
    const container = document.createElement('div');
    container.className = 'destinations';
    for (const option of choices) {
      const label = endpoint === 'arrival' ? `来自 ${endpointName(nodes[option.from])}` : `前往 ${endpointName(nodes[option.to])}`;
      const button = actionButton(label, () => selectTarget(point, false, option, endpoint), 'link-button');
      button.setAttribute('aria-pressed', String(option === link));
      container.append(button);
    }
    get('inspect').append(container);
  }
  if (endpoint === 'arrival' && byId.get(point.id)?.links.length) actions.append(actionButton('查看从这里出发', () => selectTarget(point, false)));
  if (endpoint === 'entry' && arrivals.has(point.id)) actions.append(actionButton('查看从哪里到达', () => selectTarget(point, false, arrivals.get(point.id)[0], 'arrival')));
}

function selectTarget(point, center = true, link = byId.get(point?.id)?.links[0], endpoint = 'entry') {
  if (!point) return;
  state.selection = { type: 'device', point, link, endpoint, position: toView(point.xyz_cm) };
  deviceDetails(state.selection);
  state.map.showSelection(state.selection);
  if (center) state.map.lookAt(state.selection.position, 73, state.isTop);
  renderList();
}

function inspectSurface(pick) {
  state.selection = pick;
  state.map.showSelection(pick);
  const coords = `${gameString(toGame(pick.position))} cm`;
  if (pick.type === 'walk') {
    const { height_m, radius_m, max_step_m } = model.build.agent_assumptions;
    const slope = slopeByFace[pick.faceIndex];
    setDetailRows('可步行面', [
      ['UE 坐标', coords, 'measure'], ['来源', '主世界离线 Detour 网格'],
      ['该面坡度', slope === undefined ? '' : `${slope.toFixed(1)}°`, 'measure'],
      ['烘焙设置', `坡度 ${slopeLimit}° · 高 ${height_m} m · 半径 ${radius_m} m · 台阶 ${max_step_m} m`],
      ['验证状态', '离线重建，待游戏内确认'],
    ]);
  } else {
    const part = collisionPart(pick.faceIndex);
    if (!part) return;
    const [, , scene, mesh, component, instance, kind, primitive] = part;
    setDetailRows('碰撞灰盒', [
      ['UE 坐标', coords, 'measure'], ['碰撞形式', `${kind} · ${primitive}`, 'measure'],
      ['组件', component, 'measure'], ['实例', instance, 'measure'],
      ['显示说明', primitive === 'SimplifiedCollision' ? '灰盒预览已简化。步行网格使用原始碰撞。' : ''],
      ['碰撞网格', fileName(model.collision.sources[mesh]), 'measure', model.collision.sources[mesh]],
      ['所在分块', fileName(model.collision.sources[scene]), 'measure', model.collision.sources[scene]],
    ]);
  }
  renderList();
}

function clearSelection() {
  state.selection = null;
  placeInspector(false);
  const hint = document.createElement('p');
  hint.className = 'hint';
  hint.textContent = '点选黄色互动点或青色终点，查看两端坐标、移动方向和数据来源。';
  get('inspect').replaceChildren(hint);
  get('clear-selection').hidden = true;
  state.map.showSelection(null);
  renderList();
}

function visibleOptions() {
  const text = get('search').value.trim().toLowerCase();
  const kind = get('category').value;
  return markers.filter((point) => (layers.unverified || point.state !== 'unverified')
    && (kind === 'all' || point.kind === kind)
    && (!text || `${endpointName(point)} ${point.id} ${point.source ?? ''} ${point.region_id ?? ''} ${point.unresolved_target_id ?? ''} ${point.links.map((link) => link.to).join(' ')}`.toLowerCase().includes(text)));
}

function visibleArrivals(options) {
  const seen = new Set();
  return options.flatMap((point) => point.links.filter((link) => {
    if (seen.has(link.to)) return false;
    seen.add(link.to);
    return true;
  }));
}

const markerRank = new Map(markers.map((point) => [point.id, toView(point.xyz_cm).distanceToSquared(focus)]));
function renderList() {
  const container = get('results');
  const scroll = container.scrollTop;
  get('result-count').textContent = `${nf.format(state.options.length)} 个`;
  if (!state.options.length) {
    const empty = document.createElement('p');
    empty.className = 'hint';
    empty.textContent = '当前筛选没有匹配的道具。';
    container.replaceChildren(empty);
    return;
  }
  const list = document.createDocumentFragment();
  for (const point of state.options) {
    const button = document.createElement('button');
    button.className = 'result';
    button.classList.toggle('selected', point.id === state.selection?.point?.id);
    button.type = 'button';
    button.dataset.device = point.id;
    button.title = point.id;
    const name = document.createElement('span');
    name.className = 'result-type';
    name.textContent = point.direction && point.kind === 'SMFP' ?
      `${displayName(point)} ${hookDirection(point.direction)}` : displayName(point);
    const caption = document.createElement('span');
    caption.className = 'result-id';
    caption.textContent = point.id.split(':').filter((part) => /^\d+$/.test(part)).at(-1) || point.id;
    button.append(name, caption);
    list.append(button);
  }
  container.replaceChildren(list);
  container.scrollTop = scroll;
}

function updateFilter() {
  state.options = visibleOptions().sort((a, b) => markerRank.get(a.id) - markerRank.get(b.id));
  state.map?.updateLayers(layers, state.options);
  renderList();
}

function chosen(point, recenter) {
  if (!layers.devices) {
    layers.devices = true;
    get('layer-devices').checked = true;
    state.map.updateLayers(layers, state.options);
  }
  selectTarget(point, recenter);
}

function choosePick(value) {
  if (value?.type === 'vault') selectVault(value.row, false);
  else if (value?.endpoint === 'arrival') selectTarget(value.point, false, value.link, 'arrival');
  else if (value?.type === 'device') chosen(value.point, false);
  else if (value) inspectSurface(value);
  else clearSelection();
}

function placeInspector(showVault) {
  const inspector = get('inspect').closest('.inspector');
  inspector.classList.toggle('vault-details', showVault);
  if (showVault) get('vault-control').append(inspector);
  else document.querySelector('.coverage').before(inspector);
}

function selectVault(row, center) {
  if (!row) return;
  const position = vault.midpoint(row);
  state.selection = { type: 'vault', row, position };
  const upTo = (v, max) => (v >= max ? '≥ ' : '') + v + ' cm';
  setDetailRows(vault.names[row.category] + ' · ' + row.id, [
    ['几何判断', vault.profile(row) + ' · 双向均待实测'],
    ['高出低侧', row.height_cm + ' cm'],
    ['障碍厚度', row.thickness_cm === null ? '台面边缘' : row.thickness_cm + ' cm'],
    ['水平跨度', row.span_cm + ' cm'],
    ['上方净空', upTo(row.clearance_cm, 400)],
    ['A 侧余量', upTo(row.a.room_cm, 500)], ['B 侧余量', upTo(row.b.room_cm, 500)],
    ['A 端脚底', gameString(row.a.feet_cm), 'measure entry-value'],
    ['B 端脚底', gameString(row.b.feet_cm), 'measure arrival-value'],
    ['导航面', row.a.surface + ' ↔ ' + row.b.surface, 'measure'],
    ['方向编号', row.ab + ' / ' + row.ba, 'measure'],
    ['碰撞模型', row.source, 'measure'],
    ['说明', '粉色弧线为示意。尺寸按碰撞估算，实际动作和通行方向未知。'],
  ]);
  state.map.showSelection(state.selection);
  if (center) state.map.lookAt(position, Math.max(8, row.span_cm * .027), state.isTop);
  renderList();
}

function installVaults() {
  if (!crossings.length) return;
  get('vault-control').hidden = false;
  const category = get('vault-category'), profile = get('vault-profile'), search = get('vault-search');
  const update = () => {
    const term = search.value.trim().toLowerCase();
    filteredVaults = crossings.filter(row =>
      (category.value === 'all' || row.category === category.value) &&
      (profile.value === 'all' || row.profile === profile.value) &&
      (!term || [row.ab, row.ba, row.source, vault.names[row.category]].some(s => s.toLowerCase().includes(term))));
    get('vault-count').textContent = nf.format(filteredVaults.length) + ' 处';
    get('vault-focus').disabled = get('vault-next').disabled = !filteredVaults.length;
    get('vault-options').hidden = !layers.vaults;
    if (state.selection?.type === 'vault' && (!layers.vaults || !filteredVaults.includes(state.selection.row))) clearSelection();
    state.map.updateLayers(layers, state.options);
  };
  get('layer-vaults').addEventListener('change', event => { layers.vaults = event.target.checked; update(); });
  category.addEventListener('change', update);
  profile.addEventListener('change', update);
  search.addEventListener('input', update);
  const nearest = () => {
    const origin = state.map.center();
    let found, best = Infinity;
    for (const row of filteredVaults) {
      const d = vault.midpoint(row).distanceToSquared(origin);
      if (d < best) { found = row; best = d; }
    }
    selectVault(found, true);
  };
  search.addEventListener('keydown', e => { if (e.key === 'Enter') nearest(); });
  get('vault-focus').addEventListener('click', nearest);
  get('vault-next').addEventListener('click', () => {
    const index = filteredVaults.indexOf(state.selection?.row);
    selectVault(filteredVaults[(index + 1) % filteredVaults.length], true);
  });
  update();
}

function splinePositions(link) {
  if (!link.controlPoints?.length || !link.splineTransform) return null;
  const [rotation, translation, scale] = link.splineTransform;
  const q = new THREE.Quaternion(...rotation);
  const shift = new THREE.Vector3(...translation);
  const dilation = new THREE.Vector3(...scale);
  const toWorld = (point) => toView(new THREE.Vector3(...point).multiply(dilation).applyQuaternion(q).add(shift).toArray());
  const ordered = link.controlPoints;
  const result = [toWorld(ordered[0].position)];
  for (let i = 0; i + 1 < ordered.length; i++) {
    const a = ordered[i];
    const b = ordered[i + 1];
    const width = b.input - a.input;
    for (let sample = 1; sample <= 8; sample++) {
      const t = sample / 8;
      const t2 = t * t;
      const t3 = t2 * t;
      const point = a.position.map((v, j) => a.mode?.includes('Constant') ? (sample === 8 ? b.position[j] : v)
        : (a.mode?.includes('Linear') || !a.leave || !b.arrive) ? v + t * (b.position[j] - v)
        : (2 * t3 - 3 * t2 + 1) * v + (t3 - 2 * t2 + t) * width * a.leave[j]
          + (-2 * t3 + 3 * t2) * b.position[j] + (t3 - t2) * width * b.arrive[j]);
      result.push(toWorld(point));
    }
  }
  return result;
}

function routePositions(link, detailed) {
  const start = toView(nodes[link.from].xyz_cm);
  const end = toView(nodes[link.to].xyz_cm);
  if (link.rail) return [start, ...link.rail.map(toView), end];
  if (link.kind === 'SMHook') return [start, toView(link.aim), toView(link.target), end];
  const spline = detailed && splinePositions(link);
  return spline ? [start, ...spline, end] : [start, end];
}

function pathArrow(points) {
  const lengths = points.slice(1).map((point, i) => point.distanceTo(points[i]));
  const length = lengths.reduce((sum, segment) => sum + segment, 0);
  if (length < .02) return null;
  let distance = length * .68;
  for (const [i, segment] of lengths.entries()) {
    if (!segment || distance > segment) { distance -= segment; continue; }
    return {
      tip: points[i].clone().lerp(points[i + 1], distance / segment),
      forward: points[i + 1].clone().sub(points[i]).normalize(),
      size: Math.min(length * .16, 5),
    };
  }
  return null;
}

function routeGeometry(routes, detailed) {
  const vertices = [];
  const segment = (a, b) => vertices.push(...a.toArray(), ...b.toArray());
  for (const link of routes) {
    const points = routePositions(link, detailed);
    if (!detailed) for (let i = 1; i < points.length; i++) segment(points[i-1], points[i]);
    const arrow = pathArrow(points);
    if (!arrow) continue;
    const { tip, forward, size } = arrow;
    const axis = Math.abs(forward.y) > .85 ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0);
    const right = new THREE.Vector3().crossVectors(forward, axis).normalize();
    const up = new THREE.Vector3().crossVectors(forward, right);
    const base = tip.clone().addScaledVector(forward, -size);
    for (const normal of [right, up]) {
      segment(tip, base.clone().addScaledVector(normal, size * .48));
      segment(tip, base.clone().addScaledVector(normal, -size * .48));
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
  return geometry;
}

function makeGeometry(positions, indices) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geometry.setIndex(new THREE.BufferAttribute(indices, 1));
  geometry.computeBoundingSphere();
  return geometry;
}

class WorldMap {
  constructor() {
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color('#151c19');
    this.scene.fog = new THREE.FogExp2('#151c19', 0.00023);
    this.camera = new THREE.PerspectiveCamera(47, 1, .25, 24000);
    this.camera.position.set(320, 450, 360);
    this.renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.65));
    this.renderer.domElement.setAttribute('aria-label', '可交互灰盒地图');
    this.renderer.domElement.tabIndex = 0;
    viewport.replaceChildren(this.renderer.domElement);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.minDistance = 6;
    this.controls.maxDistance = 7300;
    this.controls.maxPolarAngle = Math.PI * .89;
    this.controls.enableDamping = true;
    this.ray = new THREE.Raycaster();
    this.pointer = new THREE.Vector2();

    const light = new THREE.DirectionalLight('#f3f1df', 2.05);
    light.position.set(-700, 1300, 430);
    this.scene.add(light, new THREE.HemisphereLight('#d3e4dd', '#5f6656', 1.7));
    const grayGeometry = makeGeometry(data.gray, data.grayIndices);
    grayGeometry.boundsTree = new MeshBVH(grayGeometry, { indirect: true });
    this.gray = new THREE.Mesh(grayGeometry, new THREE.MeshLambertMaterial({ color: '#86928f', side: THREE.DoubleSide, flatShading: true }));
    this.gray.raycast = acceleratedRaycast;
    this.walk = new THREE.Mesh(makeGeometry(data.walk, data.walkIndices), new THREE.MeshBasicMaterial({ color: '#5bd581', side: THREE.DoubleSide,
      transparent: true, opacity: .68, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -3, polygonOffsetUnits: -3 }));
    this.walk.geometry.boundsTree = new MeshBVH(this.walk.geometry, { indirect: true });
    this.walk.raycast = acceleratedRaycast;
    this.ramps = new THREE.Mesh(makeGeometry(data.walk, data.rampIndices), new THREE.MeshBasicMaterial({ color: '#91f4bc', side: THREE.DoubleSide,
      transparent: true, opacity: .87, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4 }));
    this.ramps.geometry.boundsTree = new MeshBVH(this.ramps.geometry, { indirect: true });
    this.ramps.raycast = acceleratedRaycast;
    this.ramps.position.y = .065;
    this.ramps.renderOrder = 3;
    this.ramps.visible = false;
    this.review = new Map(reviewLayers.map(({ key, color, wires }) => {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.BufferAttribute(wires, 3));
      const edges = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ color, transparent: true, opacity: .78 }));
      edges.visible = false;
      return [key, edges];
    }));
    this.ray.firstHitOnly = true;
    this.walk.position.y = .045;
    this.walk.renderOrder = 2;
    const grid = new THREE.GridHelper(4000, 80, '#44584b', '#26372e');
    grid.material.transparent = true;
    grid.material.opacity = .65;
    grid.position.copy(bounds.getCenter(new THREE.Vector3()));
    grid.position.y = bounds.min.y - 4;
    this.scene.add(this.gray, this.walk, this.ramps, ...this.review.values(), grid);

    this.markers = new THREE.InstancedMesh(new THREE.OctahedronGeometry(1, 0), new THREE.MeshBasicMaterial({ color: '#ffffff' }), Math.max(1, markers.length));
    this.markers.count = 0;
    this.markers.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.markers.frustumCulled = false;
    this.markers.renderOrder = 3;
    this.destinations = new THREE.InstancedMesh(new THREE.TorusGeometry(1, .17, 6, 16),
      new THREE.MeshBasicMaterial({ color: arrivalColor }), Math.max(1, arrivals.size));
    this.destinations.count = 0;
    this.destinations.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.destinations.frustumCulled = false;
    this.destinations.renderOrder = 4;
    this.destinationsOrientation = new THREE.Quaternion();
    this.allPaths = new THREE.LineSegments(new THREE.BufferGeometry(),
      new THREE.LineBasicMaterial({ color: '#bdeff2', transparent: true, opacity: .53, depthWrite: false }));
    this.allPaths.renderOrder = 5;
    this.allPaths.visible = false;
    this.ring = new THREE.Mesh(new THREE.RingGeometry(.72, 1.0, 28),
      new THREE.MeshBasicMaterial({ color: '#ffdd83', side: THREE.DoubleSide, depthTest: false, depthWrite: false, transparent: true }));
    this.ring.rotation.x = -Math.PI / 2;
    this.ring.visible = false;
    this.ring.renderOrder = 9;
    this.paths = new THREE.Group();
    this.vaults = new vault.VaultLines(this.scene);
    this.scene.add(this.markers, this.destinations, this.allPaths, this.ring, this.paths);
    this.dummy = new THREE.Object3D();
    this.points = [];
    this.targets = [];
    this.layerState = layers;
    this.dirtyMarkers = true;
    this.scale = 0;
    this.moveTarget = null;
    this.moveCamera = null;
    this.controls.addEventListener('start', () => { this.moveTarget = this.moveCamera = null; });
    this.renderer.domElement.addEventListener('pointerdown', (event) => {
      this.pressed = [event.clientX, event.clientY];
    });
    this.renderer.domElement.addEventListener('click', (event) => {
      if (!this.pressed || Math.hypot(event.clientX - this.pressed[0], event.clientY - this.pressed[1]) > 6) return;
      choosePick(this.pick(event));
    });
    this.renderer.domElement.addEventListener('pointermove', (event) => { this.hover = event; });
    this.renderer.domElement.addEventListener('pointerleave', () => {
      this.hover = null;
      get('pointer-position').textContent = '';
    });
    new ResizeObserver(() => this.resize()).observe(viewport);
    this.resize();
    this.lookAt(focus, 295, false, true);
    this.renderer.setAnimationLoop((time) => this.render(time));
  }

  resize() {
    const { width, height } = viewport.getBoundingClientRect();
    if (!width || !height) return;
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
  }

  lookAt(target, distance, top, immediate = false) {
    this.controls.enableRotate = !top;
    const direction = top ? new THREE.Vector3(0, 1, .001) : new THREE.Vector3(1.03, .94, 1.22);
    direction.normalize().multiplyScalar(distance);
    this.moveTarget = target.clone();
    this.moveCamera = target.clone().add(direction);
    if (immediate) this.moveStep(1);
  }

  moveStep(rate) {
    if (!this.moveCamera) return;
    this.camera.position.lerp(this.moveCamera, rate);
    this.controls.target.lerp(this.moveTarget, rate);
    if (this.camera.position.distanceTo(this.moveCamera) < .05) this.moveTarget = this.moveCamera = null;
  }

  zoomDistance() { return this.camera.position.distanceTo(this.controls.target); }
  center() { return this.controls.target.clone(); }

  updateLayers(next, options) {
    this.layerState = { ...next };
    this.gray.visible = next.gray;
    this.walk.visible = next.walk;
    this.ramps.visible = next.ramps;
    for (const [key, edges] of this.review) edges.visible = next[key];
    this.markers.visible = next.devices;
    this.destinations.visible = next.destinations;
    this.vaults.set(filteredVaults, next.vaults);
    this.paths.visible = this.selection?.type === 'vault' ? next.vaults : next.devices || next.destinations || next.routes;
    this.allPaths.visible = next.routes;
    if (next.routes) {
      this.allPaths.geometry.dispose();
      this.allPaths.geometry = routeGeometry(options.flatMap((point) => point.links), false);
    }
    this.points = options;
    this.markers.count = options.length;
    this.targets = visibleArrivals(options);
    this.destinations.count = this.targets.length;
    this.dirtyMarkers = true;
  }

  updateMarkers() {
    const scale = THREE.MathUtils.clamp(this.zoomDistance() * .0036, .45, 11);
    const resize = this.dirtyMarkers || Math.abs(this.scale - scale) >= .05;
    const rotate = 1 - Math.abs(this.destinationsOrientation.dot(this.camera.quaternion)) > .000001;
    if (!resize && !rotate) return;
    this.scale = scale;
    this.dirtyMarkers = false;
    if (resize) {
      this.dummy.rotation.set(0, Math.PI / 4, 0);
      for (const [i, point] of this.points.entries()) {
        const size = scale * (point.state === 'unverified' ? .59 : point.state === 'geometry' ? .79 : 1);
        this.dummy.position.copy(toView(point.xyz_cm));
        this.dummy.position.y += size * .85;
        this.dummy.scale.set(size, size * 1.5, size);
        this.dummy.updateMatrix();
        this.markers.setMatrixAt(i, this.dummy.matrix);
        this.markers.setColorAt(i, new THREE.Color(point.state === 'unverified' ? '#a58a51' : point.state === 'geometry' ? '#ddb665' : entryColor));
      }
      this.markers.instanceMatrix.needsUpdate = true;
      if (this.markers.instanceColor) this.markers.instanceColor.needsUpdate = true;
      if (this.points.length) this.markers.computeBoundingSphere();
    }
    this.destinationsOrientation.copy(this.camera.quaternion);
    this.dummy.quaternion.copy(this.destinationsOrientation);
    this.dummy.scale.setScalar(scale * 1.42);
    for (const [i, link] of this.targets.entries()) {
      this.dummy.position.copy(toView(nodes[link.to].xyz_cm));
      this.dummy.position.y += scale * .85;
      this.dummy.updateMatrix();
      this.destinations.setMatrixAt(i, this.dummy.matrix);
    }
    this.destinations.instanceMatrix.needsUpdate = true;
    if (this.targets.length) this.destinations.computeBoundingSphere();
  }

  pick(event, markerOnly = false) {
    const box = viewport.getBoundingClientRect();
    this.pointer.set(2 * (event.clientX - box.left) / box.width - 1, 1 - 2 * (event.clientY - box.top) / box.height);
    this.ray.setFromCamera(this.pointer, this.camera);
    const device = this.layerState.devices && this.points.length ? this.ray.intersectObject(this.markers, false)[0] : null;
    const arrival = this.layerState.destinations && this.targets.length ? this.ray.intersectObject(this.destinations, false)[0] : null;
    const collision = this.layerState.gray ? this.ray.intersectObject(this.gray, false)[0] : null;
    if (arrival && (!device || arrival.distance < device.distance) && (!collision || arrival.distance <= collision.distance + this.scale * 2.2)) {
      const link = this.targets[arrival.instanceId];
      return { type: 'device', point: nodes[link.to], position: arrival.point, endpoint: 'arrival', link };
    }
    if (device && (!collision || device.distance <= collision.distance + this.scale * 2.2)) {
      return { type: 'device', point: this.points[device.instanceId], position: device.point };
    }
    if (markerOnly) return null;
    const crossing = this.vaults.pick(this.ray, this.zoomDistance(), collision);
    if (crossing) return crossing;
    const walkable = this.layerState.walk ? this.walk : this.layerState.ramps ? this.ramps : null;
    const walk = walkable ? this.ray.intersectObject(walkable, false)[0] : null;
    if (walk && (!collision || walk.distance <= collision.distance + .26)) {
      return { type: 'walk', position: walk.point, faceIndex: walkable === this.ramps ? rampFaceList[walk.faceIndex] : walk.faceIndex };
    }
    return collision ? { type: 'gray', position: collision.point, faceIndex: collision.faceIndex } : null;
  }

  showSelection(selection) {
    this.selection = selection;
    this.ring.visible = Boolean(selection) && selection.type !== 'vault';
    this.paths.visible = selection?.type === 'vault' ? layers.vaults : layers.devices || layers.destinations || layers.routes;
    if (selection) this.ring.position.copy(selection.position).add(new THREE.Vector3(0, .11, 0));
    this.ring.material.color.set(selection?.type === 'walk' ? '#9cf4b7' : selection?.endpoint === 'arrival' ? arrivalColor : entryColor);
    for (const child of [...this.paths.children]) {
      this.paths.remove(child);
      child.geometry.dispose();
      child.material.dispose();
    }
    if (selection?.type === 'vault') return vault.highlight(this.paths, selection.row);
    if (!selection?.link) return;
    const steps = routePositions(selection.link, true);
    const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(steps),
      new THREE.LineDashedMaterial({ color: '#d6f8ff', dashSize: 2.5, gapSize: 1.2, depthTest: false, depthWrite: false, transparent: true, opacity: .95 }));
    line.renderOrder = 8;
    line.computeLineDistances();
    const arrow = new THREE.LineSegments(routeGeometry([selection.link], true),
      new THREE.LineBasicMaterial({ color: arrivalColor, depthTest: false, depthWrite: false, transparent: true }));
    arrow.renderOrder = 9;
    const pin = (geometry, color, position) => {
      const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ color, depthTest: false, depthWrite: false, transparent: true }));
      mesh.position.copy(position);
      mesh.userData.worldY = position.y;
      mesh.renderOrder = 10;
      mesh.visible = false;
      return mesh;
    };
    this.entryPin = pin(new THREE.OctahedronGeometry(1, 0), entryColor, steps[0]);
    this.arrivalPin = pin(new THREE.TorusGeometry(1.42, .17, 6, 16), arrivalColor, steps.at(-1));
    this.paths.add(line, arrow, this.entryPin, this.arrivalPin);
  }

  positionLabel() {
    const label = get('selection-label');
    const point = this.selection?.point;
    if (!point) { label.hidden = true; return; }
    const marker = toView(point.xyz_cm);
    marker.y += 2.9 * this.scale;
    const projected = marker.project(this.camera);
    label.hidden = !(projected.z > -1 && projected.z < 1 && Math.abs(projected.x) < .9 && Math.abs(projected.y) < .9);
    if (label.hidden) return;
    label.style.left = `${50 * (1 + projected.x)}%`;
    label.style.top = `${50 * (1 - projected.y)}%`;
    label.classList.toggle('label-left', projected.x > .5);
    label.textContent = `${this.selection.endpoint === 'arrival' ? '终点' : '起点'} · ${endpointName(point)}`;
  }

  render(time) {
    this.moveStep(.19);
    this.controls.update();
    this.updateMarkers();
    if (this.selection) this.ring.scale.setScalar(Math.max(1.4, this.scale * 1.7));
    if (this.selection?.link) {
      for (const [pin, visible] of [[this.entryPin, this.layerState.devices], [this.arrivalPin, this.layerState.destinations]]) {
        pin.visible = visible;
        pin.position.y = pin.userData.worldY + this.scale * .85;
        pin.scale.setScalar(this.scale * 1.1);
      }
      this.arrivalPin.quaternion.copy(this.camera.quaternion);
    }
    this.renderer.render(this.scene, this.camera);
    this.positionLabel();
    if (this.hover && time - (this.lastPointer || 0) > 120) {
      const pick = this.pick(this.hover);
      if (pick) get('pointer-position').textContent = `${gameString(pick.type === 'device' ? pick.point.xyz_cm : toGame(pick.position))} cm`;
      else get('pointer-position').textContent = '';
      this.renderer.domElement.style.cursor = ['device', 'vault'].includes(pick?.type) ? 'pointer' : 'grab';
      this.lastPointer = time;
    }
  }
}

class PlanMap {
  constructor() {
    this.canvas = document.createElement('canvas');
    this.canvas.setAttribute('aria-label', '可交互灰盒俯视图');
    this.ctx = this.canvas.getContext('2d');
    if (!this.ctx) throw new Error('Canvas rendering unavailable');
    viewport.replaceChildren(this.canvas);
    this.target = focus.clone();
    this.distance = 295;
    this.points = [];
    this.targets = [];
    this.layerState = layers;
    new ResizeObserver(() => this.resize()).observe(viewport);
    this.canvas.addEventListener('contextmenu', (event) => event.preventDefault());
    this.canvas.addEventListener('pointerdown', (event) => {
      this.drag = { x: event.clientX, y: event.clientY, moved: false };
      this.canvas.setPointerCapture(event.pointerId);
    });
    this.canvas.addEventListener('pointermove', (event) => {
      if (!this.drag) return;
      const x = event.clientX - this.drag.x;
      const y = event.clientY - this.drag.y;
      if (Math.abs(x) + Math.abs(y) < 2) return;
      this.target.x -= x / this.zoom();
      this.target.z -= y / this.zoom();
      this.drag = { x: event.clientX, y: event.clientY, moved: true };
      this.draw();
    });
    this.canvas.addEventListener('pointerup', (event) => {
      if (this.drag && !this.drag.moved) choosePick(this.pick(event));
      this.drag = null;
    });
    this.canvas.addEventListener('pointercancel', () => { this.drag = null; });
    this.canvas.addEventListener('wheel', (event) => {
      event.preventDefault();
      this.distance = THREE.MathUtils.clamp(this.distance * Math.exp(event.deltaY * .0014), 8, 7400);
      this.draw();
    }, { passive: false });
    this.resize();
  }

  resize() {
    this.width = viewport.clientWidth || 1;
    this.height = viewport.clientHeight || 1;
    const density = Math.min(window.devicePixelRatio || 1, 1.5);
    this.canvas.width = Math.round(this.width * density);
    this.canvas.height = Math.round(this.height * density);
    this.ctx.setTransform(density, 0, 0, density, 0, 0);
    this.draw();
  }

  zoom() { return this.height / (this.distance * .89); }
  center() { return this.target.clone(); }
  zoomDistance() { return this.distance; }

  lookAt(target, distance) {
    this.target = target.clone();
    this.distance = distance;
    this.draw();
  }

  updateLayers(next, options) {
    this.layerState = { ...next };
    this.points = options;
    this.targets = visibleArrivals(options);
    this.draw();
  }

  showSelection(selection) {
    this.selection = selection;
    this.draw();
  }

  project(world) {
    const zoom = this.zoom();
    return [this.width / 2 + (world.x - this.target.x) * zoom, this.height / 2 + (world.z - this.target.z) * zoom];
  }

  triangles(points, indices, color) {
    const { width, height, ctx } = this;
    const zoom = this.zoom();
    const ox = width / 2 - this.target.x * zoom;
    const oy = height / 2 - this.target.z * zoom;
    ctx.fillStyle = color;
    ctx.beginPath();
    let pending = 0;
    for (let i = 0; i < indices.length; i += 3) {
      const a = indices[i] * 3;
      const b = indices[i + 1] * 3;
      const c = indices[i + 2] * 3;
      const x1 = ox + points[a] * zoom, x2 = ox + points[b] * zoom, x3 = ox + points[c] * zoom;
      const y1 = oy + points[a + 2] * zoom, y2 = oy + points[b + 2] * zoom, y3 = oy + points[c + 2] * zoom;
      if (Math.max(x1, x2, x3) < 0 || Math.min(x1, x2, x3) > width || Math.max(y1, y2, y3) < 0 || Math.min(y1, y2, y3) > height) continue;
      if ((x2 - x1) * (y3 - y1) > (x3 - x1) * (y2 - y1)) {
        ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.lineTo(x3, y3);
      } else {
        ctx.moveTo(x1, y1); ctx.lineTo(x3, y3); ctx.lineTo(x2, y2);
      }
      ctx.closePath();
      // The opaque PC collision layer can contain millions of overlapping
      // triangles. A single giant winding fill stalls the 2D fallback before
      // a hook can even be selected. Keep translucent floors in one pass.
      if (points === data.gray && ++pending === 512) {
        ctx.fill();
        ctx.beginPath();
        pending = 0;
      }
    }
    ctx.fill();
  }

  drawRoutes(routes, detailed) {
    const { ctx } = this;
    ctx.strokeStyle = detailed ? '#d6f8ff' : '#bdeff288';
    ctx.lineWidth = detailed ? 2 : 1;
    ctx.setLineDash(detailed ? [5, 4] : []);
    ctx.beginPath();
    for (const link of routes) {
      const [start, ...rest] = routePositions(link, detailed);
      ctx.moveTo(...this.project(start));
      for (const point of rest) ctx.lineTo(...this.project(point));
    }
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.strokeStyle = detailed ? arrivalColor : '#bdeff2af';
    ctx.beginPath();
    for (const link of routes) {
      const arrow = pathArrow(routePositions(link, detailed));
      if (!arrow) continue;
      const { tip, forward, size } = arrow;
      const horizontal = Math.hypot(forward.x, forward.z);
      if (horizontal < .02) continue;
      const [x, y] = this.project(tip);
      const length = Math.min(10, size * this.zoom() * horizontal);
      const dx = length * forward.x / horizontal;
      const dy = length * forward.z / horizontal;
      ctx.moveTo(x - dx - dy * .5, y - dy + dx * .5);
      ctx.lineTo(x, y);
      ctx.lineTo(x - dx + dy * .5, y - dy - dx * .5);
    }
    ctx.stroke();
    ctx.lineWidth = 1;
  }

  drawArrival(point, radius = 7) {
    const [x, y] = this.project(toView(point.xyz_cm));
    const { ctx } = this;
    ctx.strokeStyle = arrivalColor;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(x, y, radius, 0, Math.PI * 2);
    ctx.stroke();
    ctx.lineWidth = 1;
  }

  draw() {
    if (this.redrawPending) return;
    this.redrawPending = true;
    requestAnimationFrame(() => {
      this.redrawPending = false;
      this.paint();
    });
  }

  paint() {
    const { ctx, width, height } = this;
    ctx.fillStyle = '#151c19';
    ctx.fillRect(0, 0, width, height);
    const interval = 50 * this.zoom();
    if (interval > 13) {
      const [x, y] = this.project(new THREE.Vector3());
      ctx.strokeStyle = '#2a3b30';
      ctx.beginPath();
      for (let line = x % interval; line < width; line += interval) { ctx.moveTo(line, 0); ctx.lineTo(line, height); }
      for (let line = y % interval; line < height; line += interval) { ctx.moveTo(0, line); ctx.lineTo(width, line); }
      ctx.stroke();
    }
    if (this.layerState.gray) this.triangles(data.gray, data.grayIndices, '#85928c');
    if (this.layerState.walk) this.triangles(data.walk, data.walkIndices, '#6be2979e');
    if (this.layerState.ramps) this.triangles(data.walk, data.rampIndices, '#91f4bcd0');
    for (const { key, color, wires } of reviewLayers) {
      if (!this.layerState[key]) continue;
      ctx.beginPath();
      const world = new THREE.Vector3();
      for (let i = 0; i < wires.length; i += 6) {
        ctx.moveTo(...this.project(world.fromArray(wires, i)));
        ctx.lineTo(...this.project(world.fromArray(wires, i + 3)));
      }
      ctx.strokeStyle = color;
      ctx.stroke();
    }
    if (this.layerState.vaults) vault.drawPlan(this, filteredVaults, this.selection?.row);
    if (this.layerState.routes) this.drawRoutes(this.points.flatMap((point) => point.links), false);
    const selectedLink = this.selection?.link;
    if (selectedLink && (this.layerState.devices || this.layerState.destinations || this.layerState.routes)) this.drawRoutes([selectedLink], true);
    if (this.layerState.devices) {
      for (const point of this.points) {
        const [x, y] = this.project(toView(point.xyz_cm));
        const size = point.state === 'unverified' ? 3 : 5;
        ctx.fillStyle = point.state === 'geometry' ? '#cbae61' : point.state === 'unverified' ? '#8e794b' : entryColor;
        ctx.beginPath(); ctx.moveTo(x, y-size); ctx.lineTo(x+size, y); ctx.lineTo(x, y+size); ctx.lineTo(x-size, y); ctx.closePath(); ctx.fill();
      }
    }
    if (this.layerState.destinations) {
      for (const link of this.targets) this.drawArrival(nodes[link.to]);
      if (selectedLink) this.drawArrival(nodes[selectedLink.to], 10);
    }
    if (this.selection) {
      const [x, y] = this.project(this.selection.position);
      ctx.strokeStyle = this.selection.endpoint === 'arrival' ? arrivalColor : '#fff0b3';
      ctx.beginPath(); ctx.arc(x, y, 12, 0, Math.PI * 2); ctx.stroke();
    }
  }

  pick(event) {
    const rect = this.canvas.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const py = event.clientY - rect.top;
    let dist = 6;
    let hitDevice = null;
    if (this.layerState.devices) for (const point of this.points) {
      const [x, y] = this.project(toView(point.xyz_cm));
      const d = Math.hypot(x - px, y - py);
      if (d < dist) { dist = d; hitDevice = { type: 'device', point }; }
    }
    const hasEntry = Boolean(hitDevice);
    if (!hasEntry) dist = 10;
    if (this.layerState.destinations) for (const link of this.targets) {
      const point = nodes[link.to];
      const [x, y] = this.project(toView(point.xyz_cm));
      const distance = Math.hypot(x - px, y - py);
      if (distance > 10) continue;
      const score = hasEntry ? Math.abs(distance - 7) : distance;
      if (score < dist) {
        dist = score;
        hitDevice = { type: 'device', point, endpoint: 'arrival', link };
      }
    }
    if (hitDevice) return hitDevice;
    if (this.layerState.vaults) {
      const crossing = vault.pickPlan(this, filteredVaults, px, py);
      if (crossing) return crossing;
    }
    const x = this.target.x + (px - this.width / 2) / this.zoom();
    const z = this.target.z + (py - this.height / 2) / this.zoom();
    let highest = -Infinity;
    let hit = null;
    const meshes = [['gray', data.gray, data.grayIndices], ['walk', data.walk, data.walkIndices], ['ramps', data.walk, data.rampIndices]];
    for (const [layer, points, indices] of meshes) {
      if (!this.layerState[layer]) continue;
      const type = layer === 'ramps' ? 'walk' : layer;
      for (let i = 0; i < indices.length; i += 3) {
        const a = indices[i] * 3, b = indices[i + 1] * 3, c = indices[i + 2] * 3;
        const bx = points[b] - points[a], bz = points[b+2] - points[a+2];
        const cx = points[c] - points[a], cz = points[c+2] - points[a+2];
        const d = bx * cz - bz * cx;
        if (Math.abs(d) < 1e-6) continue;
        const u = ((x - points[a]) * cz - (z - points[a+2]) * cx) / d;
        const v = (bx * (z - points[a+2]) - bz * (x - points[a])) / d;
        if (u < 0 || v < 0 || u + v > 1) continue;
        const y = (1-u-v) * points[a+1] + u * points[b+1] + v * points[c+1];
        if (y >= highest - (type === 'walk' ? .05 : 0)) {
          highest = y;
          hit = { type, faceIndex: layer === 'ramps' ? rampFaceList[i/3] : i/3, position: new THREE.Vector3(x, y, z) };
        }
      }
    }
    return hit;
  }
}

function install() {
  get('source-label').textContent = model.sourceLabel;
  get('map-id').textContent = model.map;
  get('collision-count').textContent = `${nf.format(model.collision.placementCount)} 个实例`;
  get('walk-count').textContent = `${nf.format(model.build.navmesh_triangles)} 个三角面`;
  get('ramp-count').textContent = `${nf.format(rampFaceList.length)} 个面`;
  for (const { key, count } of reviewLayers) {
    get(`${key}-control`).hidden = !count;
    get(`${key}-count`).textContent = `${nf.format(count)} 个`;
    get(`layer-${key}`).addEventListener('change', (event) => { layers[key] = event.target.checked; updateFilter(); });
  }
  get('device-count').textContent = `${nf.format(markers.filter((point) => point.state !== 'unverified').length)} 个点`;
  get('destination-count').textContent = `${nf.format(arrivals.size)} 个点`;
  get('route-count').textContent = `${nf.format(links.length)} 条`;
  get('candidate-count').textContent = `${nf.format(markers.filter((point) => point.state === 'unverified').length)} 个点`;
  for (const [value, label] of Object.entries(groupNames)) {
    if (markers.some((point) => point.kind === value)) get('category').add(new Option(label, value));
  }
  try {
    state.map = new WorldMap();
  } catch (error) {
    console.warn('WebGL preview unavailable:', error.message);
    state.map = new PlanMap();
    state.isTop = true;
    get('perspective').disabled = true;
    get('perspective').setAttribute('aria-pressed', 'false');
    get('top-view').setAttribute('aria-pressed', 'true');
    get('view-mode').textContent = '兼容俯视';
    get('view-help').textContent = '拖动平移 · 滚轮缩放';
  }
  get('map-status').hidden = true;
  get('perspective').addEventListener('click', () => setView(false));
  get('top-view').addEventListener('click', () => setView(true));
  get('focus-view').addEventListener('click', () => state.map.lookAt(focus, 295, state.isTop));
  get('full-view').addEventListener('click', () => {
    state.map.lookAt(bounds.getCenter(new THREE.Vector3()), bounds.getSize(new THREE.Vector3()).length() * 1.23, state.isTop);
  });
  get('clear-selection').addEventListener('click', clearSelection);
  get('search').addEventListener('input', updateFilter);
  get('category').addEventListener('change', updateFilter);
  get('results').addEventListener('click', (event) => {
    const id = event.target.closest('[data-device]')?.dataset.device;
    if (id) chosen(byId.get(id), true);
  });
  const checkboxes = { gray: 'layer-collision', walk: 'layer-walk', ramps: 'layer-ramps', devices: 'layer-devices',
    destinations: 'layer-destinations', routes: 'layer-routes',
    unverified: 'layer-unverified' };
  for (const [key, id] of Object.entries(checkboxes)) {
    get(id).addEventListener('change', () => { layers[key] = get(id).checked; updateFilter(); });
  }
  installVaults();
  updateFilter();
}

function setView(top) {
  state.isTop = top;
  get('perspective').setAttribute('aria-pressed', String(!top));
  get('top-view').setAttribute('aria-pressed', String(top));
  get('view-help').textContent = state.map instanceof PlanMap ? '拖动平移 · 滚轮缩放'
    : top ? '右键平移 · 滚轮缩放' : '左键旋转 · 右键平移 · 滚轮缩放';
  state.map.lookAt(state.map.center(), state.map.zoomDistance(), top);
}

try {
  install();
} catch (error) {
  console.error(error);
  get('map-status').textContent = '三维预览加载失败。请在启用 WebGL 2 的浏览器中打开。';
}
