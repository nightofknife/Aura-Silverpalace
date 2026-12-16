import { WorldRun } from '../scripts/motion-surface.mjs';
import { cameraTrial, lookRate } from '../scripts/look-drive.mjs';

const $ = (id) => document.getElementById(id);
const modes = { stop: '停住', walk: '步行', run: '跑步', sprint: '冲刺' };
const fmt = (n) => (n > 0 ? '+' : '') + n.toFixed(2);
const templates = {
  bend: [
    [24, 'run', 0, 0],
    [20, 'run', 1, 0.25],
    [15, 'run', 0, 0],
  ],
  spin: [[120, 'stop', -1, 0]],
  pulse: [
    [8, 'stop', 1, 0.5],
    [4, 'stop', 0, 0.5],
    [2, 'stop', 0, 0],
    [2, 'stop', -1, 0],
    [8, 'stop', 0, 0],
  ],
  pace: [
    [16, 'run', 0, 0],
    [24, 'walk', -1, 0],
    [20, 'run', 0, -0.25],
    [24, 'sprint', 0.3, 0.2],
    [12, 'run', 0, 0],
  ],
};
let list = templates.bend.map((row) => row.slice()),
  index = 1;
export function installLookLab(surface, model, display, warning) {
  const { grid } = model.look;
  function shown() {
    const row = list[index];
    $('lookY').value = Math.round(row[2] * grid);
    $('lookP').value = Math.round(row[3] * grid);
    $('lookDuration').value = (row[0] / 20).toFixed(2);
    $('lookMode').value = row[1];
    $('lookPart').replaceChildren(
      ...list.map(
        ([ticks, gait, y, p], i) =>
          new Option(
            i + 1 + ' · ' + modes[gait] + ' ' + (ticks / 20).toFixed(2) + 's　' + fmt(y) + ' / ' + fmt(p),
            i,
          ),
      ),
    );
    $('lookPart').value = index;
    $('lookDelete').disabled = list.length === 1;
  }
  const updateLabels = () => {
    const { gain } = lookRate(model.look, $('lookGain').value);
    for (const id of ['lookY', 'lookP']) {
      const value = Number($(id).value) / model.look.grid;
      const rate = gain * model.look.hz * (id === 'lookY' ? model.look.yaw : model.look.pitch);
      $(id + 'val').textContent = fmt(value) + ' · ' + (rate * value).toFixed(2) + '°/s';
    }
  };
  function simulate(jump = false) {
    try {
      const start = model.presets.plaza.feet_cm;
      const run = new WorldRun(surface, model, {
        markers: true,
        id: 1001,
        start,
        goal: start,
        gait: 1,
        yaw: 0,
        camera: 0,
      });
      cameraTrial(run, $('lookResponse').value, $('lookGain').value, list);
      updateLabels();
      run.look.segments = list.map((row) => row.slice());
      display(run, jump ? list.slice(0, index + 1).reduce((n, [t]) => n + 3 * t, 0) : 0);
    } catch (e) {
      warning(e.message, true);
    }
  }
  function change() {
    const duration = +$('lookDuration').value;
    const n = Math.round(duration * 20);
    if (!Number.isFinite(duration) || n < 1 || n > 1200 || Math.abs(duration - n / 20) > 0.000001) {
      shown();
      updateLabels();
      warning('时长为 0.05 至 60 秒，每格 0.05 秒', true);
      return;
    }
    if (list.reduce((acc, row, j) => acc + (j === index ? n : row[0]), 0) > 2400) {
      shown();
      updateLabels();
      warning('整组最多 120 秒', true);
      return;
    }
    list[index] = [n, $('lookMode').value, +$('lookY').value / grid, +$('lookP').value / grid];
    $('turnDemo').value = 'custom';
    shown();
    simulate(true);
  }
  $('turnDemo').onchange = () => {
    list = templates[$('turnDemo').value].map((x) => x.slice());
    index = list.length > 1 ? 1 : 0;
    shown();
    simulate();
  };
  $('lookPart').onchange = () => {
    index = +$('lookPart').value;
    shown();
    simulate(true);
  };
  $('lookY').oninput = $('lookP').oninput = updateLabels;
  for (const id of ['lookMode', 'lookDuration', 'lookY', 'lookP']) $(id).onchange = change;
  $('lookGain').onchange = $('lookResponse').onchange = () => simulate(true);
  $('lookClear').onclick = () => {
    $('lookY').value = $('lookP').value = 0;
    change();
  };
  $('lookAdd').onclick = () => {
    if (list.reduce((acc, row) => acc + row[0], 0) > 2380) {
      warning('没有足够的剩余时长添加 1 秒指令', true);
      return;
    }
    const gait = list[index][1];
    list.splice(++index, 0, [20, gait, 0, 0]);
    $('turnDemo').value = 'custom';
    shown();
    simulate(true);
  };
  $('lookDelete').onclick = () => {
    if (list.length === 1) return;
    list.splice(index, 1);
    index = Math.max(0, index - 1);
    $('turnDemo').value = 'custom';
    shown();
    simulate(true);
  };
  shown();
  updateLabels();
  return simulate;
}
// A single v2 pitch step is 0.032°. Keep the smallest pulse visible,
// including the 0.0075° yaw step in the 1× comparison.
function angle(degrees) {
  const value = Math.round(degrees * 10000) / 10000;
  return Number.isInteger(value) ? value.toFixed(1) : String(value);
}
export function showLookFrame(f) {
  $('lookNow').textContent =
    '请求' + modes[f.request] + '　水平 ' + fmt(f.lookYaw) + '　俯仰 ' + fmt(f.lookPitch);
  $('lookAngle').textContent = '累计 ' + angle(f.travel) + '°　俯仰 ' + angle(f.pitch) + '°';
  const current = f.phase === 'Idle' ? '静止' : ['步行', '跑步', '冲刺'][f.gait];
  $('lookMotion').textContent =
    '模拟' + current + '　控制 ' + angle(f.controlYaw) + '° / ' + angle(f.controlPitch) + '°';
  for (const i of ['lookFan', 'lookHand', 'lookBody'])
    $(i).setAttribute('transform', 'rotate(' + (i === 'lookBody' ? f.yaw : f.cam) + ' 32 32)');
}
export function lookCsv(run) {
  const head =
    'source,model,profile,response,gain,time_s,decision,gait_request,look_yaw,look_pitch,control_yaw_deg,control_pitch_deg,camera_yaw_deg,camera_pitch_deg,unwrapped_yaw_deg,body_deg,clip,x_cm,y_cm,z_cm,speed_cm_s,contact,model_gait,phase';
  const rows = run.frames.map((f) =>
    [
      'simulation',
      run.look.version,
      run.look.profile,
      run.look.response,
      run.look.gain,
      f.t,
      f.decision,
      f.request,
      f.lookYaw,
      f.lookPitch,
      f.controlYaw,
      f.controlPitch,
      f.cam,
      f.pitch,
      f.travel,
      f.yaw,
      f.clip,
      ...f.pos,
      f.v,
      Number(!!f.contact),
      run.actor.data.gaits[f.gait],
      f.phase,
    ].join(','),
  );
  return [head, ...rows].join('\n');
}
