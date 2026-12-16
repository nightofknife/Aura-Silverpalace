const $ = (id) => document.getElementById(id),
  $$ = (q) => [...document.querySelectorAll(q)];
const colors = ["#8bf5cd", "#ffad75", "#b2a0ff", "#6eccff", "#f4d464", "#ff8fb3"];
const $map = $("map"),
  $plot = $("plot"),
  $dial = $("dial");
const rad = Math.PI / 180,
  clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const fmt = (n, d = 2) => (Math.abs(n) < 0.5 * 10 ** -d ? 0 : n).toFixed(d);
const degrees = (a) => fmt(a, 1) + "°";
const profile = (id) => DATA.profiles.find((p) => p.id === id);
const gaitNames = ["步行", "奔跑", "冲刺"];
const indexes = (keys) => Object.fromEntries(keys.map((k, i) => [k, i]));
const I = indexes(DATA.states),
  A = indexes(DATA.actions),
  K = indexes(DATA.options);
const mod = new WebAssembly.Module(Uint8Array.from(atob(DATA.wasm), (c) => c.charCodeAt(0)));
const native = new WebAssembly.Instance(mod, {
  env: { sin: Math.sin, cos: Math.cos, atan2: Math.atan2, fmod: (x, y) => x % y },
}).exports;
if (
  native.sm_version() !== 1 ||
  native.sm_size(0) !== DATA.configSize ||
  native.sm_size(1) !== DATA.states.length * 8 ||
  native.sm_size(2) !== DATA.actions.length * 8
)
  throw Error("WASM ABI mismatch");
const buffers = [0, 1, 2].map(
  (k) => new Float64Array(native.memory.buffer, native.sm_buffer(k), native.sm_size(k) / 8),
);
const [config, state, action] = buffers;
const opt = {
  view: DATA.pc?.view ?? "explore",
  hz: 60,
  assist: true,
  friction: 2,
  initialBody: 0,
  initialCam: 0,
  initialPitch: 0,
  initialIdle: 0,
  sensitivity: 0.1,
};
const cameraBounds = (id, view = opt.view) => DATA.pc?.limits[id][view] ?? [-60, 50];
let pcWalking = false;
if (DATA.pc) {
  document.querySelector(".version").textContent = "PC 参数核对";
  document.title = "移动实验室 · PC 参数核对";
  $("metric").add(new Option("镜头俯仰 · °", "camera_pitch"));
  $("hint").textContent = "WASD 移动 · 左 Ctrl 切换步行 · Shift 冲刺 · 拖动转镜头 · Esc 结束";
}
const defaults = [1001, 1504, 1006, 1507].filter((id) => profile(id));
let ids = defaults.length ? defaults : DATA.profiles.slice(0, 4).map((p) => p.id),
  focus = ids[0],
  runs = [],
  cursor = 0,
  total = 1;
let segments = [],
  playing = false,
  live = false,
  zoom = 1,
  pan = [0, 0],
  oblique = false,
  overlay = null;
let now = 0,
  debt = 0,
  dirty = true,
  focusColor = colors[0],
  errorTimeout = 0;
let timeline = [],
  held = new Set(),
  drag = null,
  dx = 0,
  dy = 0,
  runtimeMode = false;
