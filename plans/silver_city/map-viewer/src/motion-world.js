import { beginLook, lookRate } from '../scripts/look-drive.mjs';
import { installLookLab, showLookFrame, lookCsv } from './motion-look.js';
import * as T from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { Line2 } from 'three/addons/lines/Line2.js';
import { LineGeometry } from 'three/addons/lines/LineGeometry.js';
import { LineMaterial } from 'three/addons/lines/LineMaterial.js';
import { gunzipSync } from 'fflate';
import { getNavMeshPositionsAndIndices } from 'recast-navigation';
import { openSurface, WorldRun, simulateRoute, dist, nav, cm } from '../scripts/motion-surface.mjs';

import { pairedTrack, trackLabel } from '../scripts/motion-recordings.mjs';
import { referenceFigure } from './motion-figure.js';
const $ = (id) => document.getElementById(id),
  view = $('view');
const scene = new T.Scene(),
  camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.5, 14000);
const pos = (p) => {
  const { x, y, z } = nav(p);
  return new T.Vector3(x, y, z);
};
const precision = (p, d = 1) => p.map((n) => n.toFixed(d)).join(', ');
const height = { value: 1e5 };
const worldBounds = new T.Box3();
let runLookTrial;
let surface,
  model,
  run,
  renderer,
  controls,
  walk,
  walls,
  pick,
  down,
  frame = 0,
  playing = false,
  manual = false,
  track = false;
let debt = 0,
  lastClock = 0,
  figure,
  cameraMark,
  needsPaint = true,
  routeLine,
  traceLine;
const keys = new Set(),
  marker = new T.Group(),
  goalMarker = new T.Group(),
  seenMarker = new T.Group();
const ray = new T.Raycaster(),
  pointer = new T.Vector2();
