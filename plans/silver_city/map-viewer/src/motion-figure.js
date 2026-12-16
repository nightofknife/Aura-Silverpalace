// Original jointed reference figure. The recorded body pose drives its root.
// Limb motion is procedural, with a two-link leg solution and planted-foot phase.
import * as T from 'three';

const up = new T.Vector3(0, 1, 0);
const clamp = (x, a, b) => Math.max(a, Math.min(x, b));

export function referenceFigure(scene) {
  const root = new T.Group(),
    torso = new T.Group();
  root.add(torso);
  scene.add(root);
  const enamel = new T.MeshStandardMaterial({ color: 0xe7f3fa, roughness: 0.68 });
  const teal = new T.MeshStandardMaterial({ color: 0x29e0b2, roughness: 0.45 });
  const dark = new T.MeshStandardMaterial({ color: 0x173046, roughness: 0.65 });
  const gold = new T.MeshStandardMaterial({ color: 0xffaa49 });
  scene.add(new T.HemisphereLight(0xffffff, 0x93c0c8, 1.8));
  const sun = new T.DirectionalLight(0xfff5e5, 2.6);
  sun.position.set(3, 7, 4);
  scene.add(sun);
  function ell(parent, mat, x, y, z, a, b, c) {
    const m = new T.Mesh(new T.SphereGeometry(1, 16, 12), mat);
    m.position.set(x, y, z);
    m.scale.set(a, b, c);
    parent.add(m);
    return m;
  }
  function bone(parent, mat, top, bottom) {
    const m = new T.Mesh(new T.CylinderGeometry(top, bottom, 1, 12), mat);
    parent.add(m);
    return (a, b) => {
      const offset = b.clone().sub(a);
      m.position.copy(a).lerp(b, 0.5);
      m.scale.y = offset.length();
      m.quaternion.setFromUnitVectors(up, offset.normalize());
    };
  }
  ell(torso, dark, 0, 0.04, 0, 0.143, 0.14, 0.19);
  ell(torso, teal, 0, 0.31, 0, 0.157, 0.285, 0.226);
  ell(torso, dark, 0, 0.56, 0, 0.076, 0.105, 0.072);
  ell(torso, enamel, 0.01, 0.7, 0, 0.124, 0.152, 0.119);
  ell(torso, dark, 0.09, 0.705, 0, 0.065, 0.056, 0.108);
  ell(torso, gold, -0.148, 0.36, 0, 0.034, 0.118, 0.066);
  const limbs = [-1, 1].map((side) => {
    const z = 0.105 * side,
      leg = bone(root, dark, 0.097, 0.071),
      shin = bone(root, enamel, 0.074, 0.046);
    const knee = ell(root, teal, 0, 0, z, 0.073, 0.074, 0.071);
    const shoe = ell(root, dark, 0, 0, z, 0.148, 0.064, 0.076);
    const arm = bone(torso, enamel, 0.072, 0.055),
      lower = bone(torso, teal, 0.055, 0.04);
    const hand = ell(torso, dark, 0, 0, z, 0.052, 0.072, 0.05);
    ell(torso, enamel, 0, 0.47, 0.226 * side, 0.083, 0.088, 0.079);
    return (phase, power, pace, hipY, step, stance) => {
      const t = (phase + (side > 0 ? 0.5 : 0)) % 1;
      const swing = clamp((t - stance) / (1 - stance), 0, 1);
      const reach = step * (t < stance ? 0.5 - t / stance : -0.5 * Math.cos(Math.PI * swing));
      const lift = Math.sin(Math.PI * swing) * (0.12 + 0.31 * pace) * power;
      const hip = new T.Vector3(0, hipY, z),
        ankle = new T.Vector3(reach, 0.09 + lift, z);
      const axis = ankle.clone().sub(hip),
        len = axis.length();
      const bend = Math.sqrt(Math.max(0.001, 0.445 ** 2 - (len / 2) ** 2));
      const joint = hip
        .clone()
        .lerp(ankle, 0.5)
        .addScaledVector(new T.Vector3(-axis.y, axis.x, 0).normalize(), bend);
      leg(hip, joint);
      shin(joint, ankle);
      knee.position.copy(joint);
      shoe.position.copy(ankle);
      shoe.position.x += 0.048;
      shoe.position.y -= 0.015;
      shoe.rotation.z = lift * -1.45;
      const shoulder = new T.Vector3(0, 0.47, side * 0.23);
      const theta = -0.14 - power * (0.43 + 0.44 * pace) * Math.cos(2 * Math.PI * (t - 0.045));
      const elbow = shoulder
        .clone()
        .add(new T.Vector3(0.286 * Math.sin(theta), -0.286 * Math.cos(theta), 0.035 * side));
      const phi = theta + 0.36 + power * (0.25 + pace * 0.84);
      const wrist = elbow
        .clone()
        .add(new T.Vector3(0.254 * Math.sin(phi), -0.254 * Math.cos(phi), -0.027 * side));
      arm(shoulder, elbow);
      lower(elbow, wrist);
      hand.position.copy(wrist);
    };
  });
  return (frame, point, visible) => {
    root.visible = visible;
    if (!visible) return;
    root.position.copy(point);
    root.position.y += 0.035;
    root.rotation.y = (frame.yaw * Math.PI) / 180;
    const speed = frame.v / 100,
      phase = frame.stride || 0,
      pace = clamp((speed - 1.4) / 5.5, 0, 1);
    const power = clamp(speed / 1.1, 0, 1),
      stance = 0.57 - 0.33 * pace;
    const step = Math.min(1.02, speed * (frame.cycle || 1) * stance);
    const hipY = 0.947 + power * (0.035 * Math.cos(4 * Math.PI * phase) - 0.13 * step * step);
    torso.position.y = hipY;
    torso.rotation.z = -0.035 - 0.19 * pace + clamp(-(frame.accel || 0) / 13000, -0.15, 0.11);
    torso.rotation.y = 0.115 * power * Math.cos(2 * Math.PI * phase);
    for (const animate of limbs) animate(phase, power, pace, hipY, step, stance);
  };
}