const isEditable = (t) => /^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName);
function message(s) {
  $("toast").textContent = s;
  $("toast").hidden = false;
  clearTimeout(errorTimeout);
  errorTimeout = setTimeout(() => ($("toast").hidden = true), 4000);
}
function inputAxes(k) {
  const f = Number(k.includes("W")) - Number(k.includes("S")),
    r = Number(k.includes("D")) - Number(k.includes("A"));
  return [f, r];
}
function cue(keys, f, r, yaw, pitch, gait, look) {
  return { keys, f, r, yaw, pitch, gait, look: look ?? (yaw || pitch ? 2 : 0) };
}
function makeTimeline() {
  let rows = [cue("", 0, 0, 0, 0, 1, 0)];
  let elapsed = 0;
  for (const [keys, sec, gait, yaw, pitch] of segments) {
    const [f, r] = inputAxes(keys),
      frames = sec * opt.hz;
    const integral = Math.abs(frames - Math.round(frames)) < 1e-9;
    const whole = integral ? Math.round(frames) : Math.floor(frames);
    const tail = integral ? 0 : sec - whole / opt.hz;
    if (!Number.isFinite(frames) || sec < 1e-6 || (tail > 0 && tail < 1e-6))
      throw Error("操作或末帧不足一微秒");
    for (let i = 0; i < whole + (tail ? 1 : 0); i++) {
      const dt = i === whole ? tail : 1 / opt.hz,
        ratio = dt / sec;
      elapsed += dt;
      rows.push({
        ...cue(keys, f, r, yaw * ratio, pitch * ratio, DATA.gaits.indexOf(gait)),
        dt,
        at: elapsed,
      });
    }
  }
  return rows;
}
function loadConfig(p) {
  config.set(p.cfg);
  if (DATA.pc) [config[K.pitch_min], config[K.pitch_max]] = cameraBounds(p.id);
  config[K.assist] = Number(opt.assist);
  config[K.friction_factor] = opt.friction;
}
function startState() {
  const s = new Float64Array(DATA.states.length);
  s[I.character_yaw] = opt.initialBody;
  s[I.camera_yaw] = opt.initialCam;
  s[I.camera_pitch] = opt.initialPitch;
  s[I.input_yaw] = opt.initialBody;
  s[I.gait] = 1;
  for (const key of ["yaw_timer", "pitch_timer", "yaw_idle", "pitch_idle"]) s[I[key]] = opt.initialIdle;
  if (timeline[0]?.initial) {
    const initial = timeline[0].initial;
    for (const [name, value] of Object.entries(initial)) s[I[name]] = value;
    s[I.speed] = Math.hypot(initial.vx, initial.vy);
    s[I.gait] = timeline[0].gait;
    s[I.camera_mode] = Number(timeline[0].gait === 2);
    s[I.input_yaw] = initial.character_yaw;
    s[I.yaw_timer] = s[I.pitch_timer] = s[I.pitch_idle] = initial.yaw_idle;
  }
  return s;
}
function timeAt(i) {
  return timeline[i]?.at ?? i / opt.hz;
}
function tick(input) {
  action[A.forward] = input.f;
  action[A.right] = input.r;
  action[A.yaw_delta] = input.yaw;
  action[A.pitch_delta] = input.pitch;
  action[A.look_activity] = input.look;
  action[A.gait] = input.gait;
  if (native.sm_advance(config.byteOffset, state.byteOffset, action.byteOffset, input.dt ?? 1 / opt.hz, 1, 0))
    throw Error("动作数值越界");
  return state.slice();
}
function calculate() {
  runs = ids.map((id, i) => {
    const p = profile(id),
      list = [startState()];
    loadConfig(p);
    state.set(list[0]);
    for (let t = 1; t < timeline.length; t++) list.push(tick(timeline[t]));
    return { id, p, list, color: colors[i] };
  });
  total = timeline.length - 1;
  cursor = Math.round(Math.min(0.76 * total, Math.max(1, total - 0.25 * opt.hz)));
  if ($("case").value === "follow") cursor = Math.round(10.85 * opt.hz);
  if ($("case").value === "straight") cursor = Math.round(2 * opt.hz);
  if ($("case").value === "interrupt") cursor = Math.round(18.75 * opt.hz);
  if ($("case").value === "pitch-limit") {
    cursor = Math.round(opt.hz);
    $("metric").value = "camera_pitch";
  }
  cursor = clamp(cursor, 0, total);
  renderRoster();
  home();
  setPlay(false);
  dirty = true;
}
function reload(keep = false) {
  const prior = cursor / Math.max(total, 1);
  timeline = makeTimeline();
  runtimeMode = false;
  calculate();
  if (keep) seek(Math.round(prior * total));
}
function selected() {
  return runs.find((r) => r.id === focus);
}
function renderRoster() {
  const group = $("runners");
  group.replaceChildren();
  if (!runs.some((r) => r.id === focus)) focus = runs[0].id;
  for (const r of runs) {
    const b = document.createElement("button");
    b.className = "runner";
    b.style.setProperty("--role", r.color);
    b.setAttribute("aria-pressed", r.id === focus);
    b.innerHTML = "<b><i></i><span></span></b><span></span><span></span>";
    b.querySelector("b span").textContent = r.p.name;
    b.onclick = () => {
      focus = r.id;
      renderRoster();
      dirty = true;
    };
    group.append(b);
    r.button = b;
  }
  focusColor = selected().color;
  document.body.style.setProperty("--accent", focusColor);
  $("focus").textContent = selected().p.name;
  const id = document.createElement("span");
  id.textContent = "#" + focus;
  $("focus").append(id);
}
function setPlay(on) {
  playing = on;
  now = 0;
  debt = 0;
  $("play").innerHTML = '<svg><use href="#i-' + (on ? "pause" : "play") + '"/></svg>';
  $("play").setAttribute("aria-label", on ? "暂停" : "播放");
  dirty = true;
}
function toggle() {
  if (live) return;
  if (cursor >= total) seek(0);
  setPlay(!playing);
}
function seek(n) {
  cursor = clamp(Math.round(n), 0, total);
  dirty = true;
}
function home() {
  zoom = 1;
  pan = [0, 0];
  dirty = true;
}
function loadCase() {
  if ($("case").value !== "pitch-limit" && $("metric").value === "camera_pitch") $("metric").value = "speed";
  const entry = DATA.cases.find((c) => c.id === $("case").value);
  segments = entry.segments.map((s) => s.slice());
  overlay = null;
  reload();
}
for (const c of DATA.cases) $("case").add(new Option(c.title, c.id));
$("case").onchange = loadCase;
$("scrub").oninput = () => {
  setPlay(false);
  let t = Number($("scrub").value) / 1e6;
  let low = 0,
    high = total;
  while (high - low > 1) {
    const mid = (low + high) >> 1;
    if (timeAt(mid) <= t) low = mid;
    else high = mid;
  }
  seek(t - timeAt(low) < timeAt(high) - t ? low : high);
};
$("metric").onchange = () => (dirty = true);
$("play").onclick = toggle;
$("prev").onclick = () => {
  setPlay(false);
  seek(cursor - 1);
};
$("next").onclick = () => {
  setPlay(false);
  seek(cursor + 1);
};
$("rewind").onclick = () => {
  setPlay(false);
  seek(0);
};
$("plus").onclick = () => {
  zoom = clamp(zoom * 1.4, 0.25, 20);
  dirty = true;
};
$("minus").onclick = () => {
  zoom = clamp(zoom / 1.4, 0.25, 20);
  dirty = true;
};
$("fit").onclick = home;
function projection(value) {
  oblique = value;
  home();
  $("tilt").setAttribute("aria-pressed", value);
  $("plan").setAttribute("aria-pressed", !value);
}
$("plan").onclick = () => projection(false);
$("tilt").onclick = () => projection(true);

const mono = 'Consolas, "Cascadia Mono", monospace',
  sans = '"Segoe UI", "Microsoft YaHei UI", sans-serif';
