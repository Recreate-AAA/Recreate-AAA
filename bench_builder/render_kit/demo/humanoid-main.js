// Test page: a row of procedural people at different speeds and actions, lit by the look.
// ?t=<seconds>   advance the animation to this time and stop there (a screenshot at t is repeatable);
//                without it the page animates live
// ?cam=x,y,z,tx,ty,tz   camera position and target
// ?face=<deg>    heading of the row (0 = away from the default camera, 90 = profile, 180 = towards it)
// ?move=1        people really walk (in lanes) instead of stepping on the spot
// ?only=<i>      just one of them, at the origin     ?n=<count>  how many (default: one of each)
// ?speed= ?turn= ?action= ?aimPitch=   override what everyone does
// ?adopt=0       keep the plain materials            ?look=<json patch>   ?render=<quality>
// ?bench=1       also time 90 animated frames (window.__result.benchMs)
import * as THREE from '../lib/three.module.js';
import { createLook, qualityFromQuery } from '../lib/render-kit/look.js';
import { createHumanoid, gaitFor } from '../lib/render-kit/humanoid.js';

const params = new URLSearchParams(location.search);
const canvas = document.querySelector('canvas');
const width = canvas.clientWidth, height = canvas.clientHeight;

// One entry per person: appearance, and what it is doing at time t.
const CAST = [
  { label: 'idle', body: { height: 1.72, build: 0.45, hair: 'long', colors: { top: 0x8a3b4a, bottom: 0x2b2f3a, hair: 0x3a2416, skin: 0xd9a47e } }, at: () => ({}) },
  { label: 'stroll 0.8', body: { height: 1.66, build: 0.3, sleeves: 'short', colors: { top: 0xd8c9a8, bottom: 0x4a5d73, skin: 0x8f5b3c, hair: 0x15100c } }, at: () => ({ speed: 0.8 }) },
  { label: 'walk 1.4', body: { height: 1.8, build: 0.5, colors: { top: 0x3f6b55, bottom: 0x2d2a28 } }, at: () => ({ speed: 1.4 }) },
  { label: 'brisk 2.0', body: { height: 1.75, build: 0.75, hair: 'none', colors: { top: 0x55595f, bottom: 0x1f2126, skin: 0xe2b594 } }, at: () => ({ speed: 2.0 }) },
  { label: 'jog 3.5', body: { height: 1.7, build: 0.35, sleeves: 'short', hair: 'long', colors: { top: 0xe07b39, bottom: 0x23262e, skin: 0xc68d68, hair: 0x6b4423 } }, at: () => ({ speed: 3.5 }) },
  { label: 'run 6', body: { height: 1.84, build: 0.4, sleeves: 'short', colors: { top: 0x2f5fa8, bottom: 0x1b1d22, skin: 0x6e4630, hair: 0x0e0b09 } }, at: () => ({ speed: 6 }) },
  { label: 'turning', body: { height: 1.76, build: 0.55, colors: { top: 0x7d6a9c, bottom: 0x3b3e45 } }, at: () => ({ speed: 1.5, turn: 0.9 }) },
  { label: 'talk', body: { height: 1.63, build: 0.5, hair: 'long', colors: { top: 0x2f7f86, bottom: 0x41352d, hair: 0x8a5a2b, skin: 0xe0b08e } }, at: () => ({ action: 'talk' }) },
  { label: 'wave', body: { height: 1.78, build: 0.6, colors: { top: 0xb8443a, bottom: 0x2b3440, skin: 0xa8734f } }, at: () => ({ action: 'wave' }) },
  { label: 'point', body: { height: 1.74, build: 0.45, sleeves: 'short', colors: { top: 0xe8e2d2, bottom: 0x3c4a5c } }, at: () => ({ action: 'point', aimPitch: 0.1 }) },
  { label: 'aim', body: { height: 1.8, build: 0.55, colors: { top: 0x3d4435, bottom: 0x2a2c27, skin: 0xcf9c78 } }, at: () => ({ action: 'aim', aimPitch: 0 }) },
  { label: 'crouch', body: { height: 1.7, build: 0.4, hair: 'none', colors: { top: 0x6c7480, bottom: 0x25282e, skin: 0x7a4f37 } }, at: () => ({ action: 'crouch' }) },
  { label: 'sit', body: { height: 1.68, build: 0.65, hair: 'long', colors: { top: 0xc9a227, bottom: 0x394150, hair: 0x241710 } }, at: () => ({ action: 'sit' }), seat: true },
  { label: 'hit', body: { height: 1.77, build: 0.5, colors: { top: 0x47708f, bottom: 0x33302d } }, at: (t) => ({ action: t % 1.5 < 1.25 ? 'hit' : 'none' }) },
  { label: 'fall', body: { height: 1.73, build: 0.45, sleeves: 'short', colors: { top: 0x8c9a5b, bottom: 0x2e3138, skin: 0xd6a27f } }, at: (t) => ({ action: t % 6 > 0.4 && t % 6 < 4 ? 'fall' : 'none' }) },
];