const text = ['静止', '起步', '行进', '转身', '制动', '原版'];
const status = {
  ready: '就绪',
  settled: '到达 · 已停稳',
  outside: '停在目标圈外',
  stuck: '运动受阻',
  timeout: '已达仿真时限',
  manual: '手动移动',
  recorded: '手动轨迹',
  demo: '折返演示 · 固定输入',
  running: '模拟中',
};
const hint = (s, warning = false) => {
  $('banner').textContent = s;
  $('banner').className = warning ? 'warn' : '';
};
const width = () => (camera.right * 2) / camera.zoom;
function unpack(blocks, key) {
  const b = atob(blocks[key]);
  delete blocks[key];
  const raw = new Uint8Array(b.length);
  for (let i = 0; i < b.length; i++) raw[i] = b.charCodeAt(i);
  return gunzipSync(raw);
}
function groupByTile(positions, indices, material) {
  // One shared position buffer. Tile bounds let the GPU skip distant geometry.
  const attrib = new T.BufferAttribute(positions, 3),
    group = new T.Group(),
    bins = new Map();
  const key = (i) =>
    Math.floor(positions[indices[i] * 3] / 80) * 1000 + Math.floor(positions[indices[i] * 3 + 2] / 80);
  for (let i = 0; i < indices.length; i += 3) {
    const k = key(i);
    let bin = bins.get(k);
    if (!bin) {
      bin = { n: 0, idx: null, box: new T.Box3() };
      bins.set(k, bin);
    }
    bin.n += 3;
  }
  for (const b of bins.values()) {
    b.idx = new Uint32Array(b.n);
    b.n = 0;
  }
  const point = new T.Vector3();
  for (let i = 0; i < indices.length; i += 3) {
    const b = bins.get(key(i));
    for (let j = 0; j < 3; j++) {
      const index = indices[i + j];
      b.idx[b.n++] = index;
      b.box.expandByPoint(point.fromArray(positions, 3 * index));
    }
  }
  for (const b of bins.values()) {
    const g = new T.BufferGeometry();
    g.setAttribute('position', attrib);
    g.setIndex(new T.BufferAttribute(b.idx, 1));
    g.boundingBox = b.box;
    g.boundingSphere = b.box.getBoundingSphere(new T.Sphere());
    group.add(new T.Mesh(g, material));
  }
  scene.add(group);
  return group;
}
function paintSurface(isLand) {
  return new T.ShaderMaterial({
    side: T.DoubleSide,
    uniforms: { cut: height },
    vertexShader: `varying vec3 v;
    void main(){v=position;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.0);}`,
    fragmentShader: `varying vec3 v;
    uniform float cut;
    void main(){
      if(v.y>cut)discard;
      vec3 normal=normalize(cross(dFdx(v),dFdy(v)));
      float light=dot(normal,normalize(vec3(-.47,.79,.37)))*.5+.5;
      float h=smoothstep(285.,445.,v.y);
      vec3 ink;
      ${
        isLand
          ? `
        vec2 g=v.xz/10.;
        vec2 lines=abs(fract(g+.5)-.5)/max(fwidth(g),vec2(.00001));
        float grid=(1.-smoothstep(.1,1.,min(lines.x,lines.y)))*(1.-smoothstep(.03,.14,fwidth(g.x)));
        ink=mix(vec3(.10,.28,.33),vec3(.34,.64,.63),h)*(.78+.32*light)+grid*.052;
      `
          : `
        ink=mix(vec3(.085,.135,.19),vec3(.23,.32,.40),h)*(.52+.59*light);
        ink+=.017*smoothstep(.5,.55,fract(v.y/3.6));
      `
      }
      gl_FragColor=vec4(ink,1.);
    }`,
  });
}
function initView() {
  renderer = new T.WebGLRenderer({ antialias: true, alpha: false, powerPreference: 'high-performance' });
  renderer.setClearColor(0x0b151e);
  renderer.setPixelRatio(Math.min(1.75, devicePixelRatio));
  view.prepend(renderer.domElement);
  controls = new OrbitControls(camera, renderer.domElement);
  controls.mouseButtons.LEFT = T.MOUSE.PAN;
  controls.mouseButtons.RIGHT = T.MOUSE.ROTATE;
  controls.screenSpacePanning = false;
  controls.maxPolarAngle = 1.49;
  controls.zoomToCursor = true;
  controls.addEventListener('change', () => (needsPaint = true));
  controls.addEventListener('start', () => setFollow(false));
  new ResizeObserver(resize).observe(view);
  resize();
  const mat = (color) =>
    new T.MeshBasicMaterial({ color, depthTest: false, depthWrite: false, side: T.DoubleSide });
  const ring = (r, inner, color) => {
    const o = new T.Mesh(new T.RingGeometry(inner, r, 60), mat(color));
    o.rotation.x = -Math.PI / 2;
    o.renderOrder = 7;
    return o;
  };
  marker.add(ring(1, 0.76, 0x88ffda));
  const arrow = new T.Mesh(new T.ConeGeometry(0.56, 1.7, 4), mat(0xe4fff5));
  arrow.rotation.z = -Math.PI / 2;
  arrow.renderOrder = 8;
  marker.add(arrow);
  goalMarker.add(ring(1, 0.8, 0xffbf70), ring(0.22, 0, 0xffbe66));
  cameraMark = new T.Mesh(new T.BoxGeometry(0.55, 0.027, 0.07), mat(0xffb96d));
  cameraMark.geometry.translate(1.12, 0, 0);
  cameraMark.renderOrder = 9;
  figure = referenceFigure(scene);
  seenMarker.add(ring(1, 0.72, 0xff9b3d), ring(0.26, 0, 0xffda87));
  seenMarker.visible = false;
  scene.add(marker, goalMarker, cameraMark, seenMarker);
  const canvas = renderer.domElement;
  canvas.addEventListener('pointerdown', (e) => (down = [e.clientX, e.clientY]));
  canvas.addEventListener('pointerup', (e) => {
    if (!pick || !down || e.button !== 0 || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 5) return;
    const b = canvas.getBoundingClientRect();
    pointer.set(((e.clientX - b.left) / b.width) * 2 - 1, 1 - ((e.clientY - b.top) / b.height) * 2);
    ray.setFromCamera(pointer, camera);
    const hit = ray.intersectObjects(walk.children, false).find((a) => a.point.y <= height.value);
    if (!hit) {
      hint('当前选点未命中步行面', true);
      return;
    }
    $(pick).value = precision(cm(hit.point), 2);
    $('preset').value = 'custom';
    setPick(null);
    hint('坐标已更新，请模拟路线');
  });
}
function resize() {
  const w = view.clientWidth,
    h = view.clientHeight;
  camera.left = -w / 2;
  camera.right = w / 2;
  camera.top = h / 2;
  camera.bottom = -h / 2;
  controls.minZoom = w / 6000;
  controls.maxZoom = w / 3;
  camera.updateProjectionMatrix();
  renderer.setSize(w, h, false);
  for (const line of [routeLine, traceLine]) line?.material.resolution.set(w, h);
  needsPaint = true;
  plot();
}
function focus(p, span, flat = false) {
  const offset = flat ? new T.Vector3(0, 1, 0.0001) : new T.Vector3(0.54, 0.96, 0.86);
  controls.target.copy(p);
  camera.position.copy(p).addScaledVector(offset.normalize(), 5100);
  camera.zoom = Math.min(view.clientWidth, view.clientHeight) / Math.max(5, span);
  camera.updateProjectionMatrix();
  controls.update();
  needsPaint = true;
}
function fit(flat = false) {
  if (!run) return;
  setFollow(false);
  const bounds = new T.Box3().setFromPoints([
    ...run.route.points.map(pos),
    ...run.frames.filter((_, i) => !(i % 10)).map((f) => pos(f.pos)),
  ]);
  focus(
    bounds.getCenter(new T.Vector3()),
    Math.max(14, bounds.getSize(new T.Vector3()).length() * 1.25),
    flat,
  );
}
function setFollow(on) {
  track = on;
  $('follow').classList.toggle('on', on);
  if (on && run) focus(pos(run.frames[frame].pos).add(new T.Vector3(0, 0.64, 0)), 6.6);
}
function lineFor(pts, color, weight, order) {
  const geo = new LineGeometry();
  geo.setPositions(pts.flatMap((p) => pos(p).toArray()));
  const mat = new LineMaterial({ color, linewidth: weight, depthTest: false, depthWrite: false });
  mat.resolution.set(view.clientWidth, view.clientHeight);
  const line = new Line2(geo, mat);
  line.renderOrder = order;
  line.frustumCulled = false;
  scene.add(line);
  return line;
}
function removeLine(line) {
  if (line) {
    scene.remove(line);
    line.geometry.dispose();
    line.material.dispose();
  }
}
function buildLines() {
  removeLine(routeLine);
  removeLine(traceLine);
  const pts = run.route.points;
  routeLine = lineFor(pts.length > 1 ? pts : [pts[0], pts[0]], 0xf4a454, 4.7, 4);
  traceLine =
    run.frames.length > 1
      ? lineFor(
          run.frames.map((f) => f.pos),
          0x77ffda,
          2.9,
          5,
        )
      : null;
  goalMarker.position.copy(pos(run.goal.pos));
  goalMarker.visible = marker.visible = true;
}
function paint() {
  if (!run || !renderer || !needsPaint) return;
  const f = run.frames[frame],
    w = width();
  needsPaint = false;
  const size = w / view.clientWidth;
  const step = 10 ** Math.floor(Math.log10(120 * size));
  const bar = $('scale').firstElementChild;
  const m = step * ((120 * size) / step >= 5 ? 5 : (120 * size) / step >= 2 ? 2 : 1);
  bar.textContent = m >= 1000 ? m / 1000 + ' km' : Math.round(m * 100) / 100 + ' m';
  bar.style.width = m / size + 'px';
  if (track) {
    const center = pos(f.pos).add(new T.Vector3(0, 0.64, 0));
    camera.position.add(center.clone().sub(controls.target));
    controls.target.copy(center);
    controls.update();
  }
  if (walls) walls.visible = $('walls').checked && w < 550;
  height.value = $('slice').checked ? f.pos[2] / 100 + 2.1 : 1e5;
  marker.position.copy(pos(f.pos));
  marker.rotation.y = (f.yaw * Math.PI) / 180;
  marker.scale.setScalar(Math.max(0.38, 10 * size));
  goalMarker.scale.setScalar(Math.max(0.35, 10 * size));
  seenMarker.visible = !!run.trace;
  if (run.trace) {
    seenMarker.position.copy(pos(f.seen));
    seenMarker.scale.setScalar(Math.max(0.19, 6 * size));
  }
  const close = 1.7 / size > 42;
  marker.children[1].visible = !close;
  cameraMark.position.copy(marker.position);
  cameraMark.scale.copy(marker.scale);
  cameraMark.rotation.y = (f.cam * Math.PI) / 180;
  cameraMark.rotation.z = run.look ? (f.pitch * Math.PI) / 180 : 0;
  figure(f, marker.position, close);
  if (traceLine) traceLine.geometry.instanceCount = frame;
  renderer.render(scene, camera);
}
function plot() {
  if (!run) return;
  const c = $('plot'),
    w = c.clientWidth,
    h = c.clientHeight;
  c.width = w * 2;
  c.height = h * 2;
  const g = c.getContext('2d');
  g.scale(2, 2);
  const frames = run.frames,
    n = Math.max(1, frames.length - 1);
  const peak = Math.max(150, ...frames.map((f) => Math.max(f.v, f.seenSpeed || 0)));
  g.beginPath();
  g.moveTo(0, h);
  for (let i = 0; i < frames.length; i += Math.max(1, Math.floor(n / w / 2)))
    g.lineTo((i / n) * w, h - 2 - (frames[i].v / peak) * (h - 6));
  g.strokeStyle = '#69cbb8';
  g.lineWidth = 1.6;
  g.stroke();
  g.lineTo(w, h);
  g.fillStyle = '#21413f';
  g.fill();
  g.fillStyle = '#f4ab69';
  for (let i = 0; i < frames.length; i++) if (frames[i].contact) g.fillRect((i / n) * w, h - 4, 2, 4);
  if (run.trace) {
    g.beginPath();
    for (let i = 0; i < frames.length; i++)
      g.lineTo((i / n) * w, h - 2 - (frames[i].seenSpeed / peak) * (h - 6));
    g.strokeStyle = '#f4ab69';
    g.lineWidth = 1.3;
    g.stroke();
    g.fillRect((run.release / n) * w, 0, 1.8, h);
  }
  if (run.look) {
    g.fillStyle = '#ffb272';
    g.fillRect((run.release / n) * w, 0, 2, h);
    let stop = 0;
    for (const [len] of run.look.segments) {
      stop += 3 * len;
      g.fillRect((stop / n) * w, h - 8, 2, 8);
    }
  }
  g.fillStyle = '#d9fff7';
  g.fillRect((frame / n) * (w - 2), 0, 2, h);
}
function seek(t) {
  if (!run) return;
  const n = run.frames.length - 1;
  frame = Math.max(0, Math.min(Math.floor(t), n));
  $('time').max = n;
  $('time').value = frame;
  const f = run.frames[frame];
  $('timeText').textContent = f.t.toFixed(2) + ' / ' + run.frames[n].t.toFixed(2) + ' s';
  $('phase').textContent =
    text[['Idle', 'Start', 'Moving', 'Pivot', 'Stop', 'Base'].indexOf(f.phase)] +
    (f.clip ? ' · ' + f.clip : '');
  $('speed').textContent = Math.round(f.v) + ' cm/s';
  $('heading').textContent = '朝向 ' + f.yaw.toFixed(1) + '° · 镜头 ' + f.cam.toFixed(1) + '°';
  $('xy').textContent = 'XYZ  ' + precision(f.pos);
  if (run.look) showLookFrame(f);
  if (run.trace) {
    const part =
      frame === n
        ? '停稳'
        : frame === run.release
          ? '松键'
          : frame < run.release
            ? '活动阶段'
            : f.t > run.trace.real.at(-1)[0]
              ? '末次实测停点'
              : '自然滑行';
    $('caseProgress').textContent =
      part +
      ' · 当前 XY 偏差 ' +
      f.delta.toFixed(1) +
      ' cm。实测速度 ' +
      f.seenSpeed.toFixed(0) +
      ' cm/s，预测 ' +
      f.v.toFixed(0) +
      ' cm/s。';
  }
  needsPaint = true;
  plot();
}
function stats() {
  const f = run.frames.at(-1),
    g = run.goal.pos;
  const free = ['demo', 'manual', 'recorded', 'look'].includes(run.reason);
  $('measureTitle').textContent = free ? '轨迹时长' : run.trace ? '实测距离' : '规划距离';
  $('errorTitle').textContent = free ? '距起点' : '停点误差';
  $('key').lastElementChild.textContent = free ? '起点' : run.trace ? '停点' : '目标';
  $('key').firstElementChild.hidden = free;
  $('planned').textContent = free ? f.t.toFixed(2) + ' s' : (run.route.length / 100).toFixed(2) + ' m';
  $('actual').textContent = (run.distance / 100).toFixed(2) + ' m';
  $('error').textContent =
    dist(f.pos, g).toFixed(1) +
    ' cm · ΔZ ' +
    (Math.abs(f.pos[2] - g[2]) < 0.05 ? 0 : f.pos[2] - g[2]).toFixed(1);
  if (run.trace) {
    $('contacts').textContent = run.trace.final_cm.toFixed(1) + ' cm';
    $('banner').title = '';
    hint((run.trace.stage === 'dev' ? '开发复测' : '独立盲验') + ' · ' + run.trace.version.slice(-5));
    return;
  }
  $('contacts').textContent = run.contacts;
  if (run.look) {
    $('banner').title = '';
    hint(
      '20 Hz · ' +
        (run.look.legacy ? '无倍率头' : run.look.profile.split('.').pop()) +
        ' ' +
        run.look.gain +
        '×' +
        ' · ' +
        (run.look.response === 'instant' ? '即时' : '带延迟'),
    );
    return;
  }
  const info = run.retry
    ? '二次按键到达 · 初次偏差 ' + run.retry.firstError.toFixed(1) + ' cm'
    : status[run.reason];
  $('banner').title = run.retry
    ? '松键 ' + run.retry.restMs + ' ms，重新按下 ' + run.retry.pushMs + ' ms'
    : run.retryError || '';
  hint(
    run.retryError ? '二次试算中止，保留初次结果' : info,
    ['stuck', 'outside', 'timeout'].includes(run.reason),
  );
}
function pause() {
  playing = false;
  debt = 0;
  $('play').textContent = run && frame === run.frames.length - 1 ? '重播' : '播放';
}
function toggle() {
  if (!run || manual) return;
  if (playing) return pause();
  if (frame === run.frames.length - 1) seek(0);
  playing = true;
  $('play').textContent = '暂停';
}
function setPick(which) {
  pick = which;
  view.classList.toggle('picking', !!which);
  $('a').classList.toggle('on', which === 'start');
  $('b').classList.toggle('on', which === 'goal');
  if (which) hint('单击可行面设为' + (which === 'start' ? '起点' : '终点') + '，Esc 取消');
}
function options() {
  const coords = (id) =>
    $(id)
      .value.trim()
      .split(/[ ,，]+/)
      .map(Number);
  return {
    start: coords('start'),
    goal: coords('goal'),
    id: +$('role').value,
    gait: +$('gait').value,
    secondPress: $('regain').checked,
    markers: $('mode').value === 'markers',
    cameraIdle: $('warm').checked ? 8 : 0,
    continuity: $('mode').value === 'continuity',
    cadence: $('mode').value === 'cadence',
    command: $('mode').value === 'command',
    classic: $('mode').value === 'classic',
    axis: $('mode').value === 'axis',
  };
}
function manualButtons(on) {
  manual = on;
  keys.clear();
  debt = 0;
  for (const key of [
    'role',
    'mode',
    'regain',
    'warm',
    'go',
    'preset',
    'play',
    'back',
    'next',
    'time',
    'start',
    'goal',
    'a',
    'b',
    'save',
  ])
    $(key).disabled = on;
  $('manual').textContent = on ? '结束手动' : '手动移动';
  $('manual').classList.toggle('on', on);
}
function liveSettings() {
  const { gain } = lookRate(model.look, $('lookGain').value);
  for (const [name, unit] of [
    ['liveYaw', model.look.yaw],
    ['livePitch', model.look.pitch],
  ]) {
    const level = Number($(name).value) / model.look.grid;
    $(name + 'Val').textContent =
      level.toFixed(2) + ' · ' + (level * gain * unit * model.look.hz).toFixed(2) + '°/s';
  }
}
function liveButtons(on) {
  manualButtons(on);
  $('liveSettings').hidden = !on;
  $('lookScript').hidden = on;
  for (const k of ['turnDemo', 'lookGain', 'lookResponse']) $(k).disabled = on;
  $('lookManual').textContent = on ? '结束试跑 · Esc' : '手动试跑 · W + 镜头';
  $('lookManual').classList.toggle('on', on);
}
function beginLive() {
  pause();
  setPick(null);
  try {
    const start = model.presets.plaza.feet_cm;
    const next = new WorldRun(surface, model, {
      markers: true,
      id: 1001,
      start,
      goal: start,
      gait: 1,
      yaw: 0,
      camera: 0,
    });
    next.live = beginLook(next, $('lookResponse').value, $('lookGain').value);
    run = next;
    run.reason = 'manual';
    liveSettings();
    liveButtons(true);
    buildLines();
    seek(0);
    stats();
    setFollow(true);
    view.focus({ preventScroll: true });
  } catch (err) {
    hint(err.message, true);
  }
}
function liveTick(elapsed) {
  const key = (name) => Number(keys.has(name));
  debt += elapsed * model.look.hz;
  if (debt < 1) return;
  const sprint = key('KeyW') && (key('ShiftLeft') || key('ShiftRight'));
  if (sprint) $('liveGait').value = 'run';
  const gait = !key('KeyW') ? 'stop' : sprint ? 'sprint' : $('liveGait').value;
  const yaw = ((key('KeyE') - key('KeyQ')) * Number($('liveYaw').value)) / model.look.grid;
  const pitch = ((key('ArrowUp') - key('ArrowDown')) * Number($('livePitch').value)) / model.look.grid;
  try {
    while (debt >= 1 && run.live.decisions < 2400) {
      run.live.drive(gait, yaw, pitch);
      run.release = run.frames.length - 1;
      debt--;
    }
    seek(run.release);
    stats();
    if (run.live.decisions >= 2400) stopManual();
  } catch (err) {
    stopManual(true);
    hint(err.message, true);
  }
}
function stopManual(failed = false) {
  if (!manual) return;
  let error;
  if (run.live) {
    liveButtons(false);
    try {
      if (!failed) for (let i = 0; i < 70; i++) run.live.drive('stop', 0, 0);
    } catch (e) {
      error = e;
    }
    delete run.live;
  } else manualButtons(false);
  run.reason = 'recorded';
  buildLines();
  stats();
  seek(run.frames.length - 1);
  pause();
  if (error) hint(error.message, true);
}
function generate(interactive = false) {
  if (!surface) return;
  pause();
  setPick(null);
  try {
    const opt = options();
    const demo = !interactive && $('preset').value === 'reversal';
    if (interactive || demo) opt.goal = opt.start;
    if (demo) {
      opt.yaw = 90;
      opt.camera = 0;
    }
    const next = interactive || demo ? new WorldRun(surface, model, opt) : simulateRoute(surface, model, opt);
    if (demo) {
      for (let i = 0; i < 360; i++) next.tick(i < 72 ? 1 : i < 145 ? -1 : 0, 0, opt.gait);
      next.reason = 'demo';
    }
    run = next;
    if (interactive) {
      manualButtons(true);
      run.reason = 'manual';
      view.focus({ preventScroll: true });
    }
    buildLines();
    seek(0);
    fit();
    stats();
    if (interactive || demo) setFollow(true);
    $('save').disabled = interactive;
  } catch (e) {
    hint(e.message + '。保留上次轨迹', true);
  }
}
function fillTraces() {
  if (!model.recordings) return;
  const drop = $('traceCases');
  $('preset').add(new Option('实机与模拟轨迹对照', 'measured'), 1);
  const batches = new Map();
  for (const v of model.recordings.tracks) {
    const title = v.version.slice(-5) + (v.stage === 'dev' ? ' · 开发复测' : ' · 盲验');
    if (!batches.has(title)) batches.set(title, []);
    batches.get(title).push(v);
  }
  const groups = [...batches].reverse();
  groups.sort((a, b) => Number(a[1][0].stage === 'dev') - Number(b[1][0].stage === 'dev'));
  for (const [name, rows] of groups) {
    const group = document.createElement('optgroup');
    group.label = name;
    rows.sort((a, b) => b.settled_cm - a.settled_cm);
    for (const r of rows) group.append(new Option(trackLabel(r), r.key));
    drop.append(group);
  }
  const readHash = () => {
    const id = new URLSearchParams(location.hash.slice(1)).get('trace');
    if (!id || !model.recordings.tracks.some((v) => v.key === id)) return false;
    $('preset').value = 'measured';
    drop.value = id;
    return true;
  };
  readHash();
  window.addEventListener('hashchange', () => {
    if (readHash()) preset();
  });
  drop.onchange = openTrace;
  $('traceRelease').onclick = () => {
    pause();
    seek(run.release);
  };
  $('traceEnd').onclick = () => {
    pause();
    seek(run.frames.length - 1);
  };
}
function openTrace() {
  if (manual) stopManual();
  const rec = model.recordings.tracks.find((v) => v.key === $('traceCases').value);
  if (!rec) return;
  const next = pairedTrack(model, rec);
  pause();
  setPick(null);
  run = next;
  $('traceCaption').textContent = trackLabel(rec);
  $('backCompare').href = 'accuracy.html#trace=' + encodeURIComponent(rec.key);
  $('slice').checked = false;
  buildLines();
  seek(0);
  fit();
  stats();
  $('save').disabled = false;
}
function setTracePanel(on) {
  $('tracePanel').hidden = !on;
  $('labConfig').hidden = on;
  $('key').firstElementChild.textContent = on ? '实测' : '规划';
  $('contactTitle').textContent = on ? '松键误差' : '边界接触帧';
}
function saveTrace() {
  const rows = [
    'source,version,model,stage,time_s,pred_x_cm,pred_y_cm,pred_z_cm,pred_speed_cm_s,yaw_deg,camera_deg,phase,clip,observed_interp_x_cm,observed_interp_y_cm,observed_interp_z_cm,observed_interp_speed_cm_s,xy_error_cm',
  ];
  for (const f of run.frames)
    rows.push(
      [
        'comparison',
        model.map.map_version,
        run.trace.version,
        run.trace.stage,
        f.t,
        ...f.pos,
        f.v,
        f.yaw,
        f.cam,
        f.phase,
        f.clip,
        ...f.seen,
        f.seenSpeed,
        f.delta,
      ].join(','),
    );
  downloadCsv(rows.join('\n'), 'compare-' + run.trace.key + '.csv');
}
function downloadCsv(source, name) {
  const link = document.createElement('a');
  link.download = name;
  link.href = URL.createObjectURL(new Blob([source], { type: 'text/csv' }));
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 3000);
}
function preset() {
  if (manual) stopManual();
  const id = $('preset').value;
  setTracePanel(id === 'measured');
  $('lookPanel').hidden = $('lookHUD').hidden = id !== 'look';
  if (id === 'look') {
    $('labConfig').hidden = true;
    $('slice').checked = false;
    setPick(null);
    return runLookTrial();
  }
  if (id === 'measured') return openTrace();
  if (id === 'custom') return;
  const p = model.presets[id];
  $('start').value = precision(p.feet_cm, 3);
  $('goal').value = precision(p.goal_cm, 3);
  $('slice').checked = id === 'levels';
  generate();
}
function update(t) {
  const elapsed = Math.min(0.12, (t - lastClock) / 1000);
  lastClock = t;
  if (manual && run?.live) liveTick(elapsed);
  else if (playing && run?.trace) {
    debt += elapsed * parseFloat($('rate').value);
    let i = frame;
    while (i + 1 < run.frames.length && run.frames[i + 1].t - run.frames[frame].t <= debt) i++;
    if (i > frame) {
      debt -= run.frames[i].t - run.frames[frame].t;
      seek(i);
    }
    if (frame === run.frames.length - 1) pause();
  } else if (playing || manual) {
    debt += elapsed * 60 * (manual ? 1 : parseFloat($('rate').value));
    const steps = Math.floor(debt);
    debt -= steps;
    if (steps && manual) {
      const down = (key) => Number(keys.has(key));
      const f = down('KeyW') - down('KeyS'),
        r = down('KeyD') - down('KeyA');
      const sprint = down('ShiftLeft') || down('ShiftRight');
      if (sprint && run.gait === 0) {
        run.gait = 1;
        $('gait').value = '1';
      }
      const gait = sprint ? 2 : run.gait;
      try {
        for (let i = 0; i < steps; i++) run.tick(f, r, gait, 2 * (down('KeyE') - down('KeyQ')));
        seek(run.frames.length - 1);
        stats();
        if (run.frames.length >= 7200) stopManual();
      } catch (e) {
        stopManual();
        hint(e.message, true);
      }
    } else if (steps) {
      seek(frame + steps);
      if (frame === run.frames.length - 1) pause();
    }
  }
  paint();
  requestAnimationFrame(update);
}
function exportRows() {
  if (run?.look) return downloadCsv(lookCsv(run), 'pc-look-20hz.csv');
  if (run?.trace) return saveTrace();
  if (!run) return;
  const header =
    'source,version,mesh_revision,character,model,time_s,x_cm,y_cm,z_cm,speed_cm_s,yaw_deg,camera_yaw_deg,gait,phase,clip,contact,forward,right,input_gait,camera_delta_deg,initial_camera_idle_s';
  const data = run.frames.map((f) =>
    [
      'simulation',
      model.map.map_version,
      model.map.mesh_revision,
      run.actor.role.name,
      run.actor.markers
        ? 'pc-command-0.2.3'
        : run.actor.continuity
          ? 'pc-command-0.2.2'
          : run.actor.cadence
            ? 'pc-command-0.2.1'
            : run.actor.command
              ? 'pc-command-0.2.0'
              : run.actor.classic
                ? 'classic'
                : run.actor.axis
                  ? 'axis'
                  : 'posture',
      f.t,
      ...f.pos,
      f.v,
      f.yaw,
      f.cam,
      model.gaits[f.gait],
      f.phase,
      f.clip,
      Number(!!f.contact),
      ...(f.input ? [f.input[0], f.input[1], model.gaits[f.input[2]], f.input[3]] : ['', '', '', '']),
      run.actor.cameraIdle,
    ].join(','),
  );
  downloadCsv([header, ...data].join('\n'), 'sim-SP_OW_Main-' + run.actor.role.name + '.csv');
}
function bind() {
  $('lookManual').onclick = () => (manual ? stopManual() : beginLive());
  $('liveYaw').oninput = $('livePitch').oninput = liveSettings;
  $('liveGait').onchange = () => view.focus({ preventScroll: true });
  $('play').onclick = toggle;
  $('go').onclick = () => generate();
  $('manual').onclick = () => (manual ? stopManual() : generate(true));
  $('a').onclick = () => setPick('start');
  $('b').onclick = () => setPick('goal');
  $('start').oninput = $('goal').oninput = () => {
    $('preset').value = 'custom';
  };
  $('preset').onchange = preset;
  for (const k of ['mode', 'role', 'gait', 'regain', 'warm'])
    $(k).onchange = () => {
      if (manual && k === 'gait') {
        run.gait = +$('gait').value;
        view.focus({ preventScroll: true });
        return;
      }
      if (+$('role').value !== 1001 && $('mode').value === 'axis') $('mode').value = 'posture';
      $('mode').querySelector('option[value="axis"]').disabled = +$('role').value !== 1001;
      generate();
    };
  $('time').oninput = (e) => {
    seek(+e.target.value);
    pause();
  };
  $('back').onclick = () => {
    seek(frame - 1);
    pause();
  };
  $('next').onclick = () => {
    seek(frame + 1);
    pause();
  };
  $('plot').onclick = (e) => {
    if (!manual) {
      seek((e.offsetX / e.target.clientWidth) * (run.frames.length - 1));
      pause();
    }
  };
  $('fit').onclick = () => fit();
  $('flat').onclick = () => fit(true);
  $('follow').onclick = () => setFollow(!track);
  $('all').onclick = () => {
    setFollow(false);
    $('slice').checked = false;
    focus(
      worldBounds.getCenter(new T.Vector3()),
      Math.max(...worldBounds.getSize(new T.Vector3()).toArray()) * 1.1,
      true,
    );
  };
  $('save').onclick = exportRows;
  $('walls').onchange = $('slice').onchange = () => (needsPaint = true);
  window.addEventListener('keydown', (e) => {
    if (e.code === 'Escape') {
      if (pick) {
        setPick(null);
        stats();
      }
      stopManual();
      return;
    }
    if (
      manual &&
      (run.live
        ? ['KeyW', 'ShiftLeft', 'ShiftRight', 'KeyE', 'KeyQ', 'ArrowUp', 'ArrowDown']
        : ['KeyW', 'KeyS', 'KeyA', 'KeyD', 'ShiftLeft', 'ShiftRight', 'KeyE', 'KeyQ']
      ).includes(e.code)
    ) {
      keys.add(e.code);
      e.preventDefault();
      return;
    }
    if (!manual && e.code === 'Space' && !e.repeat && !/INPUT|BUTTON|SELECT/.test(e.target.tagName)) {
      toggle();
      e.preventDefault();
    }
  });
  window.addEventListener('keyup', (e) => keys.delete(e.code));
  window.addEventListener('blur', () => {
    keys.clear();
    if (manual) stopManual();
    if (playing) pause();
  });
}
async function start() {
  const blocks = JSON.parse($('data').textContent);
  $('data').remove();
  model = JSON.parse(new TextDecoder().decode(unpack(blocks, 'model')));
  model.presets.reversal = { feet_cm: [174231, 36341, 32125], goal_cm: [174231, 36341, 32125] };
  surface = await openSurface(unpack(blocks, 'toc'));
  for (const p of model.profiles) $('role').add(new Option(p.name, p.id));
  initView();
  const [positions, indices] = getNavMeshPositionsAndIndices(surface.mesh);
  if (indices.length !== 3 * model.map.walk_triangles) throw Error('网格三角形数不匹配');
  walk = groupByTile(new Float32Array(positions), new Uint32Array(indices), paintSurface(true));
  for (const b of walk.children) worldBounds.union(b.geometry.boundingBox);
  $('build').textContent =
    'SP_OW_Main · ' + model.map.walk_triangles.toLocaleString('en-US') + ' 个步行三角面';
  $('progress').textContent = '准备碰撞灰盒';
  await new Promise((r) => setTimeout(r, 10));
  const array = (type, k) => {
    const v = unpack(blocks, k);
    return new type(v.buffer, v.byteOffset, v.byteLength / 4);
  };
  walls = groupByTile(array(Float32Array, 'positions'), array(Uint32Array, 'indices'), paintSurface(false));
  bind();
  runLookTrial = installLookLab(
    surface,
    model,
    (next, target) => {
      pause();
      run = next;
      buildLines();
      seek(target);
      fit();
      stats();
      if (run.distance < 10) setFollow(true);
      $('save').disabled = false;
    },
    hint,
  );
  $('lookEnd').onclick = () => {
    pause();
    seek(run.release);
  };
  $('lookPlay').onclick = () => {
    pause();
    seek(0);
    toggle();
  };
  fillTraces();
  if (location.hash === '#look') $('preset').value = 'look';
  preset();
  if (!run) throw Error($('banner').textContent);
  $('loading').hidden = true;
  requestAnimationFrame(update);
}
start().catch((e) => {
  $('progress').textContent = e.message;
  $('loading').querySelector('b').textContent = '地图加载失败';
  console.error(e);
});