function surface(canvas) {
  const box = canvas.getBoundingClientRect(),
    w = box.width,
    h = box.height,
    d = Math.min(window.devicePixelRatio || 1, 2.5);
  if (canvas.width !== Math.round(w * d) || canvas.height !== Math.round(h * d)) {
    canvas.width = Math.round(w * d);
    canvas.height = Math.round(h * d);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(d, 0, 0, d, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  return [ctx, w, h];
}
function line(c, a, b, color, width = 1) {
  c.beginPath();
  c.moveTo(...a);
  c.lineTo(...b);
  c.strokeStyle = color;
  c.lineWidth = width;
  c.stroke();
}
function circle(c, x, y, r, fill, stroke, lw = 1) {
  c.beginPath();
  c.arc(x, y, r, 0, Math.PI * 2);
  if (fill) {
    c.fillStyle = fill;
    c.fill();
  }
  if (stroke) {
    c.strokeStyle = stroke;
    c.lineWidth = lw;
    c.stroke();
  }
}
function txt(c, v, x, y, color, size = 11, align = "left", font = mono, weight = 400) {
  c.fillStyle = color;
  c.font = weight + " " + size + "px " + font;
  c.textAlign = align;
  c.textBaseline = "middle";
  c.fillText(v, x, y);
}
function label(c, v, x, y, color) {
  c.font = "600 12px " + sans;
  const w = c.measureText(v).width + 17;
  c.beginPath();
  c.roundRect(x, y - 11, w, 22, 5);
  c.fillStyle = "#0b161ef2";
  c.fill();
  c.lineWidth = 1;
  c.strokeStyle = color + "50";
  c.stroke();
  txt(c, v, x + 8, y + 0.5, color, 12, "left", sans, 600);
  return w;
}
function arrow(c, x, y, deg, len, col, w = 1.6, head = 5) {
  const a = (deg - 90) * rad,
    X = x + Math.cos(a) * len,
    Y = y + Math.sin(a) * len;
  line(c, [x, y], [X, Y], col, w);
  c.beginPath();
  c.moveTo(X, Y);
  for (const da of [-0.48, 0.48]) c.lineTo(X - head * Math.cos(a + da), Y - head * Math.sin(a + da));
  c.fillStyle = col;
  c.fill();
}
function fan(c, x, y, deg, len, color) {
  const a = rad * (deg - 90),
    gr = c.createRadialGradient(x, y, 1, x, y, len);
  gr.addColorStop(0, color + "67");
  gr.addColorStop(1, color + "06");
  c.fillStyle = gr;
  c.beginPath();
  c.moveTo(x, y);
  c.arc(x, y, len, a - 0.52, a + 0.52);
  c.closePath();
  c.fill();
  for (const da of [-0.52, 0.52])
    line(c, [x, y], [x + Math.cos(a + da) * len, y + Math.sin(a + da) * len], color + "55");
  c.setLineDash([3, 3]);
  line(c, [x, y], [x + Math.cos(a) * len, y + Math.sin(a) * len], color + "c0");
  c.setLineDash([]);
}
function gridUnit(cm) {
  const m = 10 ** Math.floor(Math.log10(cm));
  return [1, 2, 5, 10].find((i) => i * m >= cm) * m;
}
function drawableBounds() {
  let x0 = 0,
    x1 = 0,
    y0 = 0,
    y1 = 0;
  function add(x, y) {
    x0 = Math.min(x, x0);
    x1 = Math.max(x, x1);
    y0 = Math.min(y, y0);
    y1 = Math.max(y, y1);
  }
  for (const r of runs) for (const s of r.list) add(s[I.x], s[I.y]);
  if (overlay) for (const p of overlay.points) add(p.x, p.y);
  return { x0, x1, y0, y1 };
}
function drawDial(s) {
  const [c, w, h] = surface($dial),
    x = w / 2,
    y = h / 2,
    r = Math.min(w, h) / 2 - 6;
  circle(c, x, y, r, "#0c141d", "#344253");
  for (let i = 0; i < 36; i++) {
    const a = (10 * i - 90) * rad,
      cs = Math.cos(a),
      sn = Math.sin(a);
    line(
      c,
      [x + cs * (r - (i % 9 ? 3 : 7)), y + sn * (r - (i % 9 ? 3 : 7))],
      [x + cs * r, y + sn * r],
      i % 9 ? "#314150" : "#70849c",
      1,
    );
  }
  fan(c, x, y, s[I.camera_yaw], r * 0.9, "#dce8ff");
  if (s[I.speed] > 0.001) arrow(c, x, y, Math.atan2(s[I.vy], s[I.vx]) / rad, r * 0.92, "#8fa9c9", 2, 6);
  arrow(c, x, y, s[I.character_yaw], r * 0.72, focusColor, 2.5, 9);
  circle(c, x, y, 3.2, "#101721", focusColor, 2);
}

function drawScene() {
  const [c, w, h] = surface($map);
  const { x0, x1, y0, y1 } = drawableBounds();
  const tilt = oblique ? 0.61 : 1,
    wide = w > 650,
    top = wide ? 78 : 74,
    bottom = wide ? 73 : 90;
  const safeW = w - (wide ? 185 : 108),
    safeH = h - top - bottom;
  const mm = live ? Math.max(x1 - x0, y1 - y0, 1500) : 0;
  const factor = Math.min(safeW / Math.max(220, y1 - y0, mm), safeH / (Math.max(220, x1 - x0, mm) * tilt));
  const scale = zoom * factor,
    cx = w * 0.48 + pan[0] - ((y0 + y1) / 2) * scale,
    cy = top + safeH / 2 + pan[1] + ((x0 + x1) / 2) * scale * tilt;
  const project = (x, y) => [cx + y * scale, cy - x * scale * tilt];
  const pt = (s) => project(s[I.x], s[I.y]);
  const bg = c.createRadialGradient(w * 0.49, h * 0.44, 0, w * 0.49, h * 0.44, Math.max(w, h) * 0.69);
  bg.addColorStop(0, "#142532");
  bg.addColorStop(1, "#09121c");
  c.fillStyle = bg;
  c.fillRect(0, 0, w, h);
  const unit = gridUnit(52 / scale),
    d = unit * scale;
  for (let k = 0; k < 2; k++) {
    const origin = k ? cy : cx,
      step = k ? d * tilt : d,
      dim = k ? h : w;
    for (let i = Math.floor((-2 * origin) / step); i <= Math.ceil((2 * (dim - origin)) / step); i++) {
      const v = origin + (i * step) / 2;
      const col = i === 0 ? "#48607290" : i % 2 === 0 ? "#33495778" : "#33495736";
      line(c, k ? [0, v] : [v, 0], k ? [w, v] : [v, h], col, i === 0 ? 1.2 : 1);
    }
  }
  for (let x = cx % d; x < w; x += d)
    for (let y = cy % (d * tilt); y < h; y += d * tilt) {
      c.fillStyle = "#7596a84a";
      c.fillRect(x - 1, y - 1, 2, 2);
    }
  if (overlay) {
    c.setLineDash([6, 5]);
    c.strokeStyle = "#ecf3ff";
    c.lineWidth = 2;
    c.beginPath();
    for (const p of overlay.points) c.lineTo(...project(p.x, p.y));
    c.stroke();
    c.setLineDash([]);
    const ref = referenceAt(timeAt(cursor));
    if (ref) {
      const [a, b] = project(ref.x, ref.y);
      circle(c, a, b, 4, "#f9fcff", "#162433", 1.5);
      c.setLineDash([2, 3]);
      line(c, [a, b], pt(selected().list[cursor]), "#ffe5b7", 1.5);
      c.setLineDash([]);
    }
  }
  const order = [...runs.filter((r) => r.id !== focus), selected()];
  for (const r of order) {
    const f = r.id === focus;
    if (cursor < total) {
      c.beginPath();
      c.setLineDash([4, 6]);
      c.strokeStyle = r.color + (f ? "aa" : "66");
      c.lineWidth = f ? 2 : 1.5;
      for (let i = cursor; i <= total; i++) c.lineTo(...pt(r.list[i]));
      c.stroke();
      c.setLineDash([]);
      const [x, y] = pt(r.list[total]);
      circle(c, x, y, 3.5, "#0c1621", r.color, 1.4);
    }
    c.beginPath();
    for (let i = 0; i <= cursor; i++) c.lineTo(...pt(r.list[i]));
    c.lineWidth = f ? 8 : 5;
    c.strokeStyle = r.color + (f ? "1a" : "0b");
    c.stroke();
    c.lineWidth = f ? 2.7 : 1.85;
    c.strokeStyle = r.color + (f ? "ff" : "c5");
    c.stroke();
    if (f)
      for (let i = 1, second = 1; i <= cursor; i++) {
        if (timeAt(i) + 1e-7 < second) continue;
        const [x, y] = pt(r.list[i]);
        circle(c, x, y, 2.8, "#0c1922", r.color, 1.4);
        second++;
      }
  }
  const [ox, oy] = project(0, 0);
  circle(c, ox, oy, 7, "#0d1720", "#b3c5d6", 1.4);
  circle(c, ox, oy, 2.6, "#cddfec");
  txt(c, "起点", ox - 12, oy, "#a9bfd2", 11, "right", sans);
  const labels = [];
  function angle(deg) {
    return Math.atan2(Math.sin(deg * rad), Math.cos(deg * rad) * tilt) / rad;
  }
  for (const r of order) {
    const s = r.list[cursor],
      [x, y] = pt(s),
      f = r.id === focus;
    const [radius, halfHeight] = r.p.capsule;
    const bodyRadius = clamp(radius * scale, 4, 50),
      height = oblique
        ? clamp((2 * halfHeight - 2 * radius) * scale * Math.sqrt(1 - tilt * tilt), 0, 110)
        : 0;
    if (f) fan(c, x, y - height, angle(s[I.camera_yaw]), clamp(4 * d * 0.23, 50, 98), "#e4f0ff");
    if (oblique) {
      c.save();
      c.translate(x, y);
      c.scale(1, 0.61);
      circle(c, 0, 0, bodyRadius + 2, "#0007", r.color + "55");
      c.restore();
      const gradient = c.createLinearGradient(x - bodyRadius, 0, x + bodyRadius, 0);
      gradient.addColorStop(0, r.color + "70");
      gradient.addColorStop(0.36, r.color);
      gradient.addColorStop(1, "#273c50");
      line(c, [x, y], [x, y - height], gradient, bodyRadius * 2);
    }
    const r0 = oblique ? bodyRadius : clamp(bodyRadius, 4, 18);
    if (f) {
      circle(c, x, y - height, r0 + 5, null, r.color + "99", 1);
      if (!oblique && bodyRadius > 18) circle(c, x, y, bodyRadius, r.color + "0e", r.color + "44");
    }
    circle(c, x, y - height, r0, r.color, "#0d1c26", 1.8);
    if (f) {
      const a = angle(s[I.character_yaw]);
      arrow(c, x, y - height, a, r0 + 19, r.color, 2.8, 9);
      circle(c, x, y - height, 2.3, "#10261e");
      if (s[I.speed] > 0.01) {
        const v = angle(Math.atan2(s[I.vy], s[I.vx]) / rad);
        if (Math.abs(Math.sin(((a - v) * rad) / 2)) > 0.055)
          arrow(c, x, y, v, clamp(s[I.speed] * 0.11 * scale, 23, 64), "#adcaed", 1.7, 7);
      }
    }
    if (x >= 0 && x < w && y >= 0 && y < h)
      labels.push({ x, y: y - height, color: r.color, name: r.p.name, f });
  }
  labels.sort((a, b) => a.y - b.y);
  const crowded =
    labels.length > 1 && labels.every((l) => Math.hypot(l.x - labels[0].x, l.y - labels[0].y) < 14);
  const boxes = [];
  for (const l of labels) {
    if (crowded && !l.f) continue;
    if (!wide && !l.f) continue;
    c.font = "600 12px " + sans;
    const bw = c.measureText(l.name).width + 17;
    let left = l.x > w * 0.62,
      px = clamp(l.x + (left ? -bw - 25 : 25), 8, w - bw - 12),
      py = clamp(l.y - 20, 50, h - 34);
    for (let k = 0; k < 12; k++) {
      if (
        !boxes.some(
          (d) => py - 13 < d[1] + 13 && py + 13 > d[1] - 13 && px < d[0] + d[2] + 4 && px + bw + 4 > d[0],
        )
      )
        break;
      py += 27;
      if (py > h - 30) py = clamp(l.y - 48 - 10 * k, 48, h - 28);
    }
    line(c, [l.x, l.y], [left ? px + bw : px, py], l.color + "80");
    label(c, l.name, px, py, l.color);
    boxes.push([px, py, bw]);
  }
  const sX = w - 25 - d,
    sY = h - 22;
  for (const z of [sX, sX + d]) line(c, [z, sY - 4], [z, sY + 4], "#a3b6cb", 1.4);
  line(c, [sX, sY], [sX + d, sY], "#a3b6cb", 1.4);
  txt(c, unit < 100 ? unit + " cm" : unit / 100 + " m", sX + d / 2, sY - 13, "#b8cee2", 11, "center");
  if (wide) {
    const x = 42,
      y = 102;
    arrow(c, x, y, 0, 24, "#8db2c8", 1.1, 6);
    arrow(c, x, y, 90, 24, "#8db2c8", 1.1, 6);
    txt(c, "X", x, y - 33, "#a6c2d8", 11, "center");
    txt(c, "Y", x + 29, y, "#a6c2d8", 11);
  }
}
function drawPlot() {
  const [c, w, h] = surface($plot),
    field = $("metric").value;
  const m = I[field],
    factor = field === "speed" || field === "distance" ? 0.01 : 1;
  const left = 33,
    right = w - 12,
    top = 9,
    bottom = h - 24;
  let min = 0,
    max = 0;
  for (const { list } of runs)
    for (const s of list) {
      const v = s[m] * factor;
      min = Math.min(min, v);
      max = Math.max(max, v);
    }
  if (max - min < 0.1) max = min + 1;
  if (field.includes("yaw") && field !== "yaw_step") {
    min = -180;
    max = 180;
  }
  const projectTime = (t) => left + ((right - left) * t) / (timeAt(total) || 1);
  const projectX = (i) => projectTime(timeAt(i)),
    projectY = (v) => bottom - ((bottom - top) * (v - min)) / (max - min);
  for (let t = 0; t <= 2; t++) {
    const v = min + ((max - min) * t) / 2,
      y = projectY(v);
    line(c, [left, y], [right, y], "#32425292");
    txt(c, fmt(v, max < 10 ? 1 : 0), left - 8, y, "#8da1b7", 10, "right");
  }
  const seconds = timeAt(total),
    u = gridUnit(seconds / Math.max(2, (right - left) / 85)) || 1;
  for (let i = 0; i <= seconds + 0.0001; i += u) {
    const x = projectTime(i);
    txt(c, Number(i.toFixed(2)) + "s", x, bottom + 15, "#8da1b7", 10, "center");
  }
  if (!runtimeMode) {
    let t = 0;
    for (const [keys, dur] of segments) {
      const x = projectTime(t);
      t += dur;
      if (x > left + 1) {
        c.setLineDash([2, 4]);
        line(c, [x, top], [x, bottom], "#8294ad47");
        c.setLineDash([]);
      }
      if (projectTime(t) - x > 42)
        txt(c, keys || "松开", (x + projectTime(t)) / 2, top + 8, "#abbdcfaa", 10, "center");
    }
  }
  for (const r of [...runs.filter((r) => r.id !== focus), selected()]) {
    c.beginPath();
    for (let i = 0; i <= total; i++) {
      const x = projectX(i),
        y = projectY(r.list[i][m] * factor);
      if (!i || (field.endsWith("yaw") && Math.abs(r.list[i - 1][m] - r.list[i][m]) > 180)) c.moveTo(x, y);
      else c.lineTo(x, y);
    }
    c.strokeStyle = r.color + (r.id === focus ? "ff" : "a4");
    c.lineWidth = r.id === focus ? 2 : 1.25;
    c.stroke();
  }
  const x = projectX(cursor),
    y = projectY(selected().list[cursor][m] * factor);
  line(c, [x, 2], [x, bottom + 5], "#e2f4ff", 1.3);
  circle(c, x, y, 4.6, focusColor, "#142234", 2);
}
function render() {
  dirty = false;
  const r = selected(),
    s = r.list[cursor],
    cmd = timeline[cursor];
  $("status").textContent = live
    ? "手动操作"
    : playing
      ? "播放中"
      : timeline[0].initial
        ? "输入回放"
        : runtimeMode
          ? "手动回放"
          : "轨迹回放";
  $("counter").textContent = String(cursor).padStart(3, "0") + " / " + total + " 帧";
  $("time").innerHTML = fmt(timeAt(cursor)) + "s <span>/ " + fmt(timeAt(total)) + "s</span>";
  $("scrub").max = Math.round(timeAt(total) * 1e6);
  $("scrub").value = Math.round(timeAt(cursor) * 1e6);
  $("scrub").setAttribute("aria-valuetext", fmt(timeAt(cursor), 3) + " 秒");
  for (const runner of runs) {
    const a = runner.list[cursor];
    runner.button.children[1].textContent = fmt(a[I.speed] / 100);
    runner.button.children[2].textContent = fmt(a[I.distance] / 100);
  }
  for (const k of $$("#keys kbd")) k.classList.toggle("on", cmd.keys.includes(k.textContent));
  $("input").textContent = cmd.keys || (cmd.f || cmd.r ? "摇杆" : "松开");
  const moving = s[I.speed] > 0.0001;
  $("gait").textContent = gaitNames[cmd.gait] + (cmd.yaw || cmd.pitch ? " · 转镜头" : "");
  $("movement").textContent = !moving ? "静止" : s[I.brake] ? "制动中" : gaitNames[cmd.gait];
  $("v").textContent = fmt(s[I.speed] * 0.01);
  $("dr").textContent = fmt(Math.hypot(s[I.x], s[I.y]) / 100);
  $("yaw").textContent = degrees(s[I.character_yaw]);
  $("look").textContent = degrees(s[I.camera_yaw]);
  $("pitch").textContent = degrees(s[I.camera_pitch]);
  $("velangle").textContent = moving ? degrees(Math.atan2(s[I.vy], s[I.vx]) / rad) : "—";
  $("position").textContent = fmt(s[I.x] / 100) + " / " + fmt(s[I.y] / 100);
  $("velocity").textContent = fmt(s[I.vx] / 100) + " / " + fmt(s[I.vy] / 100);
  $("cap").textContent = fmt(r.p.speeds[cmd.gait] / 100);
  $("acc").textContent = fmt(Math.hypot(s[I.ax], s[I.ay]) / 100);
  const limit = r.p.delays[s[I.camera_mode]],
    active = s[I.yaw_active];
  $("autoState").textContent = !opt.assist
    ? "关闭"
    : cmd.look > 0
      ? "手动调整"
      : !active
        ? "等待中"
        : s[I.yaw_step]
          ? "回正中"
          : "已激活";
  $("autoState").style.color = active ? focusColor : "";
  $("timer").textContent = opt.assist ? fmt(s[I.yaw_timer]) + " / " + fmt(limit, 1) + " s" : "已禁用";
  $("fill").style.width =
    (opt.assist ? (active ? 100 : clamp((s[I.yaw_timer] / limit) * 100, 0, 100)) : 0) + "%";
  $("yawStep").textContent = fmt(s[I.yaw_step], 3) + "°/帧";
  $("model").textContent =
    (DATA.pc
      ? "PC " + DATA.pc.names[opt.view] + " · 俯仰 " + cameraBounds(focus).join("° 到 ") + "° · "
      : "PC 1.0.0.28 配置 · 安卓候选模型 · ") + (timeline[0].initial ? "原始采样间隔" : opt.hz + " Hz");
  $("tilt").title =
    "预览胶囊体半径 " +
    r.p.capsule[0] +
    " cm，半高 " +
    r.p.capsule[1] +
    " cm" +
    (r.p.capsule[2] ? "（角色覆盖）" : "（候选默认值）");
  $("refInfo").hidden = !overlay;
  if (overlay) {
    const ref = referenceAt(timeAt(cursor));
    $("refInfo").firstChild.textContent = ref
      ? "对照偏差 " + fmt(Math.hypot(ref.x - s[I.x], ref.y - s[I.y]) / 100) + " m"
      : "超出对照时间";
  }
  drawScene();
  drawPlot();
  drawDial(s);
}

const dialog = $("dialog");
function modal(title, html, apply, submit = "应用") {
  setPlay(false);
  $("dialogTitle").textContent = title;
  $("body").innerHTML = html;
  $("alert").textContent = "";
  $("confirm").textContent = submit;
  $("cancel").hidden = !apply;
  dialog.showModal();
  $("dialogForm").onsubmit = (e) => {
    e.preventDefault();
    try {
      if (apply) apply();
      dialog.close();
    } catch (err) {
      $("alert").textContent = err.message;
    }
  };
}
$("cancel").onclick = $("close").onclick = () => dialog.close();
$("pick").onclick = () => {
  modal(
    "选择对照角色",
    '<p>同时对比 1–6 个角色，点右侧角色行可切换焦点。此处数值为普通奔跑上限。</p><div class="options"></div>',
    () => {
      const checked = $$(".choice input:checked").map((v) => Number(v.value));
      if (checked.length < 1 || checked.length > 6) throw Error("请选择 1–6 个角色");
      ids = [...ids.filter((i) => checked.includes(i)), ...checked.filter((i) => !ids.includes(i))];
      calculate();
    },
  );
  for (const p of DATA.profiles) {
    const el = document.createElement("label");
    el.className = "choice";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = ids.includes(p.id);
    box.value = p.id;
    el.append(box);
    const desc = document.createElement("span");
    desc.textContent = p.name;
    const tip = document.createElement("small");
    tip.textContent = " · " + fmt(p.speeds[1] / 100);
    desc.append(tip);
    el.append(desc);
    document.querySelector(".options").append(el);
  }
};
$("settings").onclick = () => {
  const options = [
    ["initialBody", "初始角色朝向 (°)", -180, 180],
    ["initialCam", "初始镜头朝向 (°)", -180, 180],
    ["initialPitch", "初始俯仰 (°)", ...cameraBounds(focus)],
    ["initialIdle", "初始未操作时长 (s)", 0, 120],
    ["friction", "制动摩擦倍率", 0, 10],
    ["sensitivity", "拖动灵敏度 (°/px)", 0.01, 2],
  ];
  const controls = options
    .map(
      ([k, t, l, u]) =>
        '<label class="setting">' +
        t +
        '<input id="cfg-' +
        k +
        '" type="number" required step="any" min="' +
        l +
        '" max="' +
        u +
        '" value="' +
        opt[k] +
        '"></label>',
    )
    .join("");
  modal(
    "仿真参数",
    "<p>修改后会从起点重新计算全部角色。制动倍率和镜头输入是可校准的假设。</p>" +
      '<label class="setting">物理帧率<select id="hz">' +
      [30, 60, 120]
        .map(
          (h) => '<option value="' + h + '" ' + (opt.hz === h ? "selected" : "") + ">" + h + " Hz</option>",
        )
        .join("") +
      "</select></label>" +
      '<label class="setting">启用自动回正<input type="checkbox" id="assist" ' +
      (opt.assist ? "checked" : "") +
      "></label>" +
      (DATA.pc
        ? '<label class="setting">PC 镜头限位<select id="pcCam"></select></label><p id="pcHint"></p>'
        : "") +
      controls,
    () => {
      if (runtimeMode && Number($("hz").value) !== opt.hz)
        throw Error("录制回放保留原始帧率，请先切回预设序列");
      if (DATA.pc) {
        const view = $("pcCam").value;
        const [a, b] = cameraBounds(focus, view);
        const current = timeline[0].initial?.camera_pitch ?? Number($("cfg-initialPitch").value);
        if (current < a || current > b) throw Error("初始俯仰超出所选镜头范围");
        opt.view = view;
      }
      opt.hz = Number($("hz").value);
      opt.assist = $("assist").checked;
      for (const [k] of options) opt[k] = Number($("cfg-" + k).value);
      if (runtimeMode) calculate();
      else reload(true);
    },
    "重新模拟",
  );
  if (DATA.pc) {
    for (const [k, v] of Object.entries(DATA.pc.names)) $("pcCam").add(new Option(v, k));
    $("pcCam").value = opt.view;
    $("pcCam").onchange = () => {
      const name = $("pcCam").value,
        [lo, hi] = cameraBounds(focus, name),
        [base, mobile] = DATA.pc.lags[focus][name];
      const input = $("cfg-initialPitch");
      input.min = lo;
      input.max = hi;
      if (!timeline[0].initial) input.value = clamp(Number(input.value), lo, hi);
      $("pcHint").textContent =
        "俯仰 " +
        lo +
        "° 到 " +
        hi +
        "°。旋转滞后参数为 PC " +
        base +
        "，移动端 " +
        mobile +
        "。本页仅应用限位，不推断渲染滞后公式或自动切换镜头。";
    };
    $("pcCam").onchange();
  }
  if (runtimeMode) $("hz").disabled = true;
  if (timeline[0].initial)
    for (const k of ["initialBody", "initialCam", "initialPitch", "initialIdle"])
      $("cfg-" + k).disabled = true;
};
function addRow(s = ["W", 1, "Run", 0, 0]) {
  const el = document.createElement("div");
  el.className = "line segment";
  el.innerHTML =
    '<select aria-label="按键"></select><select aria-label="步态"></select>' +
    ["时长", "水平转角", "垂直转角"]
      .map(
        (k, i) =>
          '<input type="number" aria-label="' +
          k +
          '" value="' +
          s[[1, 3, 4][i]] +
          '" required min="' +
          (i ? -1080 : 0.05) +
          '" max="' +
          (i ? 1080 : 30) +
          '" step="any">',
      )
      .join("") +
    '<button type="button" title="删除操作" aria-label="删除操作">×</button>';
  for (const key of ["W", "A", "S", "D", "W+A", "W+D", "S+A", "S+D", ""])
    el.children[0].add(new Option(key || "松开", key));
  DATA.gaits.forEach((g, i) => el.children[1].add(new Option(gaitNames[i], g)));
  el.children[0].value = s[0];
  el.children[1].value = s[2];
  el.lastChild.onclick = () => el.remove();
  $("lines").append(el);
}
$("edit").onclick = () => {
  modal(
    "编辑操作序列",
    "<p>角度为整段总增量，未满一帧的尾段按实际时长计算。最多 120 秒。</p>" +
      '<div class="line"><span>按键</span><span>步态</span><span>秒</span><span>水平 °</span><span>俯仰 °</span></div><div id="lines"></div><button id="new" type="button">＋ 添加操作</button>',
    () => {
      const segs = $$(".segment").map((row) => {
        const [k, g, d, a, b] = row.children;
        return [k.value, Number(d.value), g.value, Number(a.value), Number(b.value)];
      });
      if (!segs.length || segs.reduce((v, a) => v + a[1], 0) > 120)
        throw Error("请保留至少一项，且总时长不超过 120 秒");
      let custom = DATA.cases.find((c) => c.id === "custom");
      if (!custom) {
        custom = { id: "custom", title: "自定义" };
        DATA.cases.push(custom);
        $("case").add(new Option("自定义", "custom"));
      }
      custom.segments = segs;
      $("case").value = "custom";
      segments = segs;
      reload();
      seek(0);
      setPlay(true);
    },
    "运行序列",
  );
  for (const s of segments) addRow(s);
  $("new").onclick = () => addRow();
};
$("help").onclick = () =>
  modal(
    "如何使用",
    [
      "<b>看轨迹</b>　实线表示已走过的路径，虚线是余下轨迹。角色箭头表示身体朝向，浅色扇形表示镜头方向，蓝灰箭头表示速度方向。斜视模式的胶囊体用于示意，绘制设有最小可见尺寸。",
      "<b>回放</b>　拖动下方曲线可定位到任意帧，空格播放或暂停，左右键逐帧检查。鼠标滚轮缩放地图，拖动平移。点击角色行切换数据。",
      "<b>手动操作</b>　点击手动操作后用 WASD 或手柄左摇杆移动，Shift 冲刺，" +
        (DATA.pc ? "左 Ctrl 切换步行" : "Alt 步行") +
        "，拖动或右摇杆转动镜头。所有角色接收相同指令，Esc 结束并保留最多 60 秒回放。",
      "<b>对照</b>　可导入含 time、x、y 的 CSV，单位为秒和厘米。白色虚线为平移至原点的参考轨迹，按时间插值，坐标轴不旋转。导入包含完整输入和朝向的单角色文件后，可点「按输入重放」，仅用首帧初始化，逐帧应用输入与采样间隔。",
      "<b>边界</b>　平地无碰撞，+X 向上，+Y 向右。系统读取 PC 1.0.0.28 的配置和曲线，采用安卓数值参考与候选运动模型。起步、转身、输入响应和制动参数尚待实机校准。",
    ]
      .map((p) => "<p>" + p + "</p>")
      .join(""),
    null,
    "知道了",
  );
$("download").onclick = () => {
  const r = selected(),
    header = [
      ...(DATA.pc ? ["source", "build", "view"] : []),
      "character",
      "keys",
      "forward",
      "right",
      "camera_dx",
      "camera_dy",
      "look_activity",
      ...DATA.states,
    ];
  const rows = r.list.map((s, i) => {
    const t = timeline[i],
      a = Array.from(s);
    a[I.gait] = DATA.gaits[a[I.gait]];
    return [
      ...(DATA.pc ? ["simulation", DATA.pc.version, opt.view] : []),
      r.p.name,
      t.keys,
      t.f,
      t.r,
      t.yaw,
      t.pitch,
      t.look,
      ...a,
    ].join(",");
  });
  const file = new Blob(["\ufeff" + header.join(",") + "\r\n" + rows.join("\r\n")], {
    type: "text/csv;charset=utf-8",
  });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(file);
  link.download =
    r.p.name +
    "-" +
    (timeline[0].initial ? "replay" : (runtimeMode ? "live" : $("case").value) + "-" + opt.hz + "hz") +
    ".csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 3000);
};
function referenceAt(t) {
  const a = overlay.points;
  if (t > a.at(-1).time + 1e-6) return null;
  let low = 0,
    high = a.length - 1;
  while (high - low > 1) {
    const mid = (low + high) >> 1;
    if (a[mid].time <= t) low = mid;
    else high = mid;
  }
  const p = a[low],
    q = a[high],
    d = (t - p.time) / (q.time - p.time);
  return { x: p.x + (q.x - p.x) * d, y: p.y + (q.y - p.y) * d };
}
$("upload").onclick = () => $("csv").click();
function importControls(cols, lines, points) {
  if (points.length > 15000) throw Error("输入回放上限为 15000 帧，请将较长的轨迹分段");
  const byKey = indexes(cols);
  const cell = (r, k) => r[byKey[k]]?.replaceAll('"', "").trim();
  const num = (r, k, limit, optional = false) => {
    const raw = cell(r, k);
    if (optional && !raw) return 0;
    const n = Number(raw);
    if (!raw || !Number.isFinite(n) || Math.abs(n) > limit) throw Error("输入回放列 " + k + " 超出范围");
    return n;
  };
  const first = lines[0].split(","),
    role = cell(first, "character");
  const p = DATA.profiles.find((q) => String(q.id) === role || q.name.toLowerCase() === role.toLowerCase());
  if (!p) throw Error("找不到对照角色，请检查 character 列");
  const cmds = lines.map((line, i) => {
    const r = line.split(",");
    // The first PC observation is an initial condition with no preceding input.
    if (DATA.pc && i === 0) {
      const initialGait = DATA.gaits.indexOf(cell(r, "gait") || cell(lines[1].split(","), "gait"));
      if (initialGait < 0) throw Error("缺少初始步态");
      return { ...cue("", 0, 0, 0, 0, initialGait, 0), at: points[0].time, dt: 0 };
    }
    const gait = DATA.gaits.indexOf(cell(r, "gait"));
    if (DATA.pc && byKey.view !== undefined && cell(r, "view") !== cell(first, "view"))
      throw Error("请按镜头状态拆分实测文件");
    if (cell(r, "character") !== role || gait < 0) throw Error("请使用同一角色，步态为 Walk / Run / Sprint");
    const f = num(r, "forward", 1),
      right = num(r, "right", 1);
    const look = num(r, "look_activity", 1e6);
    const dt = i ? points[i].time - points[i - 1].time : 0;
    if (look < 0 || (i && (dt < 1e-6 || dt > 0.25)))
      throw Error("检查活动强度和采样间隔，单帧需在 1 微秒至 0.25 秒之间");
    const keys = [f > 0 ? "W" : f < 0 ? "S" : "", right > 0 ? "D" : right < 0 ? "A" : ""]
      .filter(Boolean)
      .join("+");
    return {
      ...cue(keys, f, right, num(r, "camera_dx", 3600), num(r, "camera_dy", 3600), gait, look),
      at: points[i].time,
      dt,
    };
  });
  const initial = {};
  for (const k of ["character_yaw", "camera_yaw", "camera_pitch"]) initial[k] = num(first, k, 360);
  for (const k of ["vx", "vy", "yaw_idle"]) initial[k] = num(first, k, 1e6, true);
  const view = DATA.pc && byKey.view !== undefined ? cell(first, "view") || opt.view : opt.view;
  if (DATA.pc && !Object.hasOwn(DATA.pc.names, view)) throw Error("未识别的镜头状态");
  const [lo, hi] = cameraBounds(p.id, view);
  if (initial.camera_pitch > hi || initial.camera_pitch < lo || initial.yaw_idle < 0)
    throw Error("初始俯仰或空闲时长无效");
  opt.view = view;
  cmds[0].initial = initial;
  if (!ids.includes(p.id)) ids = [p.id, ...ids].slice(0, 6);
  focus = p.id;
  if (!$("fileOption")) {
    const option = new Option("输入回放", "file");
    option.disabled = true;
    option.id = "fileOption";
    $("case").add(option);
  }
  $("case").value = "file";
  runtimeMode = true;
  timeline = cmds;
  calculate();
  seek(total);
}
$("csv").onchange = async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  e.target.value = "";
  try {
    if (f.size > 24 * 1024 * 1024) throw Error("对照 CSV 请控制在 24 MB 内");
    const lines = (await f.text()).trim().split(/\r?\n/);
    const cols = lines
      .shift()
      .split(",")
      .map((k) => k.trim().replaceAll('"', ""));
    if (!["time", "x", "y"].every((k) => cols.includes(k)) || lines.length < 2 || lines.length > 100000)
      throw Error("需 2–100000 帧，包含 time、x、y 列");
    const idx = ["time", "x", "y"].map((k) => cols.indexOf(k));
    let last = -Infinity;
    const ps = lines.map((line) => {
      const row = line.split(",");
      const [time, x, y] = idx.map((i) => {
        const cell = (row[i] || "").trim().replaceAll('"', "");
        return cell ? Number(cell) : NaN;
      });
      if (![time, x, y].every((v) => Number.isFinite(v) && Math.abs(v) < 1e13) || time <= last)
        throw Error("坐标必须是数值，时间需要严格递增");
      last = time;
      return { time, x, y };
    });
    const { time, x, y } = ps[0];
    overlay = { points: ps.map((p) => ({ time: p.time - time, x: p.x - x, y: p.y - y })) };
    setPlay(false);
    $("refInfo").replaceChildren(document.createTextNode("导入对照"));
    if (
      [
        "character",
        "gait",
        "forward",
        "right",
        "camera_dx",
        "camera_dy",
        "look_activity",
        "character_yaw",
        "camera_yaw",
        "camera_pitch",
      ].every((k) => cols.includes(k))
    ) {
      const replay = document.createElement("button");
      replay.textContent = "按输入重放";
      replay.style.color = "var(--mint)";
      replay.onclick = () => {
        try {
          importControls(cols, lines, overlay.points);
          replay.remove();
        } catch (err) {
          message(err.message);
        }
      };
      $("refInfo").append(replay);
    }
    const remove = document.createElement("button");
    remove.textContent = "×";
    remove.title = "移除对照";
    remove.onclick = () => {
      overlay = null;
      home();
    };
    $("refInfo").append(remove);
    home();
  } catch (err) {
    message(err.message);
  }
};

function liveInput() {
  let f = +held.has("KeyW") - held.has("KeyS"),
    r = +held.has("KeyD") - held.has("KeyA");
  let gait =
    held.has("ShiftLeft") || held.has("ShiftRight") ? 2 : (DATA.pc ? pcWalking : held.has("AltLeft")) ? 0 : 1;
  let k = ["W", "S", "A", "D"].filter((c) => held.has("Key" + c)).join("+");
  let yaw = dx * opt.sensitivity,
    pitch = -dy * opt.sensitivity;
  dx = dy = 0;
  const pad = navigator.getGamepads?.()?.[0];
  if (pad) {
    const axis = (i) => (Math.abs(pad.axes[i] || 0) > 0.14 ? pad.axes[i] : 0);
    if (!k) {
      f = -axis(1);
      r = axis(0);
    }
    yaw += (axis(2) * 180) / opt.hz;
    pitch -= (axis(3) * 120) / opt.hz;
    if (pad.buttons[0]?.pressed) gait = 2;
  }
  return cue(k, clamp(f, -1, 1), clamp(r, -1, 1), clamp(yaw, -360, 360), clamp(pitch, -180, 180), gait);
}
function manualTick() {
  if (total >= 60 * opt.hz) {
    manual(false);
    message("已达到 60 秒，录制已结束");
    return;
  }
  const input = liveInput();
  timeline.push(input);
  for (const r of runs) {
    loadConfig(r.p);
    state.set(r.list.at(-1));
    r.list.push(tick(input));
  }
  total++;
  cursor = total;
  dirty = true;
}
function manual(on) {
  live = on;
  pcWalking = false;
  held.clear();
  drag = null;
  dx = dy = 0;
  setPlay(false);
  if (on) {
    overlay = null;
    runtimeMode = true;
    timeline = [cue("", 0, 0, 0, 0, 1)];
    $("case").selectedIndex = -1;
    for (const r of runs) r.list = [startState()];
    total = cursor = 0;
    home();
  } else if (!total) manualTick();
  $("hint").hidden = !on;
  $("manual").classList.toggle("on", on);
  $("manual").querySelector("span").textContent = on ? "结束录制" : "手动操作";
  for (const id of [
    "pick",
    "upload",
    "edit",
    "case",
    "settings",
    "scrub",
    "prev",
    "next",
    "rewind",
    "rate",
    "play",
    "help",
    "download",
  ])
    $(id).disabled = on;
  if (!on && runtimeMode) {
    if (!$("liveOption")) {
      const option = new Option("手动回放", "recording");
      option.disabled = true;
      option.id = "liveOption";
      $("case").add(option);
    }
    $("case").value = "recording";
  }
  dirty = true;
}
$("manual").onclick = () => {
  manual(!live);
  $("manual").blur();
};
window.addEventListener("keydown", (e) => {
  if (live && DATA.pc && !dialog.open && e.code === "ControlLeft") {
    e.preventDefault();
    if (!e.repeat) pcWalking = !pcWalking;
    return;
  }
  if (dialog.open || e.ctrlKey || e.metaKey) return;
  if (live) {
    if (e.code === "Escape") {
      manual(false);
      return;
    }
    if (["KeyW", "KeyA", "KeyS", "KeyD", "ShiftLeft", "ShiftRight", "AltLeft"].includes(e.code)) {
      e.preventDefault();
      held.add(e.code);
    }
  } else if (!isEditable(e.target)) {
    if (e.code === "Space") {
      e.preventDefault();
      if (!e.repeat) toggle();
    }
    if (e.code === "ArrowRight" || e.code === "ArrowLeft") {
      e.preventDefault();
      setPlay(false);
      seek(cursor + (e.code === "ArrowRight" ? 1 : -1));
    }
  }
});
window.addEventListener("keyup", (e) => held.delete(e.code));
window.addEventListener("blur", () => {
  held.clear();
  drag = null;
  dx = dy = 0;
  if (live) manual(false);
  if (playing) setPlay(false);
});
$map.addEventListener(
  "wheel",
  (e) => {
    e.preventDefault();
    zoom = clamp(zoom * Math.exp(-e.deltaY * 0.0015), 0.25, 20);
    dirty = true;
  },
  { passive: false },
);
$map.onpointerdown = (e) => {
  drag = [e.clientX, e.clientY];
  $map.setPointerCapture(e.pointerId);
};
$map.onpointermove = (e) => {
  if (!drag) return;
  const a = e.clientX - drag[0],
    b = e.clientY - drag[1];
  if (live) {
    dx += a;
    dy += b;
  } else {
    pan[0] += a;
    pan[1] += b;
  }
  drag = [e.clientX, e.clientY];
  dirty = true;
};
$map.onpointerup =
  $map.onpointercancel =
  $map.onlostpointercapture =
    () => {
      drag = null;
    };
window.addEventListener("resize", () => (dirty = true));
const observer = new ResizeObserver(() => (dirty = true));
observer.observe($map);
observer.observe($dial);
observer.observe($plot);
function animate(t) {
  if (live || playing) {
    if (now) debt += Math.min(0.2, (t - now) / 1000) * (live ? 1 : Number($("rate").value));
    now = t;
    if (live) {
      while (debt >= 1 / opt.hz && live) {
        debt -= 1 / opt.hz;
        manualTick();
      }
    } else {
      while (cursor < total && debt >= timeAt(cursor + 1) - timeAt(cursor)) {
        debt -= timeAt(cursor + 1) - timeAt(cursor);
        seek(cursor + 1);
      }
      if (cursor >= total) setPlay(false);
    }
  }
  if (dirty) render();
  requestAnimationFrame(animate);
}
loadCase();
render();
requestAnimationFrame(animate);