try {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
  renderer.setSize(width, height, false);
  const camera = new THREE.PerspectiveCamera(40, width / height, 0.1, 400);
  const scene = new THREE.Scene();

  const only = params.get('only');
  const picked = only === null ? CAST : [CAST[Math.max(0, CAST.findIndex((c, i) => String(i) === only || c.label.startsWith(only)))]];
  const count = Number(params.get('n')) || picked.length;
  const move = params.get('move') === '1';
  const heading = Number(params.get('face') ?? 90) * Math.PI / 180;
  const spacing = 1.25, span = Math.max(12, count * spacing);

  const ground = new THREE.Mesh(new THREE.PlaneGeometry(120, 120), new THREE.MeshStandardMaterial({ color: 0x8b8d8a, roughness: 0.95 }));
  ground.name = 'pavement'; ground.rotation.x = -Math.PI / 2; ground.receiveShadow = true;
  scene.add(ground);
  const lineMaterial = new THREE.MeshStandardMaterial({ color: 0xe9e6dc, roughness: 0.9 });
  lineMaterial.name = 'marking';
  for (let i = -30; i <= 30; i++) {       // a 1 m grid: a foot that slides is easy to see against it
    for (const turned of [false, true]) {
      const line = new THREE.Mesh(new THREE.BoxGeometry(60, 0.004, 0.02), lineMaterial);
      line.position.set(turned ? i : 0, 0.002, turned ? 0 : i); line.rotation.y = turned ? Math.PI / 2 : 0; line.receiveShadow = true;
      scene.add(line);
    }
  }

  const people = [];
  for (let i = 0; i < count; i++) {
    const cast = picked[i % picked.length];
    const human = createHumanoid({ ...cast.body, seed: i + 1 });
    const row = Math.floor(i / picked.length), col = i % picked.length;
    const home = move ? new THREE.Vector3(-span / 2, 0, -i * 1.1) : new THREE.Vector3((col - (Math.min(count, picked.length) - 1) / 2) * spacing, 0, -row * 2.2);
    human.root.position.copy(home);
    human.root.rotation.y = -heading;
    scene.add(human.root);
    if (cast.seat) {
      const seat = new THREE.Mesh(new THREE.BoxGeometry(0.5, 0.26 * human.height, 0.45), new THREE.MeshStandardMaterial({ color: 0x7a5a3a, roughness: 0.8 }));
      seat.name = 'bench'; seat.position.set(0, 0.13 * human.height, 0.02); seat.castShadow = seat.receiveShadow = true;
      human.root.add(seat);
    }
    people.push({ human, cast, home, travelled: 0 });
  }

  const cam = (params.get('cam') || (count > 1 ? '0,1.7,17,0,0.9,0' : '0,1.3,4.6,0,0.9,0')).split(',').map(Number);
  camera.position.set(cam[0], cam[1], cam[2]); camera.lookAt(cam[3], cam[4], cam[5]);
  const look = await createLook({ renderer, scene, camera, width, height, maxPixelRatio: devicePixelRatio,
    quality: qualityFromQuery(location.search), look: params.get('look') ? JSON.parse(params.get('look')) : { sky: { sunAzimuth: 40, sunElevation: 44 } } });
  const adopted = params.get('adopt') === '0' ? 0 : look.adopt(scene);
  look.apply();

  // The game's part: say what each person does, move its root at that speed, then update it.
  let time = 0;
  const forced = {};
  for (const key of ['speed', 'turn', 'aimPitch']) if (params.has(key)) forced[key] = Number(params.get(key));
  if (params.has('action')) forced.action = params.get('action');
  const forward = new THREE.Vector3();
  const step = (dt) => {
    time += dt;
    for (const person of people) {
      const { human, cast } = person;
      const state = { speed: 0, turn: 0, action: 'none', ...cast.at(time), ...forced };
      human.set(state);
      if (move) {
        human.root.rotation.y += state.turn * dt;
        human.root.getWorldDirection(forward).negate();          // a Group faces -z
        human.root.position.addScaledVector(forward, state.speed * dt);
        if (Math.abs(human.root.position.x) > span / 2 + 0.5 || Math.abs(human.root.position.z - person.home.z) > span / 2) human.root.position.copy(person.home);
      }
      human.update(dt);
    }
  };
  const target = params.has('t') ? Math.max(0, Number(params.get('t')) || 0) : 0;
  const updates = [];
  while (time < target - 1e-9) { const t0 = performance.now(); step(Math.min(1 / 60, target - time)); updates.push(performance.now() - t0); }
  if (!updates.length) { const t0 = performance.now(); step(0); updates.push(performance.now() - t0); }

  const times = [];
  for (let i = 0; i < 30; i++) { const t0 = performance.now(); look.render(1 / 60); await new Promise((r) => requestAnimationFrame(r)); times.push(performance.now() - t0); }
  look.render(1 / 60);
  times.sort((a, b) => a - b); updates.sort((a, b) => a - b);
  const gl = renderer.getContext(); const info = gl.getExtension('WEBGL_debug_renderer_info');
  // ?bench=1: animate and draw 90 frames, waiting for the GPU each time (the median is the cost of a frame).
  let benchMs = null;
  if (params.get('bench') === '1') {
    const pixel = new Uint8Array(4), frames = [];
    for (let i = 0; i < 90; i++) { const t0 = performance.now(); step(1 / 60); look.render(1 / 60); gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel); frames.push(performance.now() - t0); }
    frames.sort((a, b) => a - b); benchMs = +frames[45].toFixed(2);
  }
  const first = people[0].human;
  window.__humanoids = people.map((p) => p.human);
  window.__result = { people: people.length, time: +time.toFixed(4), adopted, triangles: people.map((p) => p.human.triangles),
    bones: first.skeleton.bones.length, geometries: new Set(people.map((p) => p.human.mesh.geometry.uuid)).size,
    updateMs: +updates[updates.length >> 1].toFixed(3), frameMs: +times[times.length >> 1].toFixed(2), renderMs: +look.kit.stats.renderMs.toFixed(2),
    benchMs, walk: gaitFor(1.4, 1.75), gpu: info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : '' };
  if (!params.has('t')) (function loop() { step(1 / 60); look.render(1 / 60); requestAnimationFrame(loop); })();
} catch (error) { window.__result = { error: String(error && error.stack || error) }; }
document.body.dataset.ready = '1';
